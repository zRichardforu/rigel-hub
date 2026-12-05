# Model Capability & Memory Admission Profiles

Model profiles live in [`backend/models/catalog.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/models/catalog.py) (`_default_profile_for_model`), [`backend/runtime/profiles.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/runtime/profiles.py) (`ModelCapabilityProfile`), and [`backend/models/memory.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/models/memory.py) (`estimate_memory`).

## Calibrated Hardware Profiles (RX 6500M 4 GiB VRAM + 14.3 GiB RAM)

| Profile Key | Model(s) | Offload / Runtime Policy | Tool Reliability & Strategy |
|---|---|---|---|
| `gemma4_e4b` | `gemma4-e4b-Q4_K_M.gguf` (`Everyday`) | Hybrid `-ngl 14`, vision+audio `mmproj`, `q8_0` KV | High native (`max_tool_schema_tokens=900`), `hybrid_native` |
| `qwen25_coder_7b` | `Qwen2.5-Coder-7B-Instruct...` (`Coding`), `WhiteRabbitNeo...` (`Coding (WhiteRabbitNeo)`) | Hybrid `-ngl 16` | Low native (`0` schema), deterministic pre-call + XML fallback |
| `llama31_8b` | `Meta-Llama-3.1-8B-Instruct...` (`Conversation`) | Hybrid `-ngl 16` | Low native (`500` schema), deterministic pre-call + multi-step |
| `qwen36_35b_moe` | `Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf` (`Advanced`, 20.75 GiB) | Out-of-core MoE (`expert_source=read`, `--cpu-moe --no-repack -ngl 99`, `1024 MiB` host + `512 MiB` GPU cache, enforced Rigel budgets) | High native (`1400` schema), `hybrid_native` |
| `gemma4_26b_moe` | `gemma-4-26B-A4B-it-abliterated.i1-IQ1_S.gguf` (7.72 GiB MoE) | Hybrid `--cpu-moe --no-repack -lm mmap -ngl 99 -fa off -ctk f16 -ctv f16` | Medium native (`1000` schema), `hybrid_native` |
| `qwen38_27b` | `Huihui-Qwen3.8-27B-abliterated-UD-IQ2_S-MTP.gguf` (8.17 GiB dense) | Hybrid `-ngl 14 --no-repack -lm mmap --split-mode none --fit off` | High native (`1200` schema), `hybrid_native` |
| `qwen35_4b` | `qwen3.5-Q4_K_M.gguf` (4B + vision `mmproj`) | Hybrid `-ngl 26 --no-repack -lm mmap` | Medium native (`700` schema), deterministic + fallback |
| `qwen3_4b` | `qwen3-4b-abliterated-q4_k_m.gguf` (2.33 GiB) | Full GPU `-ngl 99 --no-repack`; explicit `_CHATML_JINJA` when template absent | Conservative (`0` schema without template), `<think>` reasoning supported |
| `qwen3_14b` | `Qwen3-14B-abliterated.i1-IQ1_S.gguf` (`Balanced`) | Hybrid `-ngl 26` | Fallback XML + deterministic |
| `vibethinker_3b` | `VibeThinker-3B-heretic-Q8_0.gguf` (`Think Mini`) | Hybrid `-ngl 20` | Deterministic pre-call |
| `llama32_1b` | `llama3.2-1b-uncensored.gguf` (`Instant`) | Full GPU `-ngl 99`; `_VICUNA_JINJA` when template absent | Deterministic tools only (`max_tool_schema_tokens=0`) |

## Catalog Disambiguation & Admission Transparency
- Duplicate variant labels are disambiguated automatically (`Coding` vs `Coding (WhiteRabbitNeo)`) while preserving curated primary selections in `curated_entries`.
- Colliding relative filenames across multiple configured model directories receive unique IDs.
- `estimate_memory()` reports itemized `admission_reason` strings specifying dense vs MoE expert count, `--no-repack` vs CPU repack allowance, KV cache size, compute overhead, out-of-core host/GPU caches, and OS safety margin.


## Measured Work capability (2026-12-03)

The table above describes historical Chat routing/profile heuristics, not certified Work reliability. GET /api/work/models/profiles separately returns discovery/admission and measured Work evidence from reports/work_model_profiles.json. Evidence matches model size/mtime metadata; changed weights invalidate that match. Native Work schemas are governed by actual backend template capability. No untested model is marked agent-capable.

Actual Vulkan trials cover Qwen2.5-Coder 7B, Gemma E4B and out-of-core Qwen3.6 35B-A3B. They include successful real tools, compilation failures, empty-test rejection gaps in older runtimes, timeouts and independent recovery gates. A model that loads or emits coherent text may still fail the complete project task. Trial versions/prompts/efforts differ, so timings do not establish a controlled model ranking. See BENCHMARK_RESULTS.md, VALIDATION.md and the raw reports for outcomes.


Latest saved evidence: Gemma E4B passed controlled real compiler-error repair, Python project recovery and Work/Instant interruption in reports/live_work_recovery_verified_2026-12-03.json. Current measured JSON marks repair/recovery tested and fresh C++ creation pending. Overall work is paused at user request. The summary producer needs to consume that verified report before being rerun; the current JSON includes it already.

Latest resumed Gemma High creation trial failed its live acceptance gate despite successful partial compilation; the measured profile retains repair/recovery successes separately. No fresh creation certificate is inferred from them. Final details are in the checkpoint and raw work_trials reports.
