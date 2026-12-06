# Phase 12 current implementation

Shared retrieval and Notebook generation now live in backend/rag and backend/notebook. Notebook uses the Hub route, SQLite8, Library immutable versions and GlobalResourceManager leases. Chat/Work consume explicit source scopes; Memory uses owner-scoped lexical selection. See RAG_ARCHITECTURE.md and INDEX_STORAGE.md.

# Current v0.2 Alpha release

Phase11 is accepted for local Alpha use. Library shares SQLite7 while immutable blobs, logical versions, retention references and mutable Work workspaces remain distinct. Preview workers are killed/reaped on cancellation. Existing engine/isolation/network policies remain. See reports/phase11_release_report.md for verified scope.

---

## Historical detail and earlier evidence

# Architecture — Rigel AI Hub

## System Overview

Rigel AI Hub separates web orchestration, model lifecycle, persistence, adaptive intent routing, search, and sandboxed computation into modular Python packages under `backend/`, paired with an offline SPA under `frontend/` and deployment assets under `infrastructure/`.

```text
Browser SPA (frontend/, local vendor JS/CSS)
   │  HTTPS / HTTP + HttpOnly Session Cookie + X-CSRF-Token
   ▼
FastAPI Backend (backend/main.py)
   ├── api/            REST & NDJSON streaming routes (chat_stream, chats, models, memory, search, auth, settings)
   ├── security/       scrypt auth, rate limiters, SSRF validator, magic-byte uploads
   ├── database/       SQLite3 (WAL, foreign keys, v1-v3 migrations, FTS5 messages/docs/memories)
   ├── models/         GGUF header parser, catalog & health flags, orchestration profiles, DRM/proc probe, router
   ├── inference/      llama-server subprocess state machine + async HTTP client + /props inspection
   ├── context/        Task-aware token-budgeted slot allocation, FTS5 retrieval, rolling summary, memory injection
   ├── search/         Trusted internal SearXNG client, BM25/passage ranker & citation audit (`evidence.py`), extractor
   └── tools/          EN/RU 14-intent router, compact schema registry, constrained protocol, Docker/bwrap sandbox, math/physics/web tools
```

## Model Lifecycle State Machine

`backend/inference/lifecycle.py` maintains a single active `llama-server` subprocess at a time:

`UNLOADED` → `LOADING` → `READY` ⇄ `GENERATING` → `UNLOADING` → `UNLOADED` (or `FAILED` on crash/timeout/invalid binary).

- Processes launch in their own session (`start_new_session=True`), record their PID in `data/inference.pid`, and are cleaned up on startup if stale.
- Model switches serialize through an `asyncio.Lock`, gracefully terminating (`SIGTERM` → wait → `SIGKILL` process group) before loading the replacement model.
- Active generation cancellation sets an `asyncio.Event`, drops the streaming HTTP connection, and persists partial text/reasoning with `status='cancelled'`.

## Adaptive Context & Memory Management

`backend/context/manager.py` keeps full history and persistent facts in SQLite while bounding prompt length inside `n_ctx - reserve_output_tokens - tool_schema_tokens`:
1. Computes slot budgets per turn (`system`, `memory`, `documents`, `summary`, `history_fts`, `recent_turns`, `current_turn`, `tool_schemas`, `reserve_output`) and omits unrelated slots on Tier A casual turns.
2. Retrieves enabled user facts from `persistent_memories` (`memories_fts`, managed in **Settings → Memory & Orchestration** and `/api/memories`) on Tier B/C turns.
3. Retains recent verbatim turns cleanly, excludes `status='error'` rows from prompt poisoning, retrieves `document_chunks_fts` + `messages_fts`, and summarizes older turns when `summary_trigger_ratio` is reached.

## Tool Calling, 3-Tier Orchestration & Sandboxing

