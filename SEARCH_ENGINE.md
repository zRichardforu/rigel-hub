# Search Engine

Phase 14 pending. Existing SearXNG client, internal web tools and bounded evidence/citation helpers remain. Live SearXNG is not reachable in this executor. The user-facing multi-category Search application and complete Reader Mode remain to implement.

The existing malformed-URL regression was addressed ahead of the Search UI phase because it affects current Chat tools: the SearXNG client now rejects hostless `http:///go/v1/...`, invalid schemes/ports, embedded credentials, local literal destinations, whitespace and backslash ambiguity before deduplication. Regression tests use supplied result JSON; live SearXNG verification remains pending. Destinations are never invented and redirect-target resolution is not claimed. Canonicalization remains a separate comparison operation. Reader fetch must retain SSRF, DNS rebinding, redirect, size and HTML sanitization boundaries. Private LAN server-side reading is distinct from general phone internet forwarding.
