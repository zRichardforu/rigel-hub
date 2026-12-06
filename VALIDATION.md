# Rigel v0.3 Alpha verified result

Final host regression:276 passed,0 failed,0 skipped,3 existing warnings in224.61s. Notebook/study generation, final-code live confirmation, bounded Work file smoke, killed-process index restart and Chromium acceptance passed. Lexical RAG is operational; semantic integration remains pending. See reports/phase12_release_report.md for measured scope and limitations.

# Phase 12 current implementation

Phase12 focused checks: .venv/bin/pytest -q tests/test_phase12_knowledge.py tests/test_phase12_browser.py. Full host suite: .venv/bin/pytest -q. Migration-copy rehearsal: .venv/bin/python scripts/verify_phase12_migration.py. CPU measurement: .venv/bin/python scripts/measure_phase12.py. Bounded installed-model validation: RIGEL_HUB_SKIP_DEFAULT_APP=1 .venv/bin/python scripts/validate_phase12_live.py. Do not run competing inference. Chromium screenshots are reports/ui/phase12. Runtime evidence and limitations are in reports/phase12_release_report.md.

# Current v0.2 Alpha release

Current full host release suite: **244 passed,0 failed,0 skipped,0 deselected,3 warnings in195.21s**. `reports/phase11_v02_release_verified.log`. Host, browser, migration, GUI and lease evidence are in reports/phase11_release_report.md. Older restricted failures below are historical and individually classified.

---

## Historical detail and earlier evidence

## Rigel Work v0.1 Alpha — stabilized release report

Ready for local Alpha use. Phase8,Phase9A,Phase9B and Phase10 are implemented and verified according to the existing evidence. Phase9C: **Implemented — experimental autonomous execution; complex project creation acceptance pending.** No failed calculator acceptance is claimed to have passed. Further repetitive C++ trials and the historical model matrix were stopped; they are future quality benchmarks, not Alpha blockers.

Final latest-source full suite: **222 passed,0 failed,0 skipped,3 warnings in176.40s**, reports/alpha_regression.log. All original220 regressions retained, plus2 Alpha tests. An initial run caught a missing continuation-endpoint import (221 passed,1 failed); it was fixed and the complete suite rerun. Failure log retained at reports/alpha_regression_initial_failure.log.

Bounded real-model smoke passed: reports/alpha_live_smoke.json. Existing Gemma E4B autonomously selected two tools, created/ran greet.py and observed28561; a real ZIP was registered. No calculator source/decisions were scripted. Scope is one short Python task, not broad agent certification. Browser mode switching/editor/import/export/terminal/cancellation/checkpoint checks are automated integration evidence (with actual Chromium/Podman where the existing suites specify), not all new live-model trials. Earlier real browser disconnection, checkpoint restore, interrupted Hub recovery and Work/Instant/Work transitions are reused from reports/live_work_recovery_verified_2026-12-03.json; they were not exhaustively rerun for Alpha. Physical desktop/mobile manual checklist is in GETTING_STARTED.md; physical-device/VPN egress acceptance is not claimed.

Alpha changes: API/UI partial-result summaries separate present files from verified completion, expose missing requested files and last actual compiler/test failure, retain last successful process-verification checkpoint and report verification regression. Existing files/checkpoints are preserved. Continue creates a distinct new job on the same project with a user-selected model, keeps original history, includes bounded prior diagnostics and blocks ambiguous operations pending explicit recovery. Project snapshots export with explicit unverified status/filenames and UI labels. Eight capability categories expose evidence-specific success/failure/mixed observations or unknown, with no general certification; source observations and model fingerprints are in reports/model_capability_observations.json. Failure does not mean an entire model capability is unsupported.

Launch instructions: from /home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub run ./start.sh --local, then open the exact printed address on port8000 and switch to Work. Existing --private-lan,--offline-lan,--gateway-lan,and --gateway-lan --kill-switch remain preserved. Use ./stop.sh for shutdown. GETTING_STARTED.md gives prerequisites, addresses and a short desktop/mobile acceptance checklist.

