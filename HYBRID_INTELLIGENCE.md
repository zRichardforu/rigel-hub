# Hybrid Intelligence Architecture — Rigel AI Hub (Phase 3)

## Overview

Rigel AI Hub improves practical accuracy, latency, and token efficiency on constrained hardware (AMD Radeon RX 6550M 4 GB VRAM, ~14.3 GiB usable RAM, single loaded Rigel.cpp `llama-server` model) **without adding extra always-loaded routing, embedding, or neural reranker models**.

Core pipeline executed per turn in `backend/api/chat_stream.py`:

```text
User Turn + History
   │
   ▼
1. Deterministic EN/RU Intent Router (backend/tools/intent.py :: route_intent_and_tier)
   │  Multi-label classification across 14 categories + follow-up resolution
   │  Outputs RoutingDecision: intents, heuristic confidence, Tier A/B/C, research_depth, reasoning_level
   ▼
2. Task-Aware Context & Memory Budgeting (backend/context/manager.py :: ContextManager.build_prompt_messages)
   │  Dynamic slot allocation across system, persistent_memories, document_chunks_fts,
   │  messages_fts, rolling summary, recent turns, and compact tool schemas
   ▼
3. Tiered Execution & Adaptive Reasoning (chat_stream.py :: _apply_adaptive_reasoning_params)
   │  - Tier A: Zero tools, minimal prompt, enable_thinking=False (where template supports)
   │  - Tier B: Narrowed tool subset + deterministic verification/lookup + concise synthesis
   │  - Tier C: Full bounded loop, native/constrained fallback + escalation + Python self-correction
   ▼
4. Verification & Citation Integrity Gate
   │  - Math/physics symbolic + numerical / dimensional verification (backend/tools/math_tools.py)
   │  - Source URL & [S#] citation validation (backend/search/evidence.py :: validate_citations)
   ▼
5. SQLite v3 Persistence (`messages.orchestration_meta_json`, `persistent_memories`, `memories_fts`)
```

## Multi-Label EN/RU Intent Routing

`route_intent_and_tier()` supports both English and Russian prompts across all 14 categories in `INTENT_CATEGORIES`:
`casual_conversation`, `general_knowledge`, `current_information`, `technical_research`, `academic_research`, `mathematical_computation`, `mathematical_explanation`, `programming`, `code_execution`, `data_analysis`, `visualisation`, `image_understanding`, `document_analysis`, `multi_step_problem_solving`.

Contextual follow-up resolution (`_FOLLOWUP_PLOT_RE`, `_FOLLOWUP_CHECK_RE`, `_FOLLOWUP_FRESH_RE`):
- `"Now plot it."` / `"А теперь построй график."` extracts the prior mathematical formula/equation from recent conversation history and routes directly to `visualisation` (`plot_function`).
- `"Перепроверь вычисления."` / `"Verify that calculation."` re-extracts the formula/equation from history and routes with `verification_required=True`.
- `"А что насчёт последней версии?"` / `"Find newer sources"` inherits the prior user topic for `current_information` research.

Heuristic confidence scores in `RoutingDecision.confidence` (`0.72` / `0.86` / `0.94`) are explicitly tagged `"confidence_type": "heuristic"`.

## Task-Aware Context Budgeting

`ContextManager.build_prompt_messages()` computes per-turn token allocations against `n_ctx - reserve_output - tool_schema_tokens - 48`:
- **Tier A (`casual_conversation`, `general_knowledge`)**: Uses minimal system prompt (or omits it cleanly when `has_chat_template=False`), disables `persistent_memories`, `document_chunks_fts`, rolling summarization overhead, and caps recent history to at most 4 turns.
- **Tier B / C**: Retrieves up to 3 relevant `persistent_memories` via `memories_fts`, up to `fts_retrieval_limit` document attachment chunks, recent verbatim turns, optional `messages_fts` recall, and extractive rolling summaries when `summary_trigger_ratio` is crossed.
- **Graceful overflow handling**: Current user turn + instructions are never silently amputated; if combined prompt length exceeds active capacity, older history and documents are dropped and `overflow_warning` is emitted in the `context` event and status bar.
- **`breakdown` telemetry**: Exposed live via the NDJSON `context` / `done.orchestration.budget_breakdown` payload and inspected on demand in **⋯ → Performance diagnostics**.

## Persistent Contextual Memory

- Schema v3 (`backend/database/migrations.py`) adds `persistent_memories` + `memories_fts` (`porter unicode61` tokenizer, synchronized insert/update/delete triggers, EN+RU token sanitizer in `Database._sanitize_fts_query`) and `messages.orchestration_meta_json`.
- Managed explicitly through **Settings → Memory & Orchestration** and `/api/memories` (`GET`, `POST`, `PATCH`, `DELETE`), allowing users to add, edit, toggle (`enabled`), or delete stored facts cleanly.

## Template-Verified Adaptive Reasoning

`_apply_adaptive_reasoning_params()` inspects `llama-server /props` (`chat_template` and `chat_template_caps`) and the GGUF template:
- On **Tier A** or **verified Tier B deterministic math synthesis**, passes `chat_template_kwargs: {"enable_thinking": False}` *only* when `"enable_thinking" in chat_template`, or `reasoning_effort: "none"` *only* when listed in `chat_template_caps.reasoning_effort_levels` and not rejected.
- On **Tier C extended reasoning**, selects supported `reasoning_effort` levels (`"high"`, `"medium"`) only when advertised in `/props`.
- Never invents unsupported sampling or thinking fields on templates such as `VibeThinker-3B` or `llama3.2-1b`.
