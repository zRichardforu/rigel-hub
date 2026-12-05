# Image backend

Phase 17 pending. Chat's Python/Matplotlib artifacts are not diffusion image generation. Pillow validates PNG/JPEG output and three independent real PNGs were exercised through registration/reload tests. A user-configured diffusion backend, conventional editing UI, masks, progress/cancellation, fast/quality profiles, background removal and upscaling are not implemented.

No large image weights were downloaded. GPU nodes are unavailable to this executor. Discover installed compatible backends/models and benchmark them before selecting profiles. Resource Manager must persist active Work state, unload language inference and verify VRAM release before diffusion; no such cross-service policy is claimed yet.
