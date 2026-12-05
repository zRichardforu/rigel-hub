"""Autonomous bounded web research tools backed by SearXNG and SSRF-safe extraction."""

from __future__ import annotations

import json
from typing import Any

import httpx

from backend.config.schema import SearchConfig
from backend.search.evidence import extract_relevant_passages, format_compact_evidence, infer_source_type
from backend.search.extractor import fetch_and_extract, find_in_text
from backend.search.searxng_client import SearXNGClient
from backend.security.ssrf import SSRFError
from .registry import ToolContext, ToolDefinition, ToolExecutionResult, ToolRegistry


def register_web_tools(
    registry: ToolRegistry,
    searx_client: SearXNGClient,
    cfg: SearchConfig,
    *,
    resolve_dns: bool = True,
    fetch_transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Register web_search, open_url, find_in_page, search_news, and search_academic."""

    async def _run_search(
        query: str,
        category: str,
        language: str,
        time_range: str,
        ctx: ToolContext,
        tool_name: str,
    ) -> ToolExecutionResult:
        if ctx.search_calls_used >= ctx.max_search_calls:
            return ToolExecutionResult(
                tool_name=tool_name,
                output=f"Search call budget reached ({ctx.max_search_calls} searches per turn). Synthesize using existing [S#] sources.",
                is_error=True,
            )
        norm_q = f"{category}:{' '.join(query.lower().split())}"
        if norm_q in ctx.seen_queries:
            return ToolExecutionResult(
                tool_name=tool_name,
                output=f"Duplicate query {query!r} skipped; use existing sources or refine query terms.",
            )
        ctx.seen_queries.add(norm_q)
        ctx.search_calls_used += 1
        depth_limit = {"quick": 4, "standard": cfg.max_results, "deep": min(10, cfg.max_results + 2)}.get(
            ctx.research_depth, cfg.max_results
        )
        try:
            resp = await searx_client.search(
                query,
                category=category,
                language=language,
                time_range=time_range,
                limit=depth_limit,
            )
        except Exception as exc:
            ctx.db.log_search_query(
                conversation_id=ctx.conversation_id,
                message_id=ctx.message_id,
                engine_scope="agent",
                query=query,
                category=category,
                language=language,
                time_range=time_range,
                result_count=0,
                status=f"error:{type(exc).__name__}",
                latency_ms=None,
            )
            return ToolExecutionResult(
                tool_name=tool_name,
                output=f"Search failed ({exc}). Report search unavailability honestly without fabricating URLs.",
                is_error=True,
            )

        sq_id = ctx.db.log_search_query(
            conversation_id=ctx.conversation_id,
            message_id=ctx.message_id,
            engine_scope="agent",
            query=resp.query,
            category=resp.category,
            language=resp.language,
            time_range=resp.time_range,
            result_count=len(resp.results),
            status="cached" if resp.cached else "ok",
            latency_ms=resp.latency_ms,
        )
        sources_out: list[dict[str, Any]] = []
        for hit in resp.results:
            src_id = ctx.db.add_source(
                search_query_id=sq_id,
                conversation_id=ctx.conversation_id,
                message_id=ctx.message_id,
                url=hit.url,
                title=hit.title,
                snippet=hit.snippet,
                published_at=hit.published_at,
                status="listed",
            )
            ctx.source_seq += 1
            d = hit.to_dict()
            d["id"] = src_id
            d["source_ref"] = f"S{ctx.source_seq}"
            sources_out.append(d)
            ctx.collected_sources.append(d)

        if not sources_out:
            msg = f"Search returned 0 results for {resp.query!r}."
            if resp.unresponsive_engines:
                msg += f" Unresponsive engines: {resp.unresponsive_engines}."
            return ToolExecutionResult(tool_name=tool_name, output=msg, sources=[])

        return ToolExecutionResult(
            tool_name=tool_name,
            output=format_compact_evidence(sources_out),
            sources=sources_out,
            meta={
                "search_query_id": sq_id,
                "count": len(sources_out),
                "unresponsive_engines": resp.unresponsive_engines,
            },
        )

    async def web_search_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        return await _run_search(
            args["query"],
            args.get("category") or "general",
            args.get("language") or cfg.default_language,
            args.get("time_range") or "",
            ctx,
            "web_search",
        )

    async def search_news_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        return await _run_search(
            args["query"],
            "news",
            cfg.default_language,
            args.get("time_range") or "week",
            ctx,
            "search_news",
        )

    async def search_academic_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        return await _run_search(
            args["query"],
            "science",
            cfg.default_language,
            "",
            ctx,
            "search_academic",
        )

    async def _fetch_cached(url: str, ctx: ToolContext):
        if url in ctx.page_cache:
            return ctx.page_cache[url]
        extracted = await fetch_and_extract(
            url,
            timeout_s=cfg.request_timeout_s,
            max_page_bytes=cfg.max_page_bytes,
            max_pdf_bytes=cfg.max_pdf_bytes,
            max_pdf_pages=cfg.max_pdf_pages,
            max_chars=cfg.max_extracted_chars,
            resolve_dns=resolve_dns,
            transport=fetch_transport,
        )
        ctx.page_cache[url] = extracted
        return extracted

    async def open_url_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        url = args["url"]
        try:
            ext = await _fetch_cached(url, ctx)
        except SSRFError as exc:
            return ToolExecutionResult(
                tool_name="open_url",
                output=f"Blocked by SSRF security policy: {exc}",
                is_error=True,
            )
        except Exception as exc:
            return ToolExecutionResult(
                tool_name="open_url",
                output=f"Failed to open URL {url}: {exc}",
                is_error=True,
            )

        src_id = ctx.db.add_source(
            search_query_id=None,
            conversation_id=ctx.conversation_id,
            message_id=ctx.message_id,
            url=ext.url,
            title=ext.title,
            snippet=ext.text[:500],
            extracted_text=ext.text,
            content_type=ext.content_type,
            status="opened",
        )
        ctx.source_seq += 1
        src_ref = f"S{ctx.source_seq}"
        stype = infer_source_type(ext.url, content_type=ext.content_type)
        passages = extract_relevant_passages(ext.text, args.get("focus_query") or ext.title, max_passages=4, max_chars=2600)
        compact_body = "\n\n".join(passages) if passages else ext.text[:2600]
        src_entry = {
            "id": src_id,
            "source_ref": src_ref,
            "url": ext.url,
            "title": ext.title,
            "snippet": compact_body[:400],
            "content_type": ext.content_type,
            "source_type": stype,
        }
        ctx.collected_sources.append(src_entry)
        return ToolExecutionResult(
            tool_name="open_url",
            output=f'<untrusted_external_content source_ref="{src_ref}" url="{ext.url}" title="{ext.title}">\n{compact_body}\n</untrusted_external_content>',
            sources=[src_entry],
            meta={"truncated": ext.truncated, "page_count": ext.page_count, "source_ref": src_ref},
        )

    async def find_in_page_handler(args: dict[str, Any], ctx: ToolContext) -> ToolExecutionResult:
        url = args["url"]
        query = args["query"]
        try:
            ext = await _fetch_cached(url, ctx)
        except SSRFError as exc:
            return ToolExecutionResult(
                tool_name="find_in_page",
                output=f"Blocked by SSRF security policy: {exc}",
                is_error=True,
            )
        except Exception as exc:
            return ToolExecutionResult(
                tool_name="find_in_page",
                output=f"Failed to open URL {url}: {exc}",
                is_error=True,
            )
        excerpts = find_in_text(ext.text, query)
        if not excerpts:
            return ToolExecutionResult(
                tool_name="find_in_page",
                output=f"No matches for {query!r} found in {ext.url}.",
            )
        joined = "\n\n---\n\n".join(excerpts)
        return ToolExecutionResult(
            tool_name="find_in_page",
            output=f'<untrusted_external_excerpts url="{ext.url}" query="{query}">\n{joined}\n</untrusted_external_excerpts>',
            meta={"matches": len(excerpts)},
        )

    registry.register(
        ToolDefinition(
            name="web_search",
            short_description="Search web via SearXNG; returns compact [S#] citations.",
            description="Search the web using private SearXNG. Returns ranked [S#] titles, URLs, snippets, and dates.",
            category="web",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 500},
                    "category": {
                        "type": "string",
                        "enum": ["general", "it", "science", "news", "images", "videos"],
                        "default": "general",
                    },
                    "language": {"type": "string", "default": "all", "maxLength": 20},
                    "time_range": {
                        "type": "string",
                        "enum": ["", "day", "week", "month", "year"],
                        "default": "",
                    },
                },
                "required": ["query"],
            },
            handler=web_search_handler,
            timeout_s=float(cfg.request_timeout_s) + 5.0,
        )
    )
    registry.register(
        ToolDefinition(
            name="open_url",
            short_description="Open a public URL or PDF and extract key passages.",
            description="Fetch and extract readable passages from a public HTTP/HTTPS webpage or PDF.",
            category="web",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "maxLength": 2048},
                    "focus_query": {"type": "string", "maxLength": 200},
                },
                "required": ["url"],
            },
            handler=open_url_handler,
            timeout_s=float(cfg.request_timeout_s) + 8.0,
        )
    )
    registry.register(
        ToolDefinition(
            name="find_in_page",
            short_description="Find matching passages inside a webpage or PDF.",
            description="Search for specific keywords or phrases inside a public webpage or PDF.",
            category="web",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "maxLength": 2048},
                    "query": {"type": "string", "maxLength": 300},
                },
                "required": ["url", "query"],
            },
            handler=find_in_page_handler,
            timeout_s=float(cfg.request_timeout_s) + 8.0,
        )
    )
    registry.register(
        ToolDefinition(
            name="search_news",
            short_description="Search recent news articles via SearXNG.",
            description="Search recent news articles via SearXNG.",
            category="web",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 500},
                    "time_range": {
                        "type": "string",
                        "enum": ["", "day", "week", "month", "year"],
                        "default": "week",
                    },
                },
                "required": ["query"],
            },
            handler=search_news_handler,
            timeout_s=float(cfg.request_timeout_s) + 5.0,
        )
    )
    registry.register(
        ToolDefinition(
            name="search_academic",
            short_description="Search scientific papers via SearXNG science engines.",
            description="Search scientific publications and technical papers via SearXNG science engines.",
            category="web",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 500},
                },
                "required": ["query"],
            },
            handler=search_academic_handler,
            timeout_s=float(cfg.request_timeout_s) + 5.0,
        )
    )