All authoritative backend policies, isolation, conversations/projects/checkpoints/artifacts and successful/failed trial reports preserved. No new weights, commits or pushes. Work internet remains disabled until independent VPN enforcement and fail-closed verification. Aggregate disk limits are monitored rather than hard quotas; CAS GC/global quota and a restore crash journal remain absent. Autonomous model errors and semantic correctness remain experimental limits.

Stabilization complete; stop here. Next development milestone: **Phase11 — Rigel Library**. No Phase11 implementation has been started.

## Prior implementation history

# Validation Report

All validation results below distinguish between user-reported pre-phase baselines, automated offline/sandboxed checks executed by the agent, live RX 6500M GPU inference + Bubblewrap runs, live rootless Podman DNS checks, and physical-device/root network tests left for manual host execution.

---

## 1. User-Provided Pre-Phase Real-Host Baseline
- Recorded directly as provided by the user on the Ubuntu laptop prior to Phase 7E–7G changes (not independently reproduced by the agent after edits):
  - `161 passed, 4 warnings in 109.16s`
  - Confirmed host hardware/environment: AMD discrete GPU (~4 GiB VRAM), ~14.3 GiB usable RAM, rootless Podman, Bubblewrap, HTTPS, concurrent Wi-Fi AP+STA, Android connectivity, Private LAN, healthy Personal/Agent SearXNG, working conversation API/streaming/export.

---

## 2. Agent-Executed Automated Regression Suite (Post-Phase 7H Hotfix)
- Command: `.venv/bin/python -m pytest -q` (cwd: `rigel.cpp_copy/rigel-hub`)
- Observed result: **`187 passed, 3 warnings in 281.87s`** (0 failed, 0 skipped; preserves all 175 Phase 7E–7G baseline tests plus 12 new executable Phase 7H startup-ordering & rollback tests).
- Scope covered:
  - **Phase 7H Gateway Startup Ordering & Rollback (`tests/test_phase7h_startup_ordering.py`, `12 passed`)**: executes real `start.sh`, `stop.sh`, and `infrastructure/networking/rigel-net.sh` in isolated sandboxed workspaces with state-tracking CLI shims verifying strict dependency order (`check-tun` -> `adguardhome` -> AdGuard DNS `5354` -> `uap0` + `10.77.0.1/24` + `nftables` + `hostapd` + `dnsmasq` -> `searxng-agent` -> `searxng-personal` -> `uvicorn`), missing AP IP rejection before `podman compose up -d searxng-personal`, service-specific error reporting for AdGuard / AdGuard DNS / AI SearXNG / Personal SearXNG / Hub `/healthz`, partial `Created`-container & network transactional rollback, unrelated container preservation, `--gateway-lan --kill-switch` & `--no-adguard`, `--private-lan`, `--offline-lan`, and repeated startup/shutdown cycles.
  - **Unit / API / Mocked inference tests**: `test_auth_and_security.py`, `test_database_and_migrations.py`, `test_p0_and_intent.py`, `test_phase3_hybrid.py`, `test_phase6_runtime.py`, `test_streaming_and_api.py`, `test_phase7e_runtime.py`, `test_phase7f_backend_models.py`, `test_authoritative_backend.py`, `test_networking_and_compose.py`, `test_gateway_adguard.py`.
  - **Real Bubblewrap (`bwrap`) sandbox tests**: `test_phase7g_documents_attachments.py`, `test_verified_files.py`, math/physics/plot verification tests.
  - **Real headless Chromium browser E2E**: `test_browser_e2e.py`.
  - Remaining 3 warnings are third-party pytest/Starlette/pytest-asyncio deprecation notices (`httpx`, `event_loop_policy`); the previous `PySocks` urllib3 warning was eliminated by adding `PySocks`.

---

