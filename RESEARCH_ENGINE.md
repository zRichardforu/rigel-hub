# Research Engine & Dual SearXNG Architecture — Rigel AI Hub

## Dual SearXNG Instances

Rigel AI Hub separates interactive human search from backend AI research:

1. **Personal SearXNG (`http://10.77.0.1:8081` in private-LAN or `http://127.0.0.1:8081` local)**:
   - Dedicated interactive search UI with dark/light styling (`infrastructure/searxng/personal/`), local SQLite search history (`/api/search/personal-history`), and optional **Ask AI about this** userscript (`ask_ai_userscript.js`) linking into `/?ask=...&url=...`.
2. **Agent SearXNG (`http://127.0.0.1:8082`)**:
   - Bound strictly to loopback and called only through `SearXNGClient` (`backend/search/searxng_client.py`), never via the public SSRF-checked `open_url` fetcher.
   - Configured with `format=json`, limiter disabled for loopback automation, and per-client rate limiting (`cfg.search.rate_limit_rpm`) + response caching (`cfg.search.cache_ttl_s`).

## Deployment Modes (`start.sh`)

`start.sh` handles three deployment paths gracefully without failing AI startup if container tooling is absent:
1. **Docker Compose** (`docker info` reachable): launches `docker compose up -d`.
2. **Rootless Podman Compose** (`podman compose version` available): launches `podman compose up -d`.
3. **External / Already-Running SearXNG** (`http://127.0.0.1:8082/healthz` responds or `RIGEL_EXTERNAL_SEARX=1`): reuses the existing instance automatically. You may also point `config.toml` `[search].personal_url` and `[search].agent_url` to external endpoints.

On hosts with neither Docker nor Podman installed, `./start.sh` prints a clear warning, leaves AI Hub operational (`--ai-only` behavior), and `/api/search/health` reports exact unavailability diagnostics.

## Granular Health Diagnostics (`/api/search/health`)

`SearXNGClient.check_health(probe_json=...)` classifies each instance into explicit failure states:
- `ok`: Endpoint responds and JSON probe succeeds.
- `no_results`: Endpoint responds cleanly with empty results (`[]`).
- `service_unavailable`: Connection refused, timeout, or HTTP >= 400.
- `dns_failure`: Hostname resolution failure (`socket.gaierror` / `gaierror`).
- `captive_portal`: Unexpected HTTP 3xx redirect or `text/html` returned for a JSON search probe.
- `rate_limited`: HTTP `429` returned by SearXNG.
- `upstream_engine_failure`: Empty results paired with non-empty `unresponsive_engines`.
- `invalid_response_format`: Non-JSON body or missing `"results"` key.

## Multi-Level Autonomous Research & Non-Neural Evidence Ranking

Research depth (`RoutingDecision.research_depth`, configurable default `cfg.search.default_research_depth`):
- **`quick`** (`research_budget = 1`, `limit = 4`): Single focused query (`web_search` or `search_news`), concise `[S#]` cards.
- **`standard`** (`research_budget = 3`, `limit = cfg.max_results`): Query + selective page extraction (`open_url` with `focus_query` targeting relevant paragraphs).
- **`deep`** (`research_budget = 5`, `limit = min(10, cfg.max_results + 2)`): Multi-query research (web, news, `search_academic`), query deduplication (`ToolContext.seen_queries`), multi-source extraction, and contradiction/comparison synthesis.

`backend/search/evidence.py` ranks and compresses evidence without any neural reranker:
- **`rank_search_hits()`**: BM25-style query-term TF-IDF scoring with document length normalization (`k1=1.2, b=0.75`), recent year boost (`2025`/`2026`), Jaccard shingle near-duplicate snippet suppression (`> 0.85`), and domain diversity cap (`<= 2` per domain on first pass).
- **`extract_relevant_passages()`**: Paragraph-level query density + exact-phrase match selector filtering out zero-overlap boilerplate whenever relevant blocks exist, keeping small-model context tight (`max_passages=4`, `max_chars=2600`).
- **`infer_source_type()`**: Tags sources as `academic`, `pdf`, `documentation`, `news`, or `web` without treating domain reputation as automatic truth.
- **Data-only safety tagging**: Search and page extracts are sanitized and wrapped inside `<untrusted_external_content>` / `<untrusted_external_excerpts>`.

## Citation Integrity Verification

`validate_citations()` checks every URL and `[S#]` citation reference emitted in the assistant response against `ToolContext.collected_sources` (canonicalized via `canonicalize_url()`, stripping tracking parameters while preserving functional query params) and user-supplied URLs. Any ungrounded URL triggers a visible verification note and populates `orchestration.citation_audit.all_valid = false`.
