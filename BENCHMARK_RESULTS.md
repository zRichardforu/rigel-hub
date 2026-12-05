# Benchmark Results

All measurements below were collected directly on the target laptop (`AMD Ryzen 5 7535HS`, `14667.4 MiB` total RAM, `AMD Radeon RX 6500M` `Vulkan1` `4080 MiB` VRAM, `/swap.img` `4096 MiB`) using `scripts/validate_host.py --live-inference` against `data/backends/rigel-vulkan/bin/llama-server` (`rigel.cpp` `1.1.0-dev` build `12856`, commit `69d2efa8d`).

**Probe prompt:** `"What is 7*8? Answer briefly in one sentence."` (`temperature=0.2`, `max_tokens=160` on re-run / `48` on initial sweep). Telemetry: `VmHWM` peak process RSS from `/proc/<pid>/status`, `Vulkan1` delta from `/sys/class/drm/card1/device/mem_info_vram_used`, and host `/proc/meminfo` swap delta across load -> generate -> unload.

| Model ID | Profile | Load (s) | TTFT (ms) | Prompt (tok/s) | Gen (tok/s) | Peak RSS (MiB) | VRAM Delta (MiB) | Swap Delta (MiB) | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `llama3.2-1b-uncensored.gguf` | `llama32_1b` | 3.43 | 51.4 | 801.46 | 88.98 | 1440.7 | 1355.7 | -0.5 | Healthy |
| `qwen3-4b-abliterated-q4_k_m.gguf` | `qwen3_4b` | 3.11 | 117.4 | 209.71 | 46.92 | 2544.2 | 2726.1 | +20.2 | Healthy |
| `qwen3.5-Q4_K_M.gguf` | `qwen35_4b` | 4.17 | 541.1 | 55.76 | 17.88 | 2784.4 | 2935.4 | +24.7 | Healthy |
| `Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf` | `qwen25_coder_7b` | 4.58 | 846.4 | 50.27 | 10.60 | 4626.7 | 2603.5 | +121.5 | Healthy |
| `Meta-Llama-3.1-8B-Instruct-abliterated.Q4_K_M.gguf` | `llama31_8b` | 4.00 | 979.6 | 49.56 | 9.31 | 4872.8 | 2499.1 | -1.1 | Healthy |
| `Qwen3-14B-abliterated.i1-IQ1_S.gguf` | `qwen3_14b` | 3.99 | 1348.5 | 15.78 | 5.86 | 3576.1 | 2449.4 | +37.9 | Healthy |
| `gemma4-e4b-Q4_K_M.gguf` | `gemma4_e4b` | 5.10 | 812.6 | 34.94 | 10.96 | 5331.1 | 2423.6 | 0.0 | Healthy |
| `gemma-4-26B-A4B-it-abliterated.i1-IQ1_S.gguf` | `gemma4_26b_moe` | 4.78 | 1857.0 | 16.82 | 12.17 | 8162.8 | 2001.6 | -27.1 | Healthy (`-fa off -ctv f16`) |
| `Huihui-Qwen3.8-27B-abliterated-UD-IQ2_S-MTP.gguf` | `qwen38_27b` | 6.66 | 9480.3 | 6.87 | 2.59 | 8568.4 | 2574.4 | -47.7 | Healthy (`--no-repack`) |
| `Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf` | `qwen36_35b_moe` | 26.79 | 2937.7 | 7.86 | 4.11 | 2571.1 | 2344.1 | +53.6 | Healthy (`expert_source=read`) |

