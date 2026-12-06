# Phase 12 current implementation

Run ./start.sh --local from rigel-hub; sign in and open Notebook or Memory in navigation. All previous LAN/offline/doctor launch modes remain. Create a notebook, add Library sources, wait for lexical-ready status, select a local model and ask sources. No embedding model download is needed. RIGEL_EMBEDDING_MODEL is optional and requires a separately verified local SentenceTransformer directory. Back up SQLite and referenced binary storage together before starting with a v7 database. See NOTEBOOK.md.

# Current v0.2 Alpha release

v0.2 Alpha is ready for local experimental use. Run ./start.sh --local (or an existing authenticated LAN mode); production DB is already schema7 with its pre-v7 backup retained. Select C/C++ or Linux GUI profile for pkg-config/X11/Xvfb, core/Python/Web/documents for existing base tools. Do not run unauthorized dependency installers. Full host test command: .venv/bin/python -m pytest -q. Read KNOWN_LIMITATIONS.md before autonomous complex tasks.

---

## Historical detail and earlier evidence

# Rigel Work v0.1 Alpha: launch and manual acceptance

From the existing installation:

```bash
cd /home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub
./start.sh --local
```

Open the exact address printed by the launcher (port8000; HTTP or HTTPS follows the existing TLS configuration). Authenticate, then select Work. Existing rootless Podman image `rigel-work-ubuntu:24.04` and local models are required; the runtime does not pull images or weights automatically. For a container-only readiness check use Work's environment indicator and Terminal. Existing setup/build instructions follow below.

For mobile browsers on the private Wi-Fi AP, launch one of:

```bash
./start.sh --private-lan
./start.sh --offline-lan
./start.sh --gateway-lan
./start.sh --gateway-lan --kill-switch
```

Use the printed Hub address at10.77.0.1:8000 from the connected device; use the launcher's printed scheme and existing certificate setup. Network/AP operations follow the existing privileged launch workflow. Work containers stay offline in every mode. Stop with `./stop.sh` when finished.

Manual desktop/mobile checklist (recommended widths360,390,412,768,1280):

- Switch Chat/Work; inspect observed model capabilities, including unknown levels.
- Create a project, upload a small ZIP or browser directory, open/edit/save a file, and confirm a stale-save conflict is reported.
- Ask for one short Python script; inspect real Activity/Terminal/Results, run it in Terminal and check its actual exit code/output.
- Create a checkpoint, edit a file, pause active work and restore the checkpoint with explicit confirmation.
- Close/reopen the browser during a short job and inspect replayed events. Cancel a job and inspect its retained files/errors. Continue in the same project with another compatible model from Results.
- Export a ZIP; confirm its unverified label and reopen its contents. Inspect/download partial files even when a job fails.
- On mobile, use Activity/Files/Terminal/Results tabs, check editor/terminal scrolling, theme and lack of horizontal page overflow.
- During a running Work job, send a brief Chat message and inspect actual paused/resumed resource states; this may use Instant. No fake percentage or successful-test claim should appear.

Autonomous execution is experimental. A model may fail to finish or produce incorrect files despite passing a process check. Complex C++ creation is a future quality benchmark, not an Alpha release gate. Preserve earlier successful verification checkpoints before continuing. Full networking, disk/CAS and crash-restore limits are in KNOWN_LIMITATIONS.md.

## Existing installation details

# Getting Started — Rigel AI Platform

## Prerequisites
- Ubuntu host with Python 3.12+ (validated on Python 3.14.4), Bubblewrap (`bwrap`), rootless Podman + `podman compose`, `hostapd`, `dnsmasq`, `nft`, `iw`.
- Authoritative original Rigel.cpp build deployed under `rigel-hub/data/backends/rigel-vulkan/bin/` with verified `rigel-build.json` (run `.venv/bin/python scripts/build_backend.py` from `rigel-hub` if rebuilding from `/home/richard/Desktop/rigelcpp/rigel.cpp`).
- Install Python dependencies:
  ```bash
  .venv/bin/pip install -r requirements.txt -r requirements-documents.txt
  ```

