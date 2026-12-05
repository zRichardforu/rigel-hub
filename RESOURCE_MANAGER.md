# Resource management

The GlobalResourceManager sits above the existing authoritative InferenceManager. It owns consumer leases, backend descriptors, queueing, cancellation and safe preemption; the existing lifecycle still owns model loading, telemetry, admission and process shutdown. There is one local primary inference process, not a second model lifecycle manager.

Leases identify consumer, model, backend, resource class, device and estimated/live memory. Registry capabilities cover local Rigel.cpp, optional external OpenAI-compatible endpoints and a reserved exclusive image resource. Conflicting LLMs unload before an exclusive image lease; no diffusion backend is implemented. External endpoints are optional and subject to URL policy.

When Chat/AI Search requests the local resource during Work, the manager requests a safe yield. Generation can be interrupted without executing partial calls; an active tool finishes at its atomic boundary. Work persists files/state, releases its lease, unloads its model and verifies process/resource release before Instant loads. Consecutive Chat turns share the configurable grace window. After it expires, Instant unloads, the Work model reloads and the worker resumes persisted context. KV cache is not restored.

If a tool exceeds the short yield threshold, Chat waits with an actual queued status. Cancelling Chat withdraws its yield request. A completed Work job cannot be resumed accidentally. Cancellation, pause and ambiguous crash recovery remain separate states. AI Search uses these same leases; ordinary SearXNG queries need no inference lease.

Real end-to-end evidence is in reports/live_work_recovery_2026-12-03.json: the model-driven Work job yielded, Instant answered Chat, memory release was verified, Work reloaded and completed without duplicate call IDs. That report's overall pipeline failed a separate controlled-repair gate; the independent interruption result passed. Newer runs are recorded separately in VALIDATION.md.

Admission preserves original Rigel.cpp Vulkan, expert caches, out-of-core policy and OS memory reserve. Measured RSS/VRAM are reported separately from managed cache limits. No large weights are downloaded automatically. Work internet access remains disabled regardless of lease availability.


Latest real Gemma end-to-end report reports/live_work_recovery_verified_2026-12-03.json passed the entire recovery pipeline, including controlled C++ repair. Instant was the actual Llama3.2 1B local model. Release/reload was verified, persisted Work resumed, no duplicate call IDs and no KV-cache restoration. See the verified timing report and VALIDATION.md. User requested pause afterwards; all owned validation stopped.
