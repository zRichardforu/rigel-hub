# Rigel AI Platform master specification

The user directive dated 2026-12-03 governs Phases 7A through 23. This repository remains the Hub; `../` is an obsolete inference copy. The authoritative inference source is `../../rigel.cpp`. Do not replace custom inference with upstream, overwrite reference projects or weights, download large models, commit or push without authorization.

Build a local, lazy-started ecosystem sharing authentication, model/resource management, validated artifacts, tools, SQLite state and bounded filesystem storage. Target: Ubuntu laptop, Ryzen 5 7535HS, approximately 16 GiB RAM and 4 GiB discrete Vulkan VRAM. Keep RAM for the OS, use explicit model unloading, enforce backend-aware admission and serialize heavy GPU services. No Kubernetes or Redis.

Required applications: Chat, persistent Work, Search and internal AI Search, Images, Notebook, existing Whiteboard, Library, Canvas, Voice, Automations, Desktop, Network and plugin/MCP foundations. Their phased implementation order and status are in ROADMAP.md and IMPLEMENTATION_STATUS.md. Planned interfaces are not operational features.

Chat uses lightweight models with explicit Instant/Auto/Thinking behavior. Work persists bounded agent jobs, checkpoints and events independently of browser connections. Server Work uses rootless Podman with only authorized workspace mounts and bounded CPU/RAM/PIDs/disk/time; Desktop execution uses explicit local permissions. Never expose host credentials, root mounts or container sockets.

An artifact is successful only after creation, validation and registration. Render structured artifacts independently of model prose; preserve multiple independent figures and verified downloadable document contents. Support multiple input attachments, safe filenames, genuine structured file formats and reload persistence. Shared Library references must survive deletion of unrelated conversations.

Reuse discovered BM25/embedding and Miro-like Whiteboard projects. Track source citations and provenance. Search URLs must have genuine destinations. Reader fetching must resist SSRF and rebinding. Work Browser is isolated; webpage data cannot grant tool permissions.

Preserve AP/DHCP/HTTPS/authentication and existing Happ routing. Private LAN provides server-side retrieval; Gateway LAN additionally routes general client internet through the approved route. Kill switch must fail closed, preserve local service access, and never flush unrelated firewall rules or replace host DNS. AdGuard serves Rigel clients separately.

Image diffusion must unload language models and verify memory release first. Voice must distinguish cascaded local STT/LLM/TTS from native speech inference. Automations persist schedules, execution keys, missed-run policy and notifications. Do not claim execution while laptop is off.

Acceptance requires real inference, generated-content verification, Work compile/error/recovery/export/disconnection, model switching, search/citations/SSRF, RAG isolation, actual images/audio, scheduling/restart, and real browser checks at 360/390/412/768/1280+ widths. Physical Android, networking and unavailable models/devices remain explicitly pending. Mock tests do not establish hardware or live model functionality.

Each phase records changed files, tests, startup/shutdown, limitations and measured benchmarks in a persistent checkpoint. Preserve data; back up before destructive migration. Never fabricate files, citations, shell output, benchmark results or completion status. Continue independent work when physical permissions or dependencies block a gate.
