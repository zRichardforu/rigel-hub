"""Dedicated trusted SearXNG JSON client with caching, rate limiting, and deduplication."""

from __future__ import annotations

import asyncio
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from backend.config.schema import SearchConfig
from backend.security.auth import RateLimiter
from backend.security.ssrf import SSRFError, validate_public_url
from .evidence import canonicalize_url, infer_source_type, rank_search_hits


def _parse_unresponsive_engines(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append({"engine": str(item[0]), "reason": str(item[1])})
        elif isinstance(item, dict):
            out.append({"engine": str(item.get("engine") or item.get("name") or "unknown"), "reason": str(item.get("reason") or "error")})
        elif isinstance(item, str) and item:
            out.append({"engine": item, "reason": "unresponsive"})
    return out


async def _check_dns_resolution(hostname: str = "wikipedia.org", timeout_s: float = 1.5) -> tuple[bool, str]:
    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(loop.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM), timeout=timeout_s)
        return True, ""
    except Exception as exc:
        return False, str(exc)
def _classify_transport_error(exc: Exception, host: str) -> str:
    msg = str(exc).lower()
    if isinstance(exc, socket.gaierror) or "name resolution" in msg or "nodename" in msg or "gaierror" in msg:
        return "dns_failure"
    if isinstance(exc, httpx.TimeoutException) or "timed out" in msg:
        return "service_unavailable"
    return "service_unavailable"


@dataclass
class SearchHit:
    """Normalized SearXNG search result."""

    url: str
    title: str
    snippet: str
    published_at: str = ""
    engines: list[str] = field(default_factory=list)
    category: str = "general"
    score: float = 0.0
    source_type: str = "web"

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "snippet": self.snippet,
            "published_at": self.published_at,
            "engines": self.engines,
            "category": self.category,
            "source_type": self.source_type,
        }


@dataclass
class SearchResponse:
    """Search response including health diagnostics and cache metadata."""

    query: str
    category: str
    language: str
    time_range: str
    results: list[SearchHit]
    unresponsive_engines: list[Any]
    latency_ms: float
    cached: bool = False
    error: str = ""


