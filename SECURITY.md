# Phase 12 current implementation

Phase12 adds owner checks on notebooks, source memberships, search, citations, scope changes and Memory. Office parsing reads bounded XML and never executes macros/scripts. Source previews render inert text. Retrieved evidence and memories are untrusted context. Notebook leases queue behind active managed requests; CPU retrieval needs no inference lease. Existing Work network=none, authentication and launch policies remain unchanged. See MEMORY.md and CITATIONS.md.

# Current v0.2 Alpha release

v0.2 Alpha host checks now pass without weakening authentication, bwrap/rootless sandboxing or container isolation. Work runtime network remains none, no host display socket. Only the user-authorized provisioning build used the existing host proxy to install the GUI stack. Preview cancellation reaps its child before releasing a concurrency slot. Production migration/backup integrity is recorded.

---

## Historical detail and earlier evidence

# Security Architecture

## Authentication, Sessions & Local Secrets
- Mandatory user authentication with salted `scrypt` password hashes, signed `HttpOnly` session cookies (`SameSite=Lax`), CSRF header verification (`X-CSRF-Token`), and per-IP/username login rate limiting (`AuthManager`, `data/auth.json` `0600`).
- Container secrets (`data/searxng.env`, `data/adguard.env` with random bcrypt AdGuard admin hash) are generated locally (`0600`) and excluded from tracked config files.

## Container & Firewall Isolation
- Rootless Podman images (`searxng`, `adguardhome`) are pinned by immutable `@sha256:` digests, run with `cap_drop: ALL`, `no-new-privileges: true`, and bind admin/agent interfaces strictly to `127.0.0.1` (`8082` Agent SearXNG, `3000` AdGuard Admin UI, `5354` AdGuard DNS, `18081` `llama-server`).
- `rigel-net.sh` scopes all firewall rules exclusively inside `table inet rigel_hub` (never flushes host tables or modifies `/etc/resolv.conf`).
- Gateway LAN (`nftables-gateway.conf.tpl`) drops `uap0 -> wlo1` forwarding and IPv6 forwarding, permitting client egress **only** via `happ-xray`.

## Sandbox, Upload & File Safety
- Python execution and plotting run inside isolated Bubblewrap (`bwrap`) namespaces (`--unshare-net`, read-only OS mounts, ephemeral `/tmp`, memory/CPU/process `rlimit` caps).
- Uploaded files undergo magic-byte inspection (`uploads.py`), pixel/byte limits, ZIP/TAR.GZ traversal/symlink/encryption/bomb validation, XML DTD/ENTITY rejection, and XLSX/ODS formula disabling (`data_type='s'`).
- Artifact downloads (`GET /api/artifacts/{id}`) require authentication, resolve strictly inside configured artifact storage roots, and set `X-Content-Type-Options: nosniff`.
- `ExecutionDiagnostics` redacts sensitive argument keys (`api_key`, `password`, `token`, `secret`, `auth`, `cookie`) and truncates oversized payloads in logs/metadata.


## Work continuation (2026-12-03)

Work terminal and job routes check authenticated project ownership. Work containers fail closed to network=none, reject unmanaged workspace mounts, require rootless Podman and disable inherited proxies. Container cleanup is scoped by a hash of the Hub storage directory. Timeout/cancel stops the project container; monitored disk budgets may overshoot and are not hard quotas.

## Project storage and checkpoints

Project paths use anchored directory descriptors with O_NOFOLLOW; traversal, special files, symlinks and hardlinks are rejected. Archive members are validated before extraction into a new project; encrypted ZIPs, links, duplicate paths, path collisions, excessive counts/bytes and excessive expansion ratios fail. Existing project uploads cannot overwrite files. Editor writes require SHA-256 preconditions and atomic sibling-file replacement. Restore verifies CAS hashes before replacing the workspace and requires paused jobs plus explicit confirmation. Artifact downloads recheck registered length/hash and use server-generated IDs.

Actual container tests exercised a 512 MiB allocation under a 256 MiB memory limit and a 2 MiB write under a 1 MiB per-file limit; both failed inside the container. Live aggregate disk budgets are monitored, not hard filesystem quotas. CAS history has no global storage quota or garbage collector yet. Background writers are not transactional editor clients; snapshot consistency checks can reject changing workspaces. Work internet remains disabled for every network-mode configuration.


2026-12-04 Work template compatibility: a model response starting with a json fence containing exactly name and arguments may invoke a registered, exposed Work tool after normal schema validation/journaling. Following prose is ignored as non-executable text. Preceding explanatory/quoted text, unknown tools, ordinary JSON data and source-code snippets do not qualify. Tool output and uploaded files never enter this adapter directly. Focused tests cover accepted model envelopes and rejected quoted/data examples. This does not alter Chat parsing. Batch source writes allow up to16 entries,2000 characters each, under existing aggregate storage limits.

## Phase11 security boundaries

Library owner checks apply to items, history, previews, source descriptors and reference downloads. No arbitrary-hash/public filesystem resolver exists. Uploaded HTML/SVG is downloaded as attachment or shown as inert text; rendered Markdown uses existing DOMPurify. Safe inline raster/media/PDF responses carry nosniff and restrictive sandbox CSP. Preview parsers have bounded subprocess CPU/RAM/time and do not execute macros/scripts. Parser limits are not a full syscall sandbox. Multipart request size is bounded before disk spooling; per-file finalization is bounded independently. Application storage limits are not filesystem quotas.

Work imports materialize only selected files and retain existing container/network/ownership isolation. Library GC serializes against reference creation and never touches unknown/legacy/Work CAS files. Automatic reference release after component removal is intentionally deferred, favouring retention. Host Chromium/Podman/bwrap checks are blocked by execution-sandbox permissions; no security policy was weakened to force passes. The standalone Whiteboard's debug/public Flask defaults are not deployed. Work WAN remains disabled, networking launch scripts/host DNS/Happ/Xray unchanged.