## 3. Unified Non-Destructive Host Validation (`scripts/validate_host.py`) & `scripts/doctor.py`
- Command: `.venv/bin/python scripts/validate_host.py --network-tests --json` and `.venv/bin/python scripts/doctor.py`
- Observed results (post-Phase 7H):
  - `provenance_ok: true` (`version: 1.1.0-dev (build 12856, commit 69d2efa8d)`, `ldd_ok: true`, `missing_shared_libs: []`).
  - `discrete_vulkan_device: "Vulkan1"` (`AMD Radeon RX 6500M (RADV NAVI24)`, `4080.0 MiB` total).
  - `catalog_count: 12`, `unique_labels: true`, `unique_ids: true`.
  - `documents_ok: true` for all 6 adapters (`.xlsx`, `.docx`, `.pdf`, `.pptx`, `.odt`, `.ods`).
  - `bwrap`: `backend: "bwrap"`, `ok: true`, `artifact_count: 1` for `plt.savefig` + `plt.show` duplicate suppression.
  - `gateway_tunnel`: `interface: "happ-xray"`, `present: true`, `up: true`, `default_route: true`.
  - `network_tests`: `adguard_config_rendered: true`, `adguard_ok: true` (`AdGuardHome --check-config` inside rootless Podman exited 0), `dns_unchanged: true` (`/etc/resolv.conf` bit-for-bit unchanged).
  - `doctor.py`: `wlo1 (phy0)` AP+STA confirmed, `happ-xray UP`, `podman=True (rootless=True, net=netavark, compose=True, socket=ready)`, `ip_nonlocal_bind=0`.

---

## 4. Live Rootless Podman Selective Compose & Cleanup Verification
- Reproduced original host symptom before hotfix (`rigel-searxng-personal` left in `Created`, `rigel-searxng-agent` left `running`), ran `./stop.sh`, then verified selective startup after hotfix:
  - `podman compose --profile adguard up -d adguardhome` started **only** `rigel-adguard` (`running`), with zero SearXNG containers created, and `probe_dns_a_record('127.0.0.1', 5354, 'rigel.local')` returned `True`.
  - `podman compose up -d searxng-agent` started **only** `rigel-searxng-agent` (`running`), returning HTTP `200` on `http://127.0.0.1:8082/healthz`, without starting `rigel-searxng-personal`.
  - `./stop.sh` stopped and removed all Rigel containers cleanly (`podman ps -a --filter 'name=rigel-'` empty); `/etc/resolv.conf` SHA-256 (`ebdf5602...`) remained unchanged and `net.ipv4.ip_nonlocal_bind=0`.

---

## 5. Live Vulkan1 GPU & Real Bubblewrap E2E Prompts (`scripts/validate_host.py --live-inference`)
All prompts executed through FastAPI `TestClient`, real `InferenceManager` (`llama-server` on `Vulkan1`), and real `bwrap` sandbox in an isolated temporary directory on `gemma4-e4b-Q4_K_M.gguf`:
1. `"Explain how a hash table handles collisions."` -> HTTP 200, `tools_used: []`, completed answer.
2. `"Calc 169**2 using python"` -> HTTP 200, `tools_used: ["python_execute", ...]`, answered `28,561`.
3. `"Create two separate plots: y = x^2 and y = x^3"` -> HTTP 200, `tools_used: ["plot_function", "plot_function"]`, produced 2 distinct downloadable artifacts (`plot_1.png` 43,481 B and `plot_2.png` 37,879 B), `downloads_ok: true`.
4. Follow-up `"Use your tool and give me visualisation. Not code"` -> HTTP 200, resolved via context & pending task state to `["plot_function", "plot_function"]` without reverting to `169**2`.
5. Negative control `"Explain how Matplotlib works."` -> HTTP 200, `tools_used: []`.
6. `"Plot y = tan(x) from -4 to 4"` -> HTTP 200, `plot_function` -> downloadable `plot_1.png`.
7. `"Create a verified downloadable file main.cpp containing a C++ Hello World program."` -> `create_file` -> downloadable `main.cpp`.
8. `"Generate report.xlsx with headers Item and Qty and rows [['GPU', 1], ['RAM', 16]]."` -> `create_file` -> downloadable `report.xlsx`.
9. Multimodal (`red.png` + `note.txt` with `SecretCode=RIGEL777`) -> `gemma4-e4b` accurately reported red image and `RIGEL777`.
10. `edit-message` + `GET /api/conversations/{id}/export?format=markdown` -> verified user prompt preservation, tool execution log section, and `/api/artifacts/` links.

---

