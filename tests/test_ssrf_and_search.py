"""Tests for SSRF protection, SearXNG client caching/dedup/rate-limiting, and HTML/PDF extraction."""

from __future__ import annotations

import json
import httpx
import pytest

from backend.config.schema import SearchConfig
from backend.search.extractor import extract_html_text, fetch_and_extract, find_in_text
from backend.search.searxng_client import SearXNGClient
from backend.security.ssrf import SSRFError, validate_public_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8082/search",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.77.0.1:8000/",
        "http://10.77.0.1:8080/",
        "http://192.168.1.1/",
        "http://172.16.0.5/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://metadata.google.internal/",
        "file:///etc/passwd",
        "http://user:pass@example.com/",
    ],
)
def test_ssrf_blocks_private_loopback_metadata_and_bad_schemes(bad_url: str):
    with pytest.raises(SSRFError):
        validate_public_url(bad_url, resolve_dns=False)


@pytest.mark.asyncio
async def test_ssrf_blocks_redirect_to_loopback():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:18081/props"})

    transport = httpx.MockTransport(handler)
    with pytest.raises(SSRFError):
        await fetch_and_extract(
            "https://93.184.216.34/start",
            resolve_dns=False,
            transport=transport,
        )


@pytest.mark.asyncio
async def test_searxng_client_cache_dedup_and_health():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        if request.url.path == "/":
            return httpx.Response(200, text="<html>Rigel Search</html>")
        if request.url.path == "/search":
            calls += 1
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://example.org/doc?utm_source=x",
                            "title": "Doc 1",
                            "content": "First snippet",
                            "publishedDate": "2026-01-01",
                            "engines": ["duckduckgo"],
                        },
                        {
                            "url": "https://example.org/doc/",
                            "title": "Doc 1 Duplicate",
                            "content": "Dup snippet",
                        },
                        {
                            "url": "https://arxiv.org/abs/1234.5678",
                            "title": "Paper",
                            "content": "Second snippet",
                        },
                    ],
                    "unresponsive_engines": [["google", "timeout"]],
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = SearXNGClient(SearchConfig(cache_ttl_s=60, rate_limit_rpm=5), transport=transport)

    health = await client.check_health()
    assert health["agent"]["ok"] is True
    assert health["personal"]["ok"] is True

    r1 = await client.search("vulkan attention")
    assert len(r1.results) == 2  # Duplicate removed
    assert r1.cached is False
    assert r1.unresponsive_engines == [["google", "timeout"]]

    r2 = await client.search("vulkan attention")
    assert r2.cached is True
    assert calls == 1


@pytest.mark.asyncio
async def test_search_drops_malformed_redirects_without_inventing_destinations():
    urls = ["http:///go/v1/missing-host", "javascript:alert(1)", "https://example.org:bad/path", "http://localhost/admin",
            "https://user:password@example.org/path", "https://example.org/space here", "https://example.org\\@evil.org/path",
            "https://example.org/verified"]
    def handler(request):
        return httpx.Response(200, json={"results": [{"url": url, "title": "Result", "content": "Evidence"} for url in urls]})
    client = SearXNGClient(SearchConfig(), transport=httpx.MockTransport(handler))
    result = await client.search("test malformed redirect results")
    assert [hit.url for hit in result.results] == ["https://example.org/verified"]


def test_html_extraction_and_find_in_page():
    html = "<html><head><title>Page Title</title><script>alert(1)</script></head><body><main><p>Rigel supports Vulkan inference with bounded KV cache.</p></main></body></html>"
    title, text, trunc = extract_html_text(html)
    assert title == "Page Title"
    assert "Vulkan inference" in text
    assert "alert(1)" not in text
    assert trunc is False
    hits = find_in_text(text, "KV cache")
    assert len(hits) == 1
