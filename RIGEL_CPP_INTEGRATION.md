# Rigel.cpp Integration

**Authoritative Engine Source:** `/home/richard/Desktop/rigelcpp/rigel.cpp`  
**Deployed Runtime Directory:** `rigel-hub/data/backends/rigel-vulkan/bin/` (`llama-server`, `rigel-inspect`, `llama-completion`, `lib*.so*`)  
**Provenance Receipt:** `rigel-hub/data/backends/rigel-vulkan/rigel-build.json`

## Discovery & Provenance Enforcement
- [`backend/inference/rigel.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/inference/rigel.py) and [`backend/inference/provenance.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/inference/provenance.py) verify:
  1. Source tree SHA-256 across `/home/richard/Desktop/rigelcpp/rigel.cpp` (`src`, `include`, `ggml`, `common`, `tools`, `CMakeLists.txt`).
  2. Runtime binary and shared-library SHA-256 under `data/backends/rigel-vulkan/bin/`.
  3. ELF dynamic linker health via `check_shared_libraries()` (`ldd` checking for missing `not found` `.so` targets + `--version` probe -> `1.1.0-dev (build 12856, commit 69d2efa8d)`).
  4. Strict match against `rigel-build.json` (`verified` vs `stale` / `broken` / `missing` / `unverified`).
- Old source under `rigel.cpp_copy` is never used as an inference backend.
- Both `scripts/doctor.py` and `GET /api/health` expose `backend_provenance` and Vulkan capabilities (`Vulkan1: AMD Radeon RX 6500M`).

## GGUF Architecture & Engine Flag Alignment
- `backend/models/gguf_meta.py` synchronizes `SUPPORTED_ARCHITECTURES` with `/home/richard/Desktop/rigelcpp/rigel.cpp/src/llama-arch.cpp` and file types `0..42` with `gguf-py/gguf/constants.py`.
- Managed out-of-core MoE execution (`Qwen3.6-35B-A3B`) passes `GGML_RIGEL_EXPERT_SOURCE=read`, `GGML_RIGEL_EXPERT_MODEL_SHA256`, `GGML_RIGEL_EXPERT_HYBRID=1`, `GGML_VK_RIGEL_SCALED_MATMUL=0`, `GGML_RIGEL_MEMORY_MODE=enforced`, `GGML_RIGEL_HOST_MIB=11264`, `GGML_RIGEL_VULKAN1_MIB=3584` and avoids silent CPU fallback.
- For `gemma-4-26B-A4B-it-abliterated.i1-IQ1_S.gguf`, empirical engine testing showed external `.scale` expert tensors fail under `expert_source=read` (`external expert scales require a source association`), so the Hub uses `--cpu-moe --no-repack --flash-attention off -ctk f16 -ctv f16`.