## 6. Pending Manual Host Acceptance (Requires Interactive Sudo + Physical Device)
Live privileged execution of `./start.sh --gateway-lan --kill-switch` on host (`sudo rigel-net.sh start --gateway`), verification of `uap0` + `10.77.0.1` + `nftables` forwarding across `uap0 <-> happ-xray`, leak-block testing against `wlo1` during a tunnel drop, and end-to-end Wi-Fi client device browsing (`uap0 -> dnsmasq -> AdGuard -> happ-xray`) require interactive `sudo` + a physical Wi-Fi client device and remain **pending manual verification**. See [NETWORKING.md](NETWORKING.md) for the exact command sequence.

## Work continuation validation (2026-12-03)

- Full suite before image/agent completion: `198 passed, 1 skipped, 3 warnings in 353.44s`. Skip was missing Work image; a later run supersedes it when recorded.
- Work image built successfully as `69a26fd39248`, 755,902,650 bytes. First build failed because apt could not locate python3-pptx; image recipe corrected to install python-pptx 1.0.2 in an isolated venv.
- Actual rootless Podman: `tests/test_phase9b_container_terminal.py`: `2 passed, 3 warnings in 16.88s`, zero skips. Tests compile and run real C++, probe host/cross-project/read-only/network boundaries, verify a timed-out background process cannot write later, stream real stdout/stderr and use authenticated PTY.
- Scripted agent tests: `tests/test_phase9c_work_agent.py`: `4 passed`. These use fake process results and scripted inference; they establish runtime policy only.
- No new Vulkan/model performance, physical Wi-Fi or VPN egress/kill-switch acceptance claimed. Work external network remains disabled.

Additional continuation checks:

- Work/agent/responsive Chromium checks after readiness-probe caching and stream UI changes: `10 passed, 3 warnings in 40.90s`. Chromium covers 360x780, 390x844, 412x915, 768x1024 and 1280x820 through the existing responsive Work test.
- Real-container calculator repair fixture passed with scripted inference: source writes, deliberate compiler failure, read/edit repair, successful build, CTest and executable. No simulated compiler/test output. No ZIP export and no live model capability claim.
- Full suite attempt after initial changes: `1 failed, 202 passed, 3 warnings in 220.00s`. Failure was the Phase 7H test helper reading state JSON concurrently with its writer's truncate. Added shared flock to the reader; targeted Phase 7H suite then returned `12 passed, 2 warnings in 45.50s`. All assertions and production networking logic retained.
- Latest queue + agent checks after pending-call replay, incomplete-export gate and follow-up preservation: `10 passed, 3 warnings in 10.52s`. Includes actual Podman calculator repair, unknown command outcome blocking, no repeated command after pause, failed test blocking, incomplete downloadable deliverable blocking, and follow-up persistence.
- `config.example.toml` validated against AppConfig; `node --check frontend/js/work.js` succeeded.

Final full regression run for this continuation: `.venv/bin/python -m pytest -q` returned **206 passed, 3 warnings in 307.44s (5:07), zero failed, zero skipped**. This run collected the suite before the last two additional agent guard tests; the subsequent/latest targeted queue+agent run includes those tests and returned **10 passed in 10.52s**. Rootless/image readiness caching and terminal rendering were separately covered by the 10-test focused Work/agent/Chromium run. No claim is made that this mixed automated evidence completes Phase 9C, Phase 10 or real-model/physical-device acceptance.


## User-requested pause: latest saved evidence (2026-12-03)

Latest completed full suite: **218 passed, 0 failed, 0 skipped, 3 warnings in235.21s**. Raw log reports/regression_218_235s_2026-12-03.log. This includes all existing baseline tests. Later verification-only native tool exposure and idle-project UI refinements passed focused agent12/12 and editor1/1 checks (10.24s and9.89s). A latest-source full rerun was explicitly interrupted for user pause after82 passed in64.24s; it must finish on resume before final acceptance. No skipped test is inferred from that interruption.

