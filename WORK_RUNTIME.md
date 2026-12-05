# Work runtime

Updated 2026-12-03. SQLite v6 stores projects, jobs, ordered events, execution state, terminal logs, checkpoint records and artifact metadata. The async worker runs independently of browser connections. Stale active jobs become interrupted on startup. `/api/work/jobs/{id}/events` replays from `after_seq` or `Last-Event-ID`.

## Isolated computer

Build the image with `podman build --http-proxy=false -t rigel-work-ubuntu:24.04 -f infrastructure/work/Containerfile infrastructure/work`. Existing Ubuntu 24.04 is reused. Ubuntu does not provide the requested python3-pptx package in this build's package indexes; python-pptx 1.0.2 is installed in `/opt/work-venv` with the other document adapters supplied by apt.

Work requires rootless Podman. Each project mounts only its workspace and scratch directory. Containers use UID/GID 1000 mapped to the host user, read-only root, dropped capabilities, no new privileges, bounded tmpfs, CPU, memory including swap, PID and per-file limits. Container proxy inheritance is disabled. Shutdown selects the current Hub storage instance label rather than every Work container on the host.

All Work network modes currently resolve to `--network=none`. Tunnel availability does not prove rootless VPN routing or kill-switch enforcement. `vpn_egress` reports `vpn_egress_unverified_fail_closed`. External Work requests cannot access the internet; local tools remain available.

REST commands persist actor, command, directory, stdout, stderr, exit code and duration. NDJSON streaming provides stdout/stderr and the final result. An authenticated WebSocket provides a bounded PTY session. Text output is rendered as text and control sequences are scrubbed. Timeout, cancellation or storage overrun stops the project container, including descendants; subsequent commands recreate it with persistent files intact. Stopping a project also terminates other commands in that project. PTY disconnect ends that project's container.

Workspace and scratch total sizes and entry counts are monitored every 0.5 seconds during commands. This is a monitored budget, not a filesystem hard quota: concurrent writes can overshoot between scans. File size limits apply per file. A dedicated quota-backed filesystem remains necessary for strict aggregate disk containment.

## Autonomous execution

The default runner uses the shared ToolExecutionController, execution diagnostics, PendingTaskState, ContextResolver and CompletionValidator. It exposes real list/read/write/edit/search, batch file creation, patch application, command/Python/test execution, process inspection/stop, checkpoint, project export and artifact registration tools. File operations use anchored filesystem descriptors; generated commands and patches execute only through Podman. Uploaded files, command output and web content are untrusted.

Five effort policies change real tool, token, wall-time and repeated-failure budgets. Users can inspect and override these within server ceilings. Supported reasoning controls use the existing capability mapper; unsupported controls are not invented. Native function schemas are supplied only when backend template capabilities permit them. Textual protocol fallback remains available.

Tool intents are persisted before side effects, results afterwards. Ambiguous operations block automatic replay after a crash. Completed calls are consumed durably; remaining calls survive pause. Invalid native JSON produces feedback for a new model decision, never an execution or replay of that malformed call. Model thought examples are filtered before textual tool parsing.

Completion requires successful real verification and requested files. Empty CTest/Python test suites are rejected. CMake projects additionally receive an independent clean build and non-empty CTest run in scratch. After verified work, the runtime can register an actual ZIP without another model summary turn. Final links come exclusively from registered artifact IDs. These checks do not prove all requirements or test quality; live acceptance uses an independent arithmetic oracle.

Workspace snapshots use content-addressed blobs plus execution state; see WORKSPACES.md. Pause, resource yield and restart restore messages/results and files, never a claimed KV cache. Startup stops only stale containers owned by this Hub storage instance before recovering jobs.

## Phase 9C/10 implementation update

The current runner supports apply_patch through `git apply` inside Podman, verified export_project and register_artifact, anchored file services and workspace CAS snapshots. PendingTaskState tracks requested filenames; CompletionValidator checks their existence before completion; ContextResolver resolves queued follow-ups. Native tools are advertised only when the running backend's template capabilities report support. Unsupported native reasoning controls are not invented; the existing Chat capability mapper applies supported controls, while effort budgets always bound runtime work.

Generation cancellation now combines user cancellation, pause and resource-yield requests. An unfinished model response is discarded and its token use persisted; no partial tool call executes. The worker checkpoints files/state, yields its lease, and regenerates after resource resume. Tool operations remain atomic boundaries. Ambiguous interrupted side effects still require inspecting logs and restoring a known checkpoint; they are never blindly replayed.

Event subscribers page the SQLite event log and use bounded wake-up notifications. Notification overflow therefore cannot lose durable events. Model history is persisted in full while the prompt is bounded separately. Repeated failures are tracked per action, so successful reads do not reset a failing build loop. CTest output saying no tests were found cannot establish verification. These guards do not prove that model-written tests provide complete coverage.

WORKSPACES.md describes current project functionality. Live acceptance status remains in IMPLEMENTATION_CHECKPOINT.md and VALIDATION.md.


2026-12-04 Work template compatibility: a model response starting with a json fence containing exactly name and arguments may invoke a registered, exposed Work tool after normal schema validation/journaling. Following prose is ignored as non-executable text. Preceding explanatory/quoted text, unknown tools, ordinary JSON data and source-code snippets do not qualify. Tool output and uploaded files never enter this adapter directly. Focused tests cover accepted model envelopes and rejected quoted/data examples. This does not alter Chat parsing. Batch source writes allow up to16 entries,2000 characters each, under existing aggregate storage limits.