- **Multi-label EN/RU routing & Tier A/B/C (`backend/tools/intent.py`)**: See [HYBRID_INTELLIGENCE.md](HYBRID_INTELLIGENCE.md) and [TOOL_ORCHESTRATION.md](TOOL_ORCHESTRATION.md).
- **Research & verification (`backend/search/evidence.py`, `backend/tools/math_tools.py`)**: See [RESEARCH_ENGINE.md](RESEARCH_ENGINE.md) and [MATH_VERIFICATION.md](MATH_VERIFICATION.md).
- **Constrained tool protocol (`backend/tools/protocol.py`)**: Accepts only native `tool_calls` (when template `/props` and model capability allow), `<rigel_tool>`, `<tool_call>`, or ` ```rigel-tool `; masks ordinary fenced code blocks and untrusted external data.
- **Reasoning separation & adaptive control**: `ThinkTagSplitter` separates `<think>...</think>` into collapsible UI reasoning pills; `_apply_adaptive_reasoning_params()` applies `enable_thinking=False` or `reasoning_effort` strictly when verified against `chat_template` / `chat_template_caps`.
- **Isolation**: `SandboxExecutor` validates Docker daemon + `rigel-math` image availability before choosing Docker, cleanly falling back to Bubblewrap (`bwrap --unshare-all --die-with-parent --new-session`) when Docker is absent or unprivileged.

## Dual SearXNG & Private Networking

- **AI Hub Web UI** (`127.0.0.1:8000` local, `10.77.0.1:8000` private-LAN): decoupled from standalone `llama-server` (`8080`).
- **Personal SearXNG** (`10.77.0.1:8081` private-LAN, `127.0.0.1:8081` local) & **Agent SearXNG** (`127.0.0.1:8082`): deployable via Docker Compose, rootless Podman Compose, or external configured endpoints (`start.sh`).
- **Private Wi-Fi AP** (`infrastructure/networking/rigel-net.sh`): optional admin-invoked script creating concurrent AP `uap0` + `dnsmasq` + scoped `table inet rigel_hub` rules without flushing existing host firewall tables.


## Phase 7 implementation (2026-12-03)

The Hub remains a FastAPI application with bundled frontend assets, SQLite and filesystem storage. Original Rigel.cpp sources remain outside this checkout. `backend/inference/rigel.py` owns discovery/provenance/capability/admission policy; lifecycle owns the managed process and single inference turn lock; the HTTP client owns streaming transport. Build receipts hash original source content, server, diagnostic/CLI binaries and runtime shared libraries. The application rejects unverified/stale local builds at load time.

`backend/files` adds bounded content validation, immutable file registration and archive export. It never evaluates generated source. File tools share the existing registry, execution history, conversation/artifact tables and authenticated file serving. Versioned file endpoints coexist with existing `/api` endpoints. No new database migration was introduced.

This historical Phase 7 slice preceded the current Work services described below. Library/RAG adapters and MCP transports remain future scope.


## Work continuation (2026-12-03)

SQLite v6 WorkStore and WorkJobManager now provide persistent jobs and event replay. PodmanWorkRuntime owns isolated project execution. AutonomousWorkAgent is bound as the initial bounded runner through the existing protocol and ToolExecutionController; see WORK_RUNTIME.md. Earlier statements that these services do not exist are historical.


## Current Work services

GlobalResourceManager coordinates leases above the authoritative inference lifecycle. WorkStore persists project/job/event/tool/checkpoint/artifact references in SQLite v6. WorkJobManager owns a browser-independent asynchronous job worker; AutonomousWorkAgent reuses shared runtime validation and calls actual models through the original backend. PodmanWorkRuntime owns only Hub-labelled rootless containers. WorkspaceService provides anchored file access, safe imports, verified exports and content-addressed snapshots. Authenticated project/editor APIs share those same files and use expected hashes for concurrent saves. Bundled CodeMirror 6 extends the existing frontend rather than adding a second application service.

Durability boundaries are tool intent, tool result and meaningful file checkpoints. Ambiguous side effects are not replayed. Event notification queues only wake subscribers; replay comes from durable sequence numbers. Model context restores messages and results, with no KV-cache claim. Work containers stay offline until enforced VPN routing is verified.

## Phase11 additions (acceptance pending)

Library is a separate domain service (`backend/library`), sharing SQLite through migration7. Logical items, immutable versions/blobs and component retention are distinct. Mutable Work workspaces and Work CAS remain separate. API authorization wraps owner-scoped service lookups; Chat compatibility remains the configured-user domain. Previews run as bounded short-lived CPU processes, not inference requests. Frontend adds Library and a shared exact-version picker, plus Work event presentation/custom selectors. Existing persistent runtime events remain the source of technical evidence. See LIBRARY_STORAGE.md, WORK_V02_RUNTIME.md, RAG_INTEGRATION_PLAN.md and WHITEBOARD_INTEGRATION_PLAN.md.
