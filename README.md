# Rigel Work v0.2 Alpha

Unified Library, redesigned Work experience and runtime reliability are ready for local Alpha use. See [launch instructions](GETTING_STARTED.md) and [model/preview/security limits](KNOWN_LIMITATIONS.md). Complex autonomous GUI creation remains experimental: the one real model attempt failed; the offline C++/X11 toolchain passed independently.

---

# Rigel AI Hub

Self-hosted personal AI platform built around **Rigel.cpp / llama.cpp**, FastAPI, SQLite3 (WAL + FTS5), isolated Python/math sandboxing, offline KaTeX/Markdown rendering, and dual SearXNG integration.

## Quick Start

From `rigel.cpp_copy/rigel-hub/`:

```bash
# 1. Inspect hardware, binaries, models, ports, and Wi-Fi AP+STA support
./start.sh --doctor

# 2. Localhost-only safe mode (AI Hub at http://127.0.0.1:8000 + rootless Podman SearXNG)
./start.sh --local

# 3. AI Hub only (skip SearXNG containers)
./start.sh --ai-only

# 4. Private Wi-Fi AP deployment (10.77.0.1:8000 / 10.77.0.1:8081) — prompts for sudo & AP passphrase
./start.sh --private-lan

# 5. Offline LAN mode (isolated self-contained Wi-Fi AP + HTTPS, no internet/WAN required)
./start.sh --offline-lan

# 6. Optional private-LAN HTTPS setup (auto-run by --offline-lan if missing)
./start.sh --init-https
./start.sh --private-lan --https

# 7. Dual SearXNG containers only (rootless Podman Compose or Docker)
./start.sh --search-only

# 8. Clean shutdown (stops Hub, llama-server, SearXNG, and tears down uap0 AP/dnsmasq/nftables)
./stop.sh
```

On first launch without an existing user in `data/auth.json`, `./start.sh` invokes `scripts/manage_users.py` (or initializes from `RIGEL_PASSWORD` / `RIGEL_TOKEN` env var) and stores only a salted `scrypt` password hash with `0600` file permissions.

## Configuration

Copy `config.example.toml` to `config.toml` (auto-created on first `./start.sh` run) and adjust:

- `[models].directories`: paths scanned recursively for `.gguf` files (excluding `ggml-vocab-*.gguf` and treating `mmproj` / `clip` GGUFs strictly as attachable projectors).
- `[inference].binary_path`: leave empty to auto-discover `llama-server` in `rigel.cpp_copy/build*` or sibling builds, or set an explicit path.
- `[inference].vram_budget_mib` / `ram_budget_mib`: memory fit estimator limits (default tuned for 4 GB VRAM + 16 GB RAM).
- `[tools].mode`: `"auto"` (within configured limits), `"manual"` (prompts for UI confirmation), or `"disabled"`.
- `[tools].sandbox_backend`: `"auto"` (uses `docker` when available, falling back to `bwrap` Linux namespaces), `"docker"`, or `"bwrap"`.
- `[search]`: `personal_url` (`http://10.77.0.1:8081`) and `agent_url` (`http://127.0.0.1:8082`).

## Setting Rigel Search as Your Browser Default Search Engine

When the personal SearXNG instance is running (e.g. `http://10.77.0.1:8081` or `http://127.0.0.1:8081`):

### Firefox
1. Open the personal SearXNG URL (`http://10.77.0.1:8081` or `http://127.0.0.1:8081`).
2. Right-click the address bar (or open the Search Bar icon) and choose **Add "Rigel Search"** (via OpenSearch autodiscovery).
3. Open **Settings → Search → Default Search Engine** and select **Rigel Search**.

### Chromium / Chrome / Brave
1. Open **Settings → Search engine → Manage search engines and site search**.
2. Under **Site search**, click **Add**:
   - **Name**: `Rigel Search`
   - **Shortcut**: `@rigel`
   - **URL with `%s` in place of query**: `http://10.77.0.1:8081/search?q=%s` (or `http://127.0.0.1:8081/search?q=%s` in `--local` mode).
3. Click the three-dot menu next to **Rigel Search** and choose **Make default**.

### "Ask AI about this" Integration
- Install `infrastructure/searxng/personal/ask_ai_userscript.js` in Violentmonkey/Tampermonkey to add an **Ask AI about this** link next to each personal search result.
- Clicking it opens `http://<hub_host>:8000/?ask=...&url=...`, automatically creating a conversation prefilled with that result and enabling web search.

## Curated Models & Conversational UI

- Default Hub port is **8000** (`127.0.0.1:8000` or `10.77.0.1:8000`), avoiding port conflicts with standalone `llama-server` (`8080`), Personal SearXNG (`8081`), Agent SearXNG (`8082`), and internal managed inference (`18081`).
- The primary model menu exposes curated consumer-friendly profiles (**Everyday**, **Coding**, **Conversation**, **Advanced**, **Balanced**, **Think Mini**, **Instant**), defaulting to **Everyday** (`Gemma 4 E4B` + mmproj). Models load automatically on message send and switch cleanly on demand.
- Web research, Python sandbox execution, math verification, and plotting trigger automatically when helpful; low-level telemetry, model paths, and manual load/unload controls live under **Settings → Advanced Models** and **⋯ → Performance diagnostics**.

## Optional Systemd User Services

Unit templates are provided in `infrastructure/systemd/`:
- `rigel-hub.service`
- `rigel-searxng.service`

Copy to `~/.config/systemd/user/`, adjust paths if needed, then run:
```bash
systemctl --user daemon-reload
systemctl --user enable --now rigel-hub.service
```

## Documentation Index
- [ARCHITECTURE.md](ARCHITECTURE.md) — module layout, lifecycle, adaptive context budgeting, and tool orchestration.
- [HYBRID_INTELLIGENCE.md](HYBRID_INTELLIGENCE.md) — EN/RU multi-label routing, 3-tier execution, memory retrieval, and adaptive reasoning.
- [REASONING_CONTROLS.md](REASONING_CONTROLS.md) — unified streaming parser, 4 reasoning modes, capability gating, and legacy turn sanitization.
- [AUDIO_SUPPORT.md](AUDIO_SUPPORT.md) — native Gemma 4 audio encoding, GStreamer OGG/WebM/M4A normalization, mic capture, and optional LAN TLS.
- [TOOL_ORCHESTRATION.md](TOOL_ORCHESTRATION.md) — compact schema budgets, capability escalation, model profiles, and §18 protocol security.
- [RESEARCH_ENGINE.md](RESEARCH_ENGINE.md) — dual SearXNG deployment options, granular diagnostics, BM25 evidence ranking, and citation audits.
- [MATH_VERIFICATION.md](MATH_VERIFICATION.md) — symbolic/numerical/dimensional math & physics checks, plotting, and bounded Python self-correction.
- [BENCHMARK_RESULTS.md](BENCHMARK_RESULTS.md) — empirical Baseline vs Final metrics comparing Direct, Static-Tools, and Adaptive Hybrid modes.
- [SECURITY.md](SECURITY.md) — auth, SSRF protection, sandbox isolation, firewall rules, and threat boundaries.
- [MODEL_PROFILES.md](MODEL_PROFILES.md) — GGUF discovery, projector matching, memory estimation, and 4 GB VRAM / 16 GB RAM recommendations.
- [VALIDATION.md](VALIDATION.md) — test ledger distinguishing passing, mocked, blocked, and untested checks.
- [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) — hardware constraints, external search dependencies, and current gaps.
