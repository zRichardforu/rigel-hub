# Tool Orchestration & Protocol — Rigel AI Hub

## 3-Tier Execution Model

1. **Tier A (Direct Response)**:
   - Triggered for greetings (`casual_conversation`) and concise general explanations without external dependencies.
   - Injects zero tool schemas (`tool_schema_tokens = 0`), omits heavy research/citation instructions, and disables unnecessary chain-of-thought when the model template supports `enable_thinking`.
2. **Tier B (Focused Assist)**:
   - Triggered for single-domain math (`calculate`, `solve_equation`, `differentiate`, `integrate`, `matrix_operation`, `physics_calculate`), plotting (`plot_function`), focused coding, vision understanding, or quick current-info lookups.
   - Injects only the 1–3 relevant compact schemas within the model's `max_tool_schema_tokens` budget (or runs deterministic verified pre-calls for non-high native tool profiles).
3. **Tier C (Full Hybrid Reasoning)**:
   - Triggered for `multi_step_problem_solving`, `technical_research`, `academic_research`, `code_execution`, or `data_analysis`.
   - Allows iterative search/page opening up to `min(cfg.search.max_research_budget, routing.research_budget, profile.max_research_budget)` and bounded Python self-correction.

## Compact Schema Budgeting & Capability Escalation

- `ToolDefinition.to_openai_tool(compact=True)` (`backend/tools/registry.py`) uses `short_description` and strips redundant schema bloat.
- `_tools_within_budget()` in `backend/api/chat_stream.py` serializes compact schemas up to `orchestration.max_tool_schema_tokens` configured per model profile.
- **Capability escalation (`request_capability`)**: On narrow Tier B turns using native tool calling, the model also receives a lightweight `request_capability(category="web"|"math"|"python"|"plot", reason=...)` tool so it can dynamically unlock another tool family if the initial narrow subset is insufficient—subject to `tools.mode` and `search.enabled` policies.

## Model-Specific Capabilities (`backend/models/catalog.py`)

Each curated/discovered model exposes `CatalogEntry.orchestration_capabilities()`:
- **`Everyday` (`gemma4-e4b-Q4_K_M.gguf`)**: `native_tool_reliability="high"`, `max_tool_schema_tokens=900`, `preferred_verification="hybrid_native"`, vision + `enable_thinking` toggle supported.
- **`Coding` (`Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf`)**: Empirically observed emitting literal `{{"name": ...` text under native tool mode on Ubuntu search queries; set to `native_tool_reliability="low"`, `max_tool_schema_tokens=0`, using deterministic pre-calls + explicit fallback protocol without schema overhead.
- **`Balanced` (`Qwen3-14B-abliterated.i1-IQ1_S.gguf`)**: `native_tool_reliability="low"`, `max_tool_schema_tokens=0`, `repetition_penalty=1.10`, `enable_thinking` toggle supported.
- **`Think Mini` (`VibeThinker-3B-heretic-Q8_0.gguf`)**: `-ngl 20` hybrid GPU/CPU profile, `native_tool_reliability="low"`, `max_tool_schema_tokens=0`, `preferred_verification="deterministic_precall"`.
- **`Instant` (`llama3.2-1b-uncensored.gguf`)**: Template-less GGUF with Vicuna override (`_VICUNA_JINJA`) + stop sequences, `native_tool_reliability="none"`, `max_tool_schema_tokens=0`, concise unbracketed deterministic tool summaries.
- **`Advanced` (`Qwen_Qwen3.6-35B-A3B`)**: Blocked by default on 16 GB RAM hosts (`available=False`, `exceeds_memory`) unless explicitly overridden (`allow_over_budget=true`).
- **`Conversation` (`meta-llama-3.1-8b-instruct-abliterated.Q4_K_M.gguf`)**: Flagged `healthy=False` (`available=False` unless overridden) after independent CPU `-ngl 0` testing on both Vulkan and pristine upstream builds confirmed corrupted weights producing repeated `'G'` tokens.

## Constrained Fallback Protocol (`backend/tools/protocol.py`)

To prevent prompt injection and accidental code execution:
- Only **native OpenAI `tool_calls`**, explicit **`<rigel_tool>{"name": ..., "arguments": ...}</rigel_tool>`** / **`<tool_call>...</tool_call>`** XML envelopes, or **` ```rigel-tool ` fenced blocks** are parsed as tool invocations.
- Ordinary fenced code blocks (` ```python `, ` ```json `, etc.) and `<untrusted_external_content>` / `<untrusted_external_excerpts>` blocks are masked out before scanning.
- Parsed calls are filtered strictly against `allowed_names` for the current turn and subject to `tools.mode` (`auto`, `manual` approval pause, or `disabled`).

## Duplicate Protection & Bounded Python Self-Correction

- `ToolContext.seen_tool_calls` blocks identical `(name, canonical_arguments)` calls within the same turn to stop small-model infinite loops.
- `python_execute` failures compute a SHA-256 hash (`failed_code_hashes`) of the failing script; up to `cfg.tools.self_correction_retries` (`2` by default) retries are allowed when the model modifies its code, while repeating the identical failing snippet sets `duplicate_failed_code=True` and aborts further retries cleanly.