### Key Empirical Findings
1. **Why 7.7–8.2 GiB Models Previously Failed Admission:** Under the generic `custom` profile with `no_repack=False`, `memory.py` reserved a 100% CPU repacking duplicate allowance (+6.5 to +8.0 GiB), pushing estimated host RAM to 13.3–16.7 GiB (>11.5 GiB safe limit). Enabling `--no-repack -lm mmap --split-mode none --fit off` kept measured RSS at ~7.2–8.4 GiB without swapping.
2. **Gemma 4 26B A4B Vulkan Fix:** During real `llama-server` testing, `flash_attention="off"` initially failed with `quantized V cache requires flash_attn to be enabled` until switching `kv_cache_type_k`/`v` to `"f16"` (`-fa off` prevents logit corruption on Vulkan1 for this IQ1_S MoE GGUF).
3. **Out-of-Core Qwen3.6-35B-A3B Efficiency:** `expert_source=read` (`GGML_RIGEL_MEMORY_MODE=enforced`, `1024 MiB` host cache, `512 MiB` GPU cache) keeps peak process RSS at just `2571 MiB` for a `20.75 GiB` GGUF while generating at `4.11 tok/s`.


## Work continuation (2026-12-03)

The initial container-only continuation did not benchmark models. Subsequent actual Vulkan Work trials are recorded below; scripted regression fixtures remain separate from this evidence.

### Measured Work container overhead (2026-12-03)

Command: `.venv/bin/python scripts/benchmark_work.py`. Raw result: `reports/work_container_benchmark_2026-12-03.json`. Four actual isolated `printf` invocations, first creates container, next three reuse it. Measured alongside regression activity, so not an isolated performance comparison.

- Cold end-to-end command: 2859.45 ms (includes rootless and image readiness checks and container creation).
- Warm end-to-end command median, three samples: 134.39 ms.
- Warm Podman exec median, excluding setup: 84.6 ms.
- Podman idle container memory sample: 1.237 MB, one process, memory limit 2.147 GB; container cgroup accounting does not include every host runtime process.
- Image size: 755,902,650 bytes.

Rootless/image readiness probes are cached after successful verification within the Hub process. No GPU/model, full Hub overhead, checkpoint snapshot, swap delta or interruption measurements were collected by this runner. No speedup against prior platform baselines is claimed.


## Real autonomous Work trials (2026-12-03)

Source: reports/live_work_high_2026-12-03.json. Original managed Rigel.cpp Vulkan backend, real local weights and Podman tools, no scripted model choices. These high-effort trials used older runtime versions; their failures informed the current parsing, verification and termination fixes.

| Model / task | Strict completion | Time (s) | Tool calls | Tool errors | Peak model RSS (MiB) | Peak device VRAM used (MiB) |
|---|---|---:|---:|---:|---:|---:|
| Qwen2.5-Coder 7B / create | failed | 688.03 | 40 | 16 | 3718.4 | 2631.0 |
| Qwen2.5-Coder 7B / repair | passed | 108.19 | 9 | 0 | 4624.0 | 2630.5 |
| Gemma E4B / create | failed | 727.09 | 11 | 0 | 5163.5 | 2543.8 |
| Gemma E4B / repair | failed | 307.67 | 10 | 1 | 5322.7 | 2464.4 |

In this pair of tasks, Qwen passed 1/2 strict gates and Gemma 0/2. This is a tiny sample, not a population success rate. Qwen's repair compiled and passed non-empty tests/export, but did not satisfy the later requirement to inspect an actual compiler-error log. Gemma's repair was marked completed by the older runner despite no tests found; strict acceptance rejects it. A tool error may be an intentional failed compiler invocation, so error counts alone do not measure reasoning quality.

Additional out-of-core Qwen3.6-35B-A3B trial: loaded with explicit isolated context4096, chose actual tools, then timed out after 926.69 s. Peak RSS2779.34 MiB and device VRAM2605.56 MiB; cold prompt processing approximately5.6 tok/s. Raw report: reports/live_work_moe_2026-12-03.json. Existing custom expert/cache flags were preserved. This larger model did not establish superior Work capability.

Independent recovery report reports/live_work_recovery_2026-12-03.json observed browser-independent continuation, verified snapshot restoration, paused-state restart and complete Work/Instant/Work interruption without duplicate calls. Chat elapsed3.90 s in that trial; it is not the whole unload/reload interruption latency. The overall pipeline failed its separate controlled C++ repair task. Current acceptance reports are recorded separately; earlier failures remain visible.

