# Phase 12 current implementation

Phase12 runs lexical RAG; no suitable local embedding model/dependency was verified, so semantic quality, embedding speed/RAM and hybrid Recall@k remain unknown. Extractors have explicit size/time/text limits, only UTF-8 text, no OCR installation, partial spreadsheet fidelity and no universal native source-viewer navigation. Structured learning output depends on the selected model; malformed/truncated output fails honestly. Generation interrupted by restart needs resubmission. Inactive historical evidence retains source bytes until safe purge; notebook deletion is not guaranteed immediate physical reclamation. Optional CPU embeddings are not OS-memory-quota isolated. Full independent answer-entailment grading and physical-device acceptance are not implied by valid references. See release report.

## v0.1 Alpha limits

Complex autonomous software development is experimental; C++ creation acceptance remains pending as a future benchmark, not an Alpha blocker. Specific model trial failures/successes are preserved without broad certification; untested categories are unknown. Partial file presence and successful process checks do not imply semantic task correctness. All manual project exports are labelled unverified. Continuation uses a new job on existing files and requires explicit inspection/recovery for ambiguous prior commands. Older jobs may have no recorded successful-verification checkpoint ID. Work internet is disabled, physical VPN/device acceptance is unverified, aggregate disk limits are monitored, CAS has no GC/global quota, and restore lacks a directory-rename crash journal.

# Rigel Work v0.1 Alpha

Phase8: implemented and verified. Phase9A: implemented and verified. Phase9B: implemented and verified. Phase10: implemented and verified according to the existing API, real Podman, Chromium, snapshot/import/export and recovery evidence.

Phase9C: **Implemented — experimental autonomous execution; complex project creation acceptance pending.** Failed C++ trials remain retained and did not pass. They are future agent-quality benchmarks and do not block this Alpha.

Alpha supports persistent jobs/projects, actual isolated offline tools, editor/import/export/checkpoints, durable event replay and resource leases. Model capability levels expose specific observed successes/failures, mixed observations or unknown, never broad certification. Failed jobs retain files and errors; Results shows present/missing requested files and checkpoint references. A successful process check is distinguished from overall task correctness. Continue creates a new job in the same project with a user-selected model and preserves the original history; ambiguous operations require explicit recovery first. Project ZIP exports are labelled unverified, including in their filenames.

Networking startup modes and container isolation are unchanged. Work internet is disabled pending independently verified VPN egress and fail-closed enforcement. Aggregate disk use is monitored, not hard quota backed; CAS history lacks GC/global quota; restore lacks a crash journal between directory renames. No weights downloaded, no commits/pushes. Next development milestone: **Phase11 — Rigel Library**.


## Previous evidence and details

# Known Limitations

1. **Video Attachment Frame Decoding Unavailable (`ffmpeg`/`ffprobe` not installed):**
   - Video containers (`.mp4`, `.mov`, `.mkv`, `.avi`, `.webm` video) pass magic-byte validation and record honest file/container metadata (`kind="video"`, byte size, MIME, limitation note), so uploads never silently drop or crash. However, `ffmpeg`/`ffprobe` is not installed on the host and the local `llama-server` runtime does not decode video frame streams.
2. **Audio Support Limited to Whisper / Multimodal Models:**
   - Only models paired with an audio projector (currently `Everyday` / `gemma4-e4b-Q4_K_M.gguf` via `mmproj-gemma-4-E4B-it-BF16.gguf`) accept `input_audio` parts; non-audio models reject audio turns with an explicit actionable error rather than fabricating transcriptions.
3. **`Gemma-4-26B-A4B` Out-of-Core MoE & Flash Attention Behavior on Current Engine:**
   - `gemma-4-26B-A4B-it-abliterated.i1-IQ1_S.gguf` contains external expert `.scale` tensors that trigger `external expert scales require a source association` under `GGML_RIGEL_EXPERT_SOURCE=read` in current `rigel.cpp`, and enabling Flash Attention (`-fa on`) on RX 6500M Vulkan produces degenerate repetition. Rigel AI Hub automatically configures `--cpu-moe --no-repack -fa off -ctk f16 -ctv f16`, running coherently in hybrid RAM+VRAM (~8.0 GiB RSS, ~2.0 GiB VRAM delta, 12.17 tok/s).
4. **Template-less Base/Abliterated Models:**
   - Models without an embedded GGUF chat template (e.g. `llama3.2-1b-uncensored.gguf`, `qwen3-4b-abliterated-q4_k_m.gguf`) use calibrated Jinja fallbacks (`_VICUNA_JINJA`, `_CHATML_JINJA`) and conservative `max_tool_schema_tokens = 0` so deterministic tool routing handles math/plots/files without overloading weak native tool parsers.