## Quick Diagnostics & Validation
```bash
# Hardware, provenance, shared-library linkage, models, ports, Wi-Fi & AdGuard status
./start.sh --doctor
# JSON doctor report
.venv/bin/python scripts/doctor.py --json
# Unified non-destructive acceptance check (+ optional --network-tests / --live-inference)
.venv/bin/python scripts/validate_host.py --network-tests --json
```

## Launch Modes
```bash
# 1. Localhost AI Hub + SearXNG (default)
./start.sh --local

# 2. Private LAN AP (Hub + server-side Personal Search only, no client WAN forwarding)
./start.sh --private-lan

# 3. Isolated Offline LAN AP (no external DNS, no SearXNG dependency, no forwarding)
./start.sh --offline-lan

# 4. Gateway LAN via Happ/Xray + dedicated AdGuard Home DNS (+ optional fail-closed kill switch)
./start.sh --gateway-lan
./start.sh --gateway-lan --kill-switch

# Clean shutdown of Hub, inference server, SearXNG, AdGuard, and AP/firewall state
./stop.sh
```
- When AdGuard Home is active (`--gateway-lan` or `--private-lan --adguard`), local AP clients resolve `https://rigel.local:8000` (if HTTPS certs initialized via `./start.sh --init-https`) and upstream DNS queries flow through `127.0.0.1:5354`; manage AdGuard locally at `http://127.0.0.1:3000` using credentials from `data/adguard.env`.


## Work continuation (2026-12-03)

To prepare Work, build infrastructure/work/Containerfile as rigel-work-ubuntu:24.04 with rootless Podman; see WORK_RUNTIME.md. The runtime never downloads an image automatically. Online Work networking is disabled pending enforced VPN egress verification.


In the Hub, switch to **Work**, create/select a project and choose a discovered model and effort. Upload ZIP/TAR.GZ, multiple files or a supported browser directory; imports create a new project and reject unsafe archive entries. Inspect measured model evidence in the selector; an available model may still be untested for Work.

Submit the task, then use Activity, Files, Terminal and Results. Closing the browser does not cancel the job. Reopen the job to replay missed events. The file editor saves with conflict detection; reload/review a diff after a stale-save warning. Pause a job before checkpoint restoration. Restore and project deletion require explicit confirmation. Export returns an actual registered ZIP. Terminal commands execute inside the project container only; local operations work without WAN access.

Budget controls expose tool calls, output tokens, wall time and failures. A failed/interrupted job retains its logs. If a command outcome is ambiguous after restart, inspect the files and logs and explicitly recover rather than replaying it blindly. Refer to WORK_RUNTIME.md and WORKSPACES.md for exact controls and limits.

## Phase11 development checkpoint

Start the Hub through the existing `./start.sh --local` (or an already supported authenticated LAN mode) and open Library. Upload a small text/PDF/image, organize it, open versions, and attach it using Chat's Library button. In Work select a project and use Library to materialize chosen sources; publish changed files with Save to Library. Work project exports retain explicit unverified labels. Auto-save new streamed Chat artifacts defaults off and can be enabled in Library; it needs the active browser.

Storage is under the configured data directory; `[library]` limits are described in config.example.toml. Before deploying a changed schema, back up SQLite consistently plus Library blobs and existing uploads/artifacts/work data. No automatic production file migration is run. `POST /api/library/migration/register` defaults to dry-run and never deletes originals.

This checkpoint is not a completed v0.2 Alpha release. On a normal permitted host run `.venv/bin/python -m pytest -q`, then real browser acceptance including tests/test_phase11_browser.py. Do not equate `scripts/run_tests_restricted.py` with the full host suite. For development GUI profiles first read `scripts/provision_work_profile.sh plan`; no package download or image provisioning is implicit in this release. Review the actual package transaction/sizes and authorize it before provisioning. Run scripts/verify_work_gui.py only afterward; no host display sockets are required or allowed. Bounded autonomous GUI acceptance remains pending; do not restart the historical multi-model matrix.