Peak device VRAM is total sampled device use, not isolated model allocation. RSS sampling is process-based, not whole-platform memory. Tests and other desktop activity overlapped some runs. Cold/warm load, TTFT, swap, idle Hub and checkpoint timing are not all remeasured by these task runners; older microbenchmarks above remain historical and are not directly comparable.


### Latest verified recovery run before user pause

reports/live_work_recovery_verified_2026-12-03.json: Gemma E4B, Low effort, default context4096, actual original Vulkan backend and Podman. Controlled C++ compiler-error inspection/repair completed4 calls in78.18s; browser Python project/recovery completed7 calls in216.69s (includes checkpoint, Hub restart and explicit resume); subsequent Work/Chat interruption job completed3 calls in51.01s (includes grace/model switching). All three gates passed in this run. One controlled-repair/Python/recovery run is not general model certification or a controlled comparison with the older failed prompts.

Actual transition intervals, reports/work_interruption_verified_timings_2026-12-03.json: yield to verified release1.306s; yield to Instant lease3.414s; Chat request wall3.57s; yield to Work resume19.847s including12s grace; verified Instant release to Work resumed4.180s. These are aggregate event intervals, not isolated load/unload benchmarks. RSS/VRAM task sampling for this recovery runner is unavailable; do not infer them from different runs. Source hashes are retained in reports; the final verification-only tool exposure was added after this run loaded its runtime.

Fresh C++ creation with isolated context6144 was stopped during setup/model loading on user request. It has no acceptance verdict and is not counted as a model failure. Earlier development failures remain under reports/work_trials. Work is paused, not fully accepted.


## 2026-12-04 actual creation trials

Same explicit C++ API task, Low effort, isolated context6144. Prompt/runtime adapters changed between runs; these are development trials, not controlled speed comparisons. All decisions came from local models.

| Trial | Verdict | Seconds | Peak RSS MiB | Peak device VRAM MiB |
|---|---|---:|---:|---:|
| cpp-batch3-rejected_2026-12-04 | False | 209.29 | 5336.1 | 2464.8 |
| cpp-coder-feedback_2026-12-04 | False | 96.36 | 4632.6 | 2660.8 |
| cpp-coder-protocol_2026-12-04 | False | 446.16 | 4568.6 | 2665.3 |
| cpp-gemma-batch16_2026-12-04 | False | 738.02 | 5604.4 | 2473.5 |
| cpp-qwen35_2026-12-04 | False | 171.71 | 3302.7 | 3002.8 |

Gemma batch3 rejection exposed an unnecessary platform limit, now16 bounded entries. Gemma batch16 wrote/compiled sources but failed negative arithmetic tests. Qwen3.5 failed CMake recovery. Coder initially returned JSON-fenced tool decisions unrecognized by the old adapter; no commands executed. The current Work adapter recognizes a leading registered-tool envelope and validates it before execution. Resumed Coder validation timings must be labelled as segmented rather than fresh creation latency.


### Resumed Gemma High final outcome

Raw report reports/work_trials/cpp-gemma-high-resumed_2026-12-04.json: acceptance **failed**, job failed,18 total completed tool calls across persisted job history. Resumed segment850.03s; peak model RSS5345.21MiB, peak device VRAM2471.59MiB (device total, not isolated delta). Model compiled an executable and exercised non-empty CTest, but generated a negative-addition expectation error and later introduced compiler errors while repairing. Eight failed run_tests attempts exhausted its budget. No accepted final export/oracle pass. Segment timing excludes original execution and battery pause and must not be used as fresh task latency. High uses different budgets/reasoning from prior Low runs; this is not a controlled speed comparison. No source repair decisions were scripted. Latest automated full suite220 passed219.13s remains a separate runtime regression result.
