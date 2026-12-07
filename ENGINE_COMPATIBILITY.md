# Standalone Rigel Hub engine compatibility

Date: 2026-12-07. Hub is `/home/richard/Desktop/rigelcpp/rigel-hub`. Its independent Git history, original `origin`, branches and tags are retained. The original source release is `f89bed3`; `5cc5ba8` preserves the previously uncommitted application development. No remote writes occurred.

## Engine and configuration

The canonical engine is the sibling `/home/richard/Desktop/rigelcpp/rigel.cpp`, branch `rigel-next`, based on official upstream `56354d960f6da37d0de1d52f3cc5254b24298423` (after `b13040`). Binaries are `build-vulkan/bin/llama-server`, `build-vulkan/bin/rigel-inspect`, and the corresponding CPU paths. Builds include multimodal support. The existing frontend, backend, application tools, authentication, deployment/network scripts, model catalog and storage architecture remain intact.

The only application source adaptations are:

- Default engine discovery resolves the sibling repository after extraction. Explicit `inference.source_dir`, `binary_path` and `inspect_binary_path` remain supported. Invalid explicit binaries continue to fail closed. Canonical sibling builds take precedence over historical Hub-owned builds; those remain a fallback when no canonical binary exists. A focused health test caught the stale legacy build taking precedence for fresh configurations, and this order was corrected.
- Capability discovery prefers advertised `--rigel-capabilities` JSON over ELF markers for compiled source/streaming/ledger support. Malformed queries fail closed. Earlier engines retain their historical discovery path. Runtime compilation evidence does not certify every model/backend/optimization combination.
- `start.sh --telegram` reads the existing ignored Hub-local `.secret` instead of its former parent secret; these files were verified equal without printing their contents. Environment-based Telegram configuration is unchanged.
- The architecture-inventory comment and relocation/capability regression tests were updated. The unused editor `.bak` copy remains private on disk and is excluded from active source history going forward.

Private `config.toml` now points at the canonical Vulkan executables. Its other settings and profiles remain preserved. Virtualenv entry scripts were adjusted to the new directory. No dependency reinstall, database rewrite, model-profile reset, credential rotation or network change was performed. The old Hub path remains a symlink for existing references. Hub contains no full engine source copy; `data/backends` contains historical generated build artifacts only.

## Runtime data and startup

The original data directory, conversations, settings, uploads, authentication state, Telegram state, TLS certificates and private configuration moved intact with Hub. They remain ignored. Backups are under `../migration-backups/original-hub`; its readable runtime snapshot excludes protected `data/net`, whose original directory remains intact in the relocated installation. Keep these private files separate from tracked source and any distribution archive.

Start only the standalone application, without invoking LAN/gateway/search deployment:

```sh
cd /home/richard/Desktop/rigelcpp/rigel-hub
./start.sh --ai-only
```

This is the existing foreground startup command; it was not run to leave a permanent service. The existing authentication policy remains in effect. Existing `--private-lan`, `--offline-lan`, `--gateway-lan`, certificate and search scripts remain available but were not executed during migration. Do not use them merely to verify inference.

For a fresh installation, create `.venv`, install `requirements.txt` (and optional document dependencies as needed), copy `config.example.toml` to ignored `config.toml`, and set the existing inference path fields to the sibling engine. Machine-local runtime secrets and model weights are intentionally absent from tracked source. Network/deployment documentation stays in the existing root Markdown documents and `infrastructure` directory; configuration schema stays in `backend/config`, preserving the existing conventions.

The engine requires a build receipt matching actual source and binary hashes. Migration receipts are in `rigel.cpp/build-{cpu,vulkan}/rigel-build.json`. After an engine source change, rebuild and refresh provenance through the existing `scripts/build_backend.py` workflow (which defaults to a separate Hub-owned build); a stale receipt is intentionally rejected. Never copy a receipt from an unrelated binary.

## API, models and tools

All 41 original registered engine routes remain. Hub's health, model discovery, properties, slots, tokenization, input-token counting, metrics and chat-completion contracts remain available. Existing request construction, reasoning controls, JSON schemas/grammar, SSE content/reasoning/tool-call parsing, tool identifiers, finish reasons, usage, final timings, cancellation and errors are retained. `timings.rigel_mtp` remains an additive engine extension. Python execution, search, retrieval and orchestration remain owned by Hub.

Qwen4 is recognized by actual `qwen4exp` metadata; the engine supplies native architecture, tokenizer and template handling. The existing architecture catalog already included this registration, so no filename-based recognition was added. Source-backed Qwen4 supports the verified layout with all expert banks in the first shard and PLE data in the auxiliary shard. Other source layouts fail explicitly. Qwen3.6 and Gemma profiles and multimodal projector discovery remain supported. The exact conservative commands and experimental limitations are in `../rigel.cpp/docs/rigel/UPSTREAM_MIGRATION.md`.

Qwen4 GPU expert caches and Qwen4 MTP remain unverified combinations. Existing adaptive-MTP full-model numerical caveats remain in engine `P5B.md`/`P5C.md`. Tool calling and structured-output behavior must use a supported native parser/template and a working non-speculative path when an experimental speculation mode is incompatible. No external tool action was executed to validate the migration.

## Validation

81 distinct focused cases passed across the primary run and corrected subset/discovery reruns. This covers sibling Vulkan/CPU engine discovery, canonical-over-legacy precedence, invalid explicit paths, compiled capability evidence, model lifecycle/memory admission, launch arguments and environments, SSE parsing, reasoning/audio controls, native/fallback tools, cancellation, MTP metrics/configuration, Telegram mocks, provenance/doctor and `/api/health`. The initial combined run passed 79 of 80 checks and caught fresh configuration selecting a stale legacy build; after correcting discovery, all 27 cases in the affected integration subset passed. The added CPU-only discovery variant and the rest of the authority suite also passed. Logs are `../migration-backups/hub-{tests,relocation-tests,final-tests,final-rerun,cpu-discovery-tests}.log`.

Both compiled engine binaries report source/ledger/streaming support through the actual library query; Vulkan discovery identifies `Vulkan1` as the discrete device. Content-hash receipts verify both canonical builds. No frontend or orchestration rewrite was required. Existing private config now resolves the canonical binary; a fresh config does too. No live external application tool action or Telegram request was made.

The engine passed the short native/read-source Qwen4 pair with exactly matching 16-token outputs and reported top-10 probabilities, an eight-token Qwen3.6 source run, Gemma image/projector inference, native Qwen4 template/parser fixtures and a dense-model live API/SSE check. Historical validation reports retain their original scope; they are not claims about this new engine.

## Rollback

Stop only your own application/engine processes. The original Hub bundle is `../migration-backups/original-hub/history.bundle`, with binary patches, source/private-file snapshot and original audit beside it. Recover into a new empty directory; do not reset or clean the current repositories. Preserve `data/net` from the intact runtime directory because it was not readable for a separate backup. Restore the private original `config.toml` only when intentionally reverting engine paths. Engine backups and exact recovery details are in its migration report. No branch or tag was pushed.