Real Gemma E4B recovery pipeline **passed**: reports/live_work_recovery_verified_2026-12-03.json. Actual local Vulkan generation selected tools; no scripted decisions. Controlled failing C++ fixture was compiled for real, model read compiler_error.txt and source, repaired addition, ran a real build/test command and passed independent clean CMake/CTest audit. Browser-created arithmetic job continued after browser close, restored a snapshot probe, stopped Hub during planning, restarted as interrupted, explicitly resumed, passed real tests and exported. A subsequent Work job yielded to Instant Chat, verified resource release and resumed/completed without duplicate call IDs. Missed event sequences were contiguous. Registered ZIP copies and SHA/CRC evidence are saved under reports/work_acceptance_artifacts.

Fresh autonomous C++ creation remains unaccepted. Earlier failures are retained in reports/work_trials, reports/live_work_high_2026-12-03.json and reports/live_work_moe_2026-12-03.json. The next context6144 creation trial was stopped during setup/model load for the user pause; no pass/fail model verdict. The independent creation oracle/CLI/ZIP gate remains required.

All owned validation processes, queued runners, inference and containers stopped cleanly for pause. No further runs scheduled. WORK internet stays disabled. Physical Wi-Fi/VPN egress/kill-switch acceptance was not performed. The two initial browser failures were traced to overwritten CSS and fixed by restoring exact saved stylesheet/history; corrected browser checks passed. No regression assertions were removed.


Latest completed full suite after explicit battery-pause resume: **220 passed,0 failed,0 skipped,3 warnings in219.13s**; raw reports/regression_220_final.log. This includes the TAR metadata pre-parse budget and nested static-module cache revalidation checks. Prior battery-interrupted140-pass run is superseded as a full regression gate. Live creation remains separately gated; automated fixtures do not certify a local model.


## Latest continuation result

Final current-source full suite: **220 passed,no failures or skips,3 warnings,219.13s**. All validation processes exited. Projects/editor/safe imports/checkpoint/export implementation is present. Real model-driven repair and browser/restart/resource recovery passed earlier. Fresh complete C++ creation remains unaccepted: the resumed Gemma High run exhausted its failure budget after real builds and generated-test failures. Raw report reports/work_trials/cpp-gemma-high-resumed_2026-12-04.json; durable failed workspace/SQLite/CAS evidence reports/failed_high_final_2026-12-04/. Overall Phases9C/10 final acceptance is not marked complete. See latest IMPLEMENTATION_CHECKPOINT.md for remaining work.

## Phase11 validation checkpoint

New tests in tests/test_phase11_library.py use real temporary SQLite/filesystem content and authenticated ASGI APIs. They cover versions/dedup/download hashes, owner boundaries (including history/preview/reference/source endpoints), folder cycles/collisions, symlinks/unsafe names/content spoofing, interrupted/oversize uploads, lazy extraction/FTS, archive traversal, exact historical Chat context/downloads, independent Work copies, GC/reference retention, migration restart/original preservation, slow inference/tool budgets and unchanged checkpoint reuse. Scripted model fixtures verify runtime behavior, not autonomous intelligence.

The host Playwright test tests/test_phase11_browser.py prepares real layout/upload/picker screenshots at all six required viewports; actual launch in this executor failed with Chromium sandbox_host_linux.cc Operation not permitted. Podman reports a read-only /run/user/1000/libpod chmod failure; bwrap reports no permission to create a namespace. These are failed/unavailable host gates, not passes or physical-device evidence. Original222-test Alpha log is retained unchanged. Restricted test logs preserve actual failures rather than disabling isolation to force a pass.

Actual failed GUI job recovered read-only: reports/phase11_gui_failure_evidence.json. It records1204.0689s for1200s budget,19 commands,4 lists and23 empty checkpoints; no compiler/source-generation success is claimed. No new live calculator trial could run. Deterministic GUI toolchain test is scripts/verify_work_gui.py, pending separately authorized image provisioning and permitted host execution.

Local service-only measurements: reports/phase11_library_performance.json, produced by scripts/measure_library.py with a16MiB fixture. This is warm filesystem/cache evidence, not HTTP throughput, idle daemon RSS or inference contention. No new model weights/downloads, production migrations or destructive cleanup were used for validation. See latest checkpoint/release JSON for current test counts and known gaps.

Latest actual Phase11 results and remaining gates are recorded in reports/phase11_release_report.md and reports/phase11_release.json. Phase11 is not marked complete.
