"""Model capability profiles grounded in observed template and tool behavior."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.models.catalog import CatalogEntry


@dataclass(frozen=True)
class ModelCapabilityProfile:
    """Runtime orchestration profile calibrated for a specific model family/quant."""

    profile_key: str
    native_tool_reliability: str  # "high" | "medium" | "low" | "none"
    fallback_tool_reliability: str  # "high" | "medium" | "low"
    max_tool_schema_tokens: int
    prefer_deterministic: bool
    concise_schemas: bool
    supports_multi_step: bool
    supports_self_correction: bool
    max_tool_iterations: int
    max_recovery_attempts: int
    has_embedded_template: bool
    supports_native_reasoning: bool


def get_model_capability_profile(entry: CatalogEntry) -> ModelCapabilityProfile:
    """Resolve calibrated orchestration capability profile for a CatalogEntry."""
    orch = entry.orchestration_capabilities()
    key = entry.profile_key
    name_l = f"{entry.filename} {entry.label}".lower()
    has_tmpl = bool(entry.has_chat_template)
    native_rel = str(orch.get("native_tool_reliability") or "low")
    max_schema = int(orch.get("max_tool_schema_tokens") or 0)

    if key == "llama32_1b":
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="none",
            fallback_tool_reliability="low",
            max_tool_schema_tokens=0,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=False,
            supports_self_correction=False,
            max_tool_iterations=1,
            max_recovery_attempts=1,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=False,
        )

    if key == "llama31_8b":
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="low" if has_tmpl else "none",
            fallback_tool_reliability="medium",
            max_tool_schema_tokens=450 if has_tmpl else 0,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=3,
            max_recovery_attempts=1,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=False,
        )

    if key == "qwen25_coder_7b":
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="low",
            fallback_tool_reliability="medium",
            max_tool_schema_tokens=0,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=4,
            max_recovery_attempts=2,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=False,
        )

    if key == "vibethinker_3b":
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="low",
            fallback_tool_reliability="medium",
            max_tool_schema_tokens=0,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=False,
            supports_self_correction=False,
            max_tool_iterations=2,
            max_recovery_attempts=1,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=True,
        )

    if key == "qwen3_14b":
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="low",
            fallback_tool_reliability="medium",
            max_tool_schema_tokens=0,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=4,
            max_recovery_attempts=2,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=True,
        )

    if key in ("gemma4_e4b", "gemma4_26b_moe"):
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="high",
            fallback_tool_reliability="medium",
            max_tool_schema_tokens=max(900, max_schema),
            prefer_deterministic=False,
            concise_schemas=True,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=max(4, int(orch.get("max_tool_iterations") or 4)),
            max_recovery_attempts=2,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=True,
        )

    if key in ("qwen36_35b_moe", "qwen38_27b"):
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="high",
            fallback_tool_reliability="high",
            max_tool_schema_tokens=max(1200, max_schema),
            prefer_deterministic=False,
            concise_schemas=False,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=max(6, int(orch.get("max_tool_iterations") or 6)),
            max_recovery_attempts=2,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=True,
        )

    if key == "qwen35_4b" or ("qwen3.5" in name_l and "4b" in name_l):
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="medium",
            fallback_tool_reliability="high",
            max_tool_schema_tokens=700,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=4,
            max_recovery_attempts=2,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=True,
        )

    if key == "qwen3_4b" or ("qwen3" in name_l and "4b" in name_l):
        return ModelCapabilityProfile(
            profile_key=key,
            native_tool_reliability="none" if not has_tmpl else "low",
            fallback_tool_reliability="medium",
            max_tool_schema_tokens=0 if not has_tmpl else 400,
            prefer_deterministic=True,
            concise_schemas=True,
            supports_multi_step=True,
            supports_self_correction=True,
            max_tool_iterations=3,
            max_recovery_attempts=1,
            has_embedded_template=has_tmpl,
            supports_native_reasoning=True,
        )

    # Custom / unknown local GGUF
    is_weak = not has_tmpl or entry.total_bytes < 3_500_000_000
    return ModelCapabilityProfile(
        profile_key=key,
        native_tool_reliability=native_rel if has_tmpl else "none",
        fallback_tool_reliability=str(orch.get("fallback_tool_reliability") or "medium"),
        max_tool_schema_tokens=0 if is_weak else max_schema,
        prefer_deterministic=is_weak or native_rel in ("low", "none"),
        concise_schemas=True,
        supports_multi_step=not is_weak,
        supports_self_correction=not is_weak,
        max_tool_iterations=2 if is_weak else int(orch.get("max_tool_iterations") or 4),
        max_recovery_attempts=1 if is_weak else 2,
        has_embedded_template=has_tmpl,
        supports_native_reasoning=bool(orch.get("reasoning_support")),
    )