5. **Spreadsheet Security Constraint (`.xlsx` / `.ods` Formulas):**
   - Formula injection is explicitly disabled during spreadsheet generation (`data_type='s'`) and rejected if an `.xlsx` cell has `data_type == 'f'`.
6. **Gateway LAN Physical Client E2E Verification Pending:**
   - AdGuard Home DNS (`127.0.0.1:5354`), `happ-xray` interface detection, nftables rules (`nftables-gateway.conf.tpl`), and `rigel-net.sh` syntax/PID cleanup fixes are verified on the host; full live Wi-Fi client + kill-switch tunnel drop testing requires interactive `sudo` approval and a physical Wi-Fi client device.
7. **Work model reliability:** Model admission and coherent generation do not imply reliable autonomous execution. Actual trials and failures are retained in reports/work_model_profiles.json and BENCHMARK_RESULTS.md; no broad certification is inferred from a single task.

## Work implementation constraints (2026-12-03)

- External Work networking always fails closed to `network=none`. Enforced Podman VPN egress and tunnel-drop containment remain unverified. Local project operations work offline.
- Aggregate workspace/scratch disk usage is monitored, not hard quota backed; bursts may overshoot. Per-file/process/memory/CPU limits are enforced. Snapshot blobs have no garbage collector or global storage quota yet.
- CAS snapshots preserve bounded regular-file content and executable bits, not empty directories or symlinks. Restore stages and verifies data and rolls back ordinary failures; a crash between directory renames lacks a durable recovery journal.
- Editor saves detect stale content hashes. Arbitrary background writers are not transactional with snapshots or editor operations. Pause work before restoring; restore stops its project container.
- File search filters paths; the agent also has bounded content search. This is a lightweight editor, not a full desktop IDE. Browser directory uploads depend on browser support.
- Ambiguous commands after a crash require explicit inspection/recovery; automatic replay is blocked. KV cache restoration is not implemented.
- Browser tests do not replace physical-phone, Wi-Fi gateway, or VPN kill-switch testing. Existing physical-client observations are historical evidence, not new validation.
- Independent CMake/CTest audits establish real process success and test discovery, not comprehensive correctness. Controlled acceptance includes an independent calculator oracle.


## Latest continuation result

Final current-source full suite: **220 passed,no failures or skips,3 warnings,219.13s**. All validation processes exited. Projects/editor/safe imports/checkpoint/export implementation is present. Real model-driven repair and browser/restart/resource recovery passed earlier. Fresh complete C++ creation remains unaccepted: the resumed Gemma High run exhausted its failure budget after real builds and generated-test failures. Raw report reports/work_trials/cpp-gemma-high-resumed_2026-12-04.json; durable failed workspace/SQLite/CAS evidence reports/failed_high_final_2026-12-04/. Overall Phases9C/10 final acceptance is not marked complete. See latest IMPLEMENTATION_CHECKPOINT.md for remaining work.


## Current v0.2 Alpha limitations

- Complex autonomous software creation is experimental. The one actual GUI attempt failed at truncated tool JSON/deadline; no executable was produced or manually repaired. Toolchain readiness is independently verified.
- Browser auto-save defaults off and needs an active browser; no disconnected server auto-save queue. Work export ZIP integrity does not certify task correctness.
- Preview limits and unsupported states remain explicit:20MiB input,100k text,limited pages/rows,optional browser codecs; no RTF conversion or SVG rasterization. Uploaded active content is inert.
- Application storage limits are not OS quotas. References can retain deleted-component content; unknown crash orphans/caches are not automatically destroyed. Work CAS remains a separate domain. Complete binary backup requires the DB plus managed directories; DB-only export is insufficient.
- Profiles share base layers; Web uses installed offline Node/static tools and must report missing package dependencies. Provisioning is explicit and never enables Work WAN. GUI overlay size includes APT metadata/layers, not just installed payload.
- Active-time persistence is sampled every two seconds; abrupt power loss may lose that small interval. Model admission/cleanup is reported separately from active agent time.
- Advanced DOM activity is bounded; complete persistent events are available through authenticated NDJSON download. Measurements use warm ext4 cache, not raw SSD or isolated Library idle RSS.
- Original visual-reference attachments were unavailable for direct comparison; real Chromium screenshots were reviewed against the written design requirements. No physical-device or new VPN-egress/fail-closed claim. Work internet remains disabled.