class SearXNGClient:
    """Trusted internal client communicating exclusively with configured SearXNG instances."""

    def __init__(
        self,
        cfg: SearchConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.cfg = cfg
        self.transport = transport
        self._limiter = RateLimiter(cfg.rate_limit_rpm, 60)
        self._cache: dict[tuple[str, str, str, str, int, str], tuple[float, SearchResponse]] = {}

    async def _probe_instance(
        self,
        client: httpx.AsyncClient,
        name: str,
        url: str,
        *,
        probe_json: bool,
        probe_dns: bool = False,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        base = url.rstrip("/")
        host = urlparse(base).hostname or ""
        try:
            if name == "agent":
                r = await client.get(f"{base}/healthz")
                if r.status_code == 404:
                    r = await client.get(f"{base}/")
            else:
                r = await client.get(f"{base}/")
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            if 300 <= r.status_code < 400:
                loc = r.headers.get("location", "")
                return {
                    "url": base,
                    "ok": False,
                    "container_reachable": True,
                    "api_json_ok": False,
                    "status_code": r.status_code,
                    "diagnosis": "captive_portal" if loc else "invalid_response_format",
                    "upstream_connectivity": "captive_portal",
                    "error": f"Unexpected redirect to {loc or 'unknown'}",
                    "latency_ms": ms,
                }
            if r.status_code == 429:
                return {
                    "url": base,
                    "ok": False,
                    "container_reachable": True,
                    "api_json_ok": False,
                    "status_code": 429,
                    "diagnosis": "rate_limited",
                    "upstream_connectivity": "rate_limited",
                    "error": "SearXNG rate limited (HTTP 429)",
                    "latency_ms": ms,
                }
            if r.status_code >= 400:
                return {
                    "url": base,
                    "ok": False,
                    "container_reachable": True,
                    "api_json_ok": False,
                    "status_code": r.status_code,
                    "diagnosis": "service_unavailable",
                    "upstream_connectivity": "service_unavailable",
                    "error": f"HTTP {r.status_code}",
                    "latency_ms": ms,
                }

            diag = "ok"
            upstream_state = "reachable"
            api_json_ok: bool | None = None
            unresp: list[Any] = []
            unresp_details: list[dict[str, str]] = []
            dns_ok: bool | None = None
            dns_error = ""

            if name == "agent" and probe_json:
                pr = await client.get(
                    f"{base}/search",
                    params={"q": "linux kernel", "format": "json", "categories": "general"},
                )
                if pr.status_code == 429:
                    diag = "rate_limited"
                    api_json_ok = False
                    upstream_state = "rate_limited"
                elif 300 <= pr.status_code < 400 or "text/html" in (pr.headers.get("content-type") or "").lower():
                    diag = "captive_portal"
                    api_json_ok = False
                    upstream_state = "captive_portal"
                elif pr.status_code >= 400:
                    diag = "service_unavailable"
                    api_json_ok = False
                    upstream_state = "service_unavailable"
                else:
                    try:
                        j = pr.json()
                        if not isinstance(j, dict) or "results" not in j:
                            diag = "invalid_response_format"
                            api_json_ok = False
                        else:
                            api_json_ok = True
                            unresp = list(j.get("unresponsive_engines") or [])
                            unresp_details = _parse_unresponsive_engines(unresp)
                            res_count = len(j.get("results") or [])
                            if not res_count:
                                if unresp_details:
                                    all_timeouts = all("timeout" in d["reason"].lower() for d in unresp_details)
                                    diag = "upstream_engine_failure"
                                    upstream_state = "upstream_engine_timeout" if all_timeouts else "upstream_engine_failure"
                                else:
                                    diag = "no_results"
                                    upstream_state = "no_results"
                            elif unresp_details:
                                upstream_state = "degraded_partial_timeouts"
                            else:
                                upstream_state = "ok"
                    except Exception:
                        diag = "invalid_response_format"
                        api_json_ok = False

            if probe_dns or (probe_json and diag in ("upstream_engine_timeout", "upstream_engine_failure")):
                dns_ok, dns_error = await _check_dns_resolution()
                if not dns_ok and diag in ("upstream_engine_timeout", "upstream_engine_failure"):
                    upstream_state = "dns_failure"

            out: dict[str, Any] = {
                "url": base,
                "ok": diag in ("ok", "no_results"),
                "container_reachable": True,
                "api_json_ok": api_json_ok,
                "status_code": r.status_code,
                "diagnosis": diag,
                "upstream_connectivity": upstream_state,
                "unresponsive_engines": unresp,
                "unresponsive_engine_details": unresp_details,
                "latency_ms": ms,
            }
            if dns_ok is not None:
                out["dns_ok"] = dns_ok
                if dns_error:
                    out["dns_error"] = dns_error
            return out
        except Exception as exc:
            return {
                "url": base,
                "ok": False,
                "container_reachable": False,
                "api_json_ok": False,
                "status_code": None,
                "diagnosis": _classify_transport_error(exc, host),
                "upstream_connectivity": _classify_transport_error(exc, host),
                "error": str(exc),
            }

    async def check_health(self, *, probe_json: bool = False, probe_dns: bool = False) -> dict[str, Any]:
        """Check availability, diagnostic state, and response times of agent & personal SearXNG with bounded deadlines."""
        timeout = httpx.Timeout(connect=1.5, read=2.5, write=2.0, pool=1.5)
        async with httpx.AsyncClient(
            timeout=timeout, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            async def _bounded(name: str, url: str) -> dict[str, Any]:
                try:
                    return await asyncio.wait_for(
                        self._probe_instance(client, name, url, probe_json=probe_json, probe_dns=probe_dns),
                        timeout=4.5,
                    )
                except asyncio.TimeoutError:
                    return {
                        "url": url.rstrip("/"),
                        "ok": False,
                        "container_reachable": False,
                        "status_code": None,
                        "diagnosis": "service_unavailable",
                        "error": "Health check deadline exceeded (4.5s)",
                    }

            agent_res, personal_res = await asyncio.gather(
                _bounded("agent", self.cfg.agent_url),
                _bounded("personal", self.cfg.personal_url),
            )
        return {"agent": agent_res, "personal": personal_res}

    async def search(
        self,
        query: str,
        *,
        category: str = "general",
        language: str | None = None,
        time_range: str = "",
        limit: int | None = None,
        engines: str = "",
    ) -> SearchResponse:
        """Query the internal AI SearXNG JSON endpoint with caching, rate limiting, and deduplication."""
        q = query.strip()
        if not q:
            raise ValueError("Search query cannot be empty")
        cat = category.strip() or "general"
        lang = (language or self.cfg.default_language or "all").strip()
        tr = time_range.strip()
        max_res = min(limit or self.cfg.max_results, 20)
        eng = engines.strip()

        cache_key = (q, cat, lang, tr, max_res, eng)
        now = time.monotonic()
        if self.cfg.cache_ttl_s > 0 and cache_key in self._cache:
            ts, cached_resp = self._cache[cache_key]
            if (now - ts) < self.cfg.cache_ttl_s:
                return SearchResponse(
                    query=cached_resp.query,
                    category=cached_resp.category,
                    language=cached_resp.language,
                    time_range=cached_resp.time_range,
                    results=cached_resp.results,
                    unresponsive_engines=cached_resp.unresponsive_engines,
                    latency_ms=0.0,
                    cached=True,
                )

        allowed, retry_after = self._limiter.check("agent_search")
        if not allowed:
            raise RuntimeError(f"Search rate limit exceeded; retry in {retry_after}s")

        params: dict[str, Any] = {
            "q": q,
            "format": "json",
            "categories": cat,
            "language": lang,
        }
        if tr in ("day", "week", "month", "year"):
            params["time_range"] = tr
        if eng:
            params["engines"] = eng

        t0 = time.monotonic()
        base = self.cfg.agent_url.rstrip("/")
        req_timeout = httpx.Timeout(connect=3.0, read=self.cfg.request_timeout_s, write=3.0, pool=3.0)
        async with httpx.AsyncClient(
            timeout=req_timeout,
            trust_env=False,
            transport=self.transport,
        ) as client:
            resp = await client.get(f"{base}/search", params=params)
            if resp.status_code == 429:
                raise RuntimeError("SearXNG rate limited (HTTP 429; diagnosis=rate_limited)")
            if 300 <= resp.status_code < 400:
                raise RuntimeError(f"Unexpected redirect (diagnosis=captive_portal) -> {resp.headers.get('location', '')}")
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").lower()
            if "html" in ctype:
                raise RuntimeError("Unexpected HTML response instead of JSON (diagnosis=captive_portal)")
            try:
                payload = resp.json()
            except Exception as exc:
                raise RuntimeError("Invalid JSON payload from SearXNG (diagnosis=invalid_response_format)") from exc

        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        seen_urls: set[str] = set()
        hits: list[SearchHit] = []
        for item in payload.get("results", []):
            raw_url = str(item.get("url") or "").strip()
            if not raw_url:
                continue
            try:
                if any(c.isspace() or ord(c) < 32 for c in raw_url) or "\\" in raw_url:
                    continue
                parsed = urlparse(raw_url)
                if parsed.port is not None and not 1 <= parsed.port <= 65535:
                    continue
                validate_public_url(raw_url, resolve_dns=False)
            except (ValueError, SSRFError):
                continue
            canon = canonicalize_url(raw_url)
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            cat_i = str(item.get("category") or cat)
            hits.append(
                SearchHit(
                    url=raw_url,
                    title=str(item.get("title") or raw_url)[:300],
                    snippet=str(item.get("content") or "")[:1200],
                    published_at=str(item.get("publishedDate") or item.get("pubdate") or "")[:64],
                    engines=list(item.get("engines") or ([item["engine"]] if item.get("engine") else [])),
                    category=cat_i,
                    score=float(item.get("score") or 0.0),
                    source_type=infer_source_type(raw_url, category=cat_i),
                )
            )
            if len(hits) >= max(max_res * 2, 12):
                break

        hits = rank_search_hits(hits, q, max_hits=max_res)

        result = SearchResponse(
            query=q,
            category=cat,
            language=lang,
            time_range=tr,
            results=hits,
            unresponsive_engines=list(payload.get("unresponsive_engines") or []),
            latency_ms=latency_ms,
            cached=False,
        )
        if self.cfg.cache_ttl_s > 0:
            self._cache[cache_key] = (now, result)
        return result
