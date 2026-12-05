# Reasoning Modes & Capability Controls — Rigel AI Hub

## Supported Modes (`frontend` & `backend/api/chat_stream.py`)

Rigel exposes four user-facing reasoning modes:
1. **`Auto`** (`auto`): adaptive tier-driven control — disables unnecessary thinking on Tier A quick answers where supported, leaves standard reasoning on Tier B/C, and enforces minimal thinking after deterministic verified tool completion (`det_all_succeeded`).
2. **`Instant`** (`instant`): sends `chat_template_kwargs={"enable_thinking": False}` (or `reasoning_effort="none"` where supported) and caps `max_tokens` (`<= 512`) for fast direct replies.
3. **`Thinking`** (`thinking`): enables native thinking (`enable_thinking=True` + balanced `reasoning_budget_tokens` capped to leave at least `320` response tokens inside `ctx_limit`).
4. **`Deep Thinking`** (`deep_thinking`): expands budget for extended multi-step analysis while preserving response headroom inside `2048` (`Qwen3.6-35B-A3B`) and `4096` contexts.

## Per-Model Capability Registry (`CatalogEntry.reasoning_capabilities`)

| Curated Model | Native Thinking | Format | Can Disable (`Instant`) | Supported Modes |
| :--- | :--- | :--- | :--- | :--- |
| **Everyday** (`Gemma 4 E4B`) | Yes | `gemma4_channel` (`<|channel>thought`) | Yes (`enable_thinking`) | `instant`, `auto`, `thinking`, `deep_thinking` |
| **Advanced** (`Qwen3.6-35B-A3B`) | Yes | `think_tags` (`<think>`) | Yes (`enable_thinking`) | `instant`, `auto`, `thinking`, `deep_thinking` |
| **Balanced** (`Qwen3-14B`) | Yes | `think_tags` (`<think>`) | Yes (`enable_thinking`) | `instant`, `auto`, `thinking`, `deep_thinking` |
| **Think Mini** (`VibeThinker-3B`) | Yes (always-on) | `think_tags` (`<think>`) | No | `auto`, `thinking`, `deep_thinking` |
| **Coding** (`Qwen2.5-Coder-7B`) | No | `none` | n/a | `instant`, `auto` |
| **Instant** (`Llama3.2-1B`) | No | `none` | n/a | `instant`, `auto` |

## Streaming Separation & Synthesis Recovery

- `ReasoningStreamParser` (`backend/inference/reasoning.py`) cleanly splits `reasoning_content`, `<think>...</think>`, and `<|channel>thought...<channel|>` across SSE chunks.
- `ToolProtocolStreamFilter` ensures internal tool tags never enter Markdown/KaTeX or reasoning panels.
- If a thinking model spends its generation budget inside reasoning/tools and finishes with empty `accum_content`, `chat_stream.py` executes a clean tool-less synthesis pass (`enable_thinking=False` when disableable) or emits a deterministic verified result instead of an empty assistant message.
- On the UI, reasoning is rendered in collapsible `details.reasoning-box` disclosures with saved open/closed state (`collapsed` by default, `expanded`, or `hidden` presentation preference in Settings).
