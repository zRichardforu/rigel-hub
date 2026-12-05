#!/usr/bin/env python3
"""Live end-to-end validation of rootless Podman SearXNG + Gemma 4 web research & citations."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

HUB_ROOT = Path(__file__).resolve().parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.loader import load_config
from backend.main import create_app
from backend.search.evidence import extract_relevant_passages, validate_citations
from backend.search.extractor import fetch_and_extract
from backend.search.searxng_client import SearXNGClient


async def _test_searx_direct() -> dict:
    cfg, _ = load_config(base_dir=HUB_ROOT)
    # In --local / --search-only mode, personal SearXNG binds 127.0.0.1:8081
    cfg.search.personal_url = "http://127.0.0.1:8081"
    cfg.search.agent_url = "http://127.0.0.1:8082"

    client = SearXNGClient(cfg.search)
    health = await client.check_health(probe_json=True)

    en_resp = await client.search("Python programming language official release", category="general", language="en", limit=5)
    ru_resp = await client.search("язык программирования Python документация", category="general", language="ru", limit=5)

    # Pick first public http/https URL from EN results for live SSRF-safe extraction
    extracted_info = None
    for hit in en_resp.results:
        try:
            doc = await fetch_and_extract(hit.url, timeout_s=10.0, max_chars=4000, resolve_dns=True)
            passages = extract_relevant_passages(doc.text, "Python release version documentation", max_passages=2)
            extracted_info = {
                "url": doc.url,
                "title": doc.title,
                "content_type": doc.content_type,
                "text_chars": len(doc.text),
                "passages_extracted": len(passages),
                "sample_excerpt": (passages[0][:240] if passages else doc.text[:240]),
            }
            break
        except Exception as exc:
            extracted_info = {"attempted_url": hit.url, "error": str(exc)}

    return {
        "health": health,
        "english_query": {
            "query": en_resp.query,
            "latency_ms": en_resp.latency_ms,
            "result_count": len(en_resp.results),
            "unresponsive_engines": en_resp.unresponsive_engines,
            "top_urls": [h.url for h in en_resp.results[:3]],
            "top_engines": [h.engines for h in en_resp.results[:3]],
        },
        "russian_query": {
            "query": ru_resp.query,
            "latency_ms": ru_resp.latency_ms,
            "result_count": len(ru_resp.results),
            "unresponsive_engines": ru_resp.unresponsive_engines,
            "top_urls": [h.url for h in ru_resp.results[:3]],
            "top_engines": [h.engines for h in ru_resp.results[:3]],
        },
        "extraction": extracted_info,
    }


def _parse_ndjson(raw: str) -> list[dict]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def main() -> int:
    direct = asyncio.run(_test_searx_direct())
    out: dict = {"searxng_live": direct, "gemma4_live_search_chat": {}}

    with tempfile.TemporaryDirectory(prefix="rigel_live_searx_") as td:
        td_path = Path(td)
        cfg_text = (HUB_ROOT / "config.toml").read_text(encoding="utf-8")
        cfg_file = td_path / "config.toml"
        cfg_file.write_text(cfg_text, encoding="utf-8")

        app = create_app(config_path=cfg_file, base_dir=td_path)
        with TestClient(app) as client:
            reg = client.post("/api/auth/setup", json={"username": "rigel", "password": "live-searx-password"})
            assert reg.status_code == 200, reg.text
            headers = {"X-CSRF-Token": reg.json()["csrf_token"]}

            client.put(
                "/api/settings",
                json={"tools_mode": "auto", "search_enabled": True, "personal_url": "http://127.0.0.1:8081"},
                headers=headers,
            )

            models = client.get("/api/models").json()["curated_models"]
            gemma = next(m for m in models if m["profile_key"] == "gemma4_e4b")

            conv = client.post("/api/conversations", json={"title": "Live Web Search"}, headers=headers).json()["conversation"]
            cid = conv["id"]

            r = client.post(
                "/api/chat/stream",
                json={
                    "conversation_id": cid,
                    "model_id": gemma["id"],
                    "text": "What is the current stable Python release version? Search the web and cite your sources.",
                    "reasoning_mode": "auto",
                },
                headers=headers,
            )
            evs = _parse_ndjson(r.text)
            done_ev = next((e for e in evs if e.get("type") == "done"), {})
            tool_calls = [e for e in evs if e.get("type") == "tool_call"]
            tool_results = [e for e in evs if e.get("type") == "tool_result"]
            sources_evs = [e for e in evs if e.get("type") == "sources"]
            det = client.get(f"/api/conversations/{cid}").json()
            last_msg = det["messages"][-1]
            sources = det.get("sources") or []
            cit_audit = validate_citations(last_msg.get("content", ""), sources)

            out["gemma4_live_search_chat"] = {
                "http_status": r.status_code,
                "tools_called": [tc.get("name") for tc in tool_calls],
                "tool_results_count": len(tool_results),
                "sources_count": len(sources),
                "source_urls": [s.get("url") for s in sources[:5]],
                "answer": last_msg.get("content", ""),
                "reasoning_tokens": last_msg.get("reasoning_tokens"),
                "citation_audit": dataclasses.asdict(cit_audit),
                "orchestration": done_ev.get("orchestration"),
            }
            client.post("/api/models/unload", json={}, headers=headers)

    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
