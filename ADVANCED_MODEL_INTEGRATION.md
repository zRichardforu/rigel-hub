# Advanced Model Integration (`Qwen3.6-35B-A3B`) & Backend-Aware Admission

## Backend Capability Discovery (`backend/inference/capabilities.py`)

`probe_backend_capabilities()` inspects the active `llama-server` executable, sibling shared libraries (`libllama*.so*`, `libggml*.so*`), and `rigel-inspect` at runtime without assuming upstream behavior:
- Discovers CLI flags (`--device`, `--split-mode`, `--fit`, `--no-repack`, `-lm`, `--no-warmup`, `--parallel`, `--cpu-moe`, `--moe-cache-mib`, `--moe-cache-cpu-share`).
- Scans ELF strings for Rigel custom runtime controls (`GGML_RIGEL_EXPERT_SOURCE`, `GGML_RIGEL_EXPERT_STREAMING`, `GGML_RIGEL_MEMORY_MODE`, `GGML_RIGEL_HOST_MIB`, `GGML_VK_RIGEL_SCALED_MATMUL`).
- Discovers compute devices and distinguishes discrete vs unified topologies (`Vulkan1: AMD Radeon RX 6500M` discrete vs `Vulkan0: AMD Radeon 660M` unified).

## Backend-Aware Memory Admission (`backend/models/memory.py`)

`estimate_memory()` tracks virtual GGUF size separately from resident working set across two admission modes:
- **`in_memory`**: standard models and compact MoEs that fit resident VRAM + host RAM budgets (`fits_vram`, `fits_hybrid`, `tight_ram`, or `exceeds_memory`).
- **`rigel_out_of_core`**: large sparse MoEs (`expert_source=read`) when the discovered backend supports Rigel out-of-core execution. For `Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf` (`21,252.7 MiB` GGUF, 256 experts, `context=2048`, `f16` KV, `512 MiB` GPU cache, `1024 MiB` host cache):
  - Estimated VRAM: `2,781.2 MiB` (within `3,840 MiB` budget / `4,080 MiB` RX 6500M hardware)
  - Estimated Resident RAM: `1,536.0 MiB` (within `12,288 MiB` budget)
  - Status: `fits_hybrid`, `available=True`.
- When tested with `backend_supports_out_of_core=False` (simulating generic upstream `llama.cpp`), `estimate_memory()` rejects the same 21 GB model as `exceeds_memory`.

## Out-of-Core Lifecycle & Cancellation (`backend/inference/lifecycle.py`)

- **SHA-256 Caching**: Rigel's `expert-source` reader requires `GGML_RIGEL_EXPERT_MODEL_SHA256` when `GGML_RIGEL_EXPERT_SOURCE=read`. `InferenceManager` hashes once (cancellable in 8 MiB chunks) and caches `(path, size, mtime_ns) -> sha256` in `data/model_hashes.json` (`0o600`), cutting subsequent Hub load times to `2.53 s`.
- **Granular Progress & Cancel**: tracks `load_phase` (`Preparing model`, `Checking available memory`, `Unloading previous model`, `Verifying model checksum`, `Initializing backend`, `Preparing context`, `Ready`) and supports immediate abort via `POST /api/models/cancel-load`.
