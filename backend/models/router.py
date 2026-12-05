"""Optional deterministic rule-based model routing with sticky loaded-model stability."""

from __future__ import annotations

import re
from .catalog import CatalogEntry

_CODE_RE = re.compile(
    r"(?:\b(?:def |class |function |import |traceback|segfault|compile|cmake|python|rust|c\+\+|sql|bug|refactor|regex|dockerfile|script)\b|```|"
    r"(?:напиши код|исправь код|отлад|скрипт|питон|рефактор|программ\w+ на|алгоритм на))",
    re.IGNORECASE,
)
_REASON_RE = re.compile(
    r"(?:\b(?:prove|proof|theorem|derive|integral|derivative|differential|eigenvalue|matrix|optimize|algorithm|architecture|analyze deeply|step by step|calculus)\b|"
    r"(?:докажи|доказательств|производн|интеграл|матриц|оптимиз|глубок\w+ анализ|пошагово|дифференц))",
    re.IGNORECASE,
)


def _pick_preferred(candidates: list[CatalogEntry], keys: tuple[str, ...], currently_loaded_id: str | None) -> CatalogEntry | None:
    if currently_loaded_id:
        for e in candidates:
            if e.id == currently_loaded_id and e.profile_key in keys:
                return e
    for k in keys:
        for e in candidates:
            if e.profile_key == k:
                return e
    return None


def route_model(
    entries: list[CatalogEntry],
    *,
    prompt: str,
    has_images: bool = False,
    has_audio: bool = False,
    currently_loaded_id: str | None = None,
    manual_model_id: str | None = None,
    reasoning_mode: str = "auto",
) -> tuple[CatalogEntry | None, str]:
    """Select an appropriate model deterministically; manual choice always wins."""
    supported = [e for e in entries if e.architecture_supported]
    if not supported:
        return None, "No supported models available"

    if manual_model_id and manual_model_id != "auto":
        for e in supported:
            if e.id == manual_model_id or e.filename == manual_model_id:
                return e, "manual"

    fit_ok = [
        e
        for e in supported
        if e.available and e.healthy and (not e.memory_estimate or e.memory_estimate.fit_status != "exceeds_memory")
    ] or [
        e
        for e in supported
        if e.healthy and (not e.memory_estimate or e.memory_estimate.fit_status != "exceeds_memory")
    ] or [e for e in supported if e.healthy] or supported

    sticky = next((e for e in fit_ok if e.id == currently_loaded_id), None)

    # 0. Audio + Vision (or Audio-only) requests require an audio-capable model
    if has_audio:
        audio_models = [e for e in fit_ok if e.audio_supported and (not has_images or e.vision_supported)]
        if audio_models:
            if sticky and sticky in audio_models:
                return sticky, "auto:audio_sticky"
            return audio_models[0], "auto:audio"

    # 1. Vision requests require a vision-capable model
    if has_images:
        vision = [e for e in fit_ok if e.vision_supported]
        if vision:
            if sticky and sticky in vision:
                return sticky, "auto:vision_sticky"
            return vision[0], "auto:vision"

    # 2. Coding tasks -> coder profile (stay sticky if already on capable model unless sticky is tiny 1B)
    if _CODE_RE.search(prompt):
        if sticky and sticky.profile_key in ("qwen25_coder_7b", "qwen3_14b", "qwen36_35b_moe", "gemma4_e4b"):
            # If user is actively developing with another strong loaded model, avoid unneeded reload
            # unless sticky is only Instant/ThinkMini. Still pick qwen25_coder_7b when cold.
            if sticky.profile_key == "qwen25_coder_7b":
                return sticky, "auto:coding_sticky"
        coders = [e for e in fit_ok if e.profile_key == "qwen25_coder_7b"]
        if coders:
            return coders[0], "auto:coding"

    # 3. Complex reasoning or explicit Deep Thinking mode -> native reasoning profile
    wants_deep = reasoning_mode in ("thinking", "deep_thinking")
    if wants_deep or _REASON_RE.search(prompt) or len(prompt) > 600:
        reason_pref: tuple[str, ...] = (
            ("qwen3_14b", "qwen36_35b_moe", "vibethinker_3b", "gemma4_e4b")
            if reasoning_mode != "deep_thinking"
            else ("qwen3_14b", "qwen36_35b_moe", "vibethinker_3b", "gemma4_e4b")
        )
        chosen_r = _pick_preferred(fit_ok, reason_pref, currently_loaded_id)
        if chosen_r:
            suffix = "_sticky" if chosen_r.id == currently_loaded_id else ""
            return chosen_r, f"auto:reasoning{suffix}"

    # 4. Stick with currently loaded healthy model to avoid multi-second reload churn
    if sticky and (not has_images or sticky.vision_supported):
        return sticky, "auto:keep_loaded"

    # 5. Short lightweight query -> fast small model
    if len(prompt.strip()) < 100:
        fast = _pick_preferred(fit_ok, ("llama32_1b", "vibethinker_3b"), currently_loaded_id)
        if fast:
            return fast, "auto:lightweight"

    # 6. Default everyday assistant
    everyday = _pick_preferred(fit_ok, ("gemma4_e4b", "qwen3_14b", "llama31_8b"), currently_loaded_id)
    if everyday:
        return everyday, f"auto:{everyday.profile_key}"

    return fit_ok[0], "auto:fallback"
