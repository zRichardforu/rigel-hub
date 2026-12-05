"""Recursive GGUF catalog, curated profiles, split grouping, and projector matching."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend.config.loader import discover_inspect_binary, discover_server_binary
from backend.config.schema import AppConfig, ModelProfileConfig
from .gguf_meta import GGUFMetadata, inspect_gguf
from .memory import MemoryEstimate, estimate_memory

if TYPE_CHECKING:
    from backend.inference.capabilities import BackendCapabilities


_SPLIT_RE = re.compile(r"^(?P<stem>.+)-(?P<idx>\d{5})-of-(?P<total>\d{5})\.gguf$", re.IGNORECASE)

# Explicit verified Vicuna-style template for template-less base/uncensored Llama 3.2 1B GGUFs
_VICUNA_JINJA = (
    "A chat between a curious user and an artificial intelligence assistant.\n"
    "{% for m in messages %}"
    "{% if m['role'] == 'system' %}{% if m['content'] | trim %}{{ m['content'] | trim }}\n{% endif %}"
    "{% elif m['role'] == 'user' %}USER: {{ m['content'] | trim }}\n"
    "{% elif m['role'] == 'assistant' %}ASSISTANT: {{ m['content'] | trim }}\n"
    "{% endif %}"
    "{% endfor %}"
    "{% if add_generation_prompt %}ASSISTANT:{% endif %}"
)

# Explicit verified ChatML template for Qwen3 / template-less ChatML GGUFs
_CHATML_JINJA = (
    "{% for m in messages %}"
    "{{ '<|im_start|>' + m['role'] + '\n' + (m['content'] | trim) + '<|im_end|>\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)

CURATED_SLOTS: tuple[tuple[str, str, str], ...] = (
    ("gemma4_e4b", "Everyday", "General assistant, vision, web research"),
    ("qwen25_coder_7b", "Coding", "Programming"),
    ("llama31_8b", "Conversation", "Extended conversations"),
    ("qwen36_35b_moe", "Advanced", "Complex reasoning"),
    ("qwen3_14b", "Balanced", "General reasoning"),
    ("vibethinker_3b", "Think Mini", "Lightweight reasoning"),
    ("llama32_1b", "Instant", "Fast simple tasks"),
)

CURATED_ORDER = {k: idx for idx, (k, _, _) in enumerate(CURATED_SLOTS)}
CURATED_LABELS = {k: (lbl, purp) for k, lbl, purp in CURATED_SLOTS}


@dataclass
class CatalogEntry:
    """Resolved selectable model entry with metadata, projector, and curated identity."""

    id: str
    path: Path
    filename: str
    label: str
    purpose: str
    profile_key: str
    architecture: str
    architecture_supported: bool
    quantization: str
    size_label: str
    total_bytes: int
    split_files: list[Path]
    projector_path: Path | None
    projector_name: str | None
    vision_supported: bool
    identity_name: str = ""
    audio_supported: bool = False
    audio_projector_type: str = ""
    duplicate_group: str = ""
    is_duplicate: bool = False
    is_curated: bool = False
    curated_primary: bool = False
    available: bool = True
    availability_note: str = ""
    healthy: bool = True
    health_note: str = ""
    context_train: int | None = None
    has_chat_template: bool = False
    chat_template: str = ""
    effective_profile: dict[str, Any] = field(default_factory=dict)
    memory_estimate: MemoryEstimate | None = None
    mtp_support: dict[str, Any] = field(default_factory=dict)

    def orchestration_capabilities(self) -> dict[str, Any]:
        """Measured model-specific orchestration limits and strategy settings."""
        eff = self.effective_profile
        return {
            "native_tool_reliability": eff.get("native_tool_reliability", "low"),
            "fallback_tool_reliability": eff.get("fallback_tool_reliability", "medium"),
            "max_tool_schema_tokens": int(eff.get("max_tool_schema_tokens", 600)),
            "recommended_context": int(eff.get("context") or 4096),
            "reasoning_support": bool(eff.get("reasoning_support", self.profile_key in ("gemma4_e4b", "qwen36_35b_moe", "qwen3_14b", "vibethinker_3b"))),
            "vision_support": self.vision_supported,
            "audio_support": self.audio_supported,
            "preferred_verification": eff.get("preferred_verification", "deterministic_precall"),
            "max_tool_iterations": int(eff.get("max_tool_iterations", 4)),
            "max_research_budget": int(eff.get("max_research_budget", 2)),
            "enable_adaptive_reasoning": bool(eff.get("enable_adaptive_reasoning", True)),
            "has_embedded_chat_template": self.has_chat_template,
            "stop_sequences": list(eff.get("stop_sequences") or []),
        }

    def reasoning_capabilities(self, active_props: dict[str, Any] | None = None) -> dict[str, Any]:
        """Template- and hardware-verified reasoning capability registry for UI & runtime."""
        props = active_props or {}
        tmpl = str(props.get("chat_template") or self.chat_template or "")
        caps = props.get("chat_template_caps") or {}
        arch = self.architecture.lower()
        name_l = self.filename.lower()

        has_enable_thinking = ("enable_thinking" in tmpl) or bool(caps.get("supports_thinking"))
        has_channel_thought = "<|channel>thought" in tmpl or "gemma4" in arch
        has_think_tags = "<think>" in tmpl or self.profile_key in ("qwen3_14b", "qwen36_35b_moe", "vibethinker_3b") or arch in ("qwen3", "qwen3moe", "qwen35", "qwen35moe")

        if self.profile_key in ("qwen25_coder_7b", "llama31_8b", "llama32_1b"):
            native_reasoning = False
        elif has_channel_thought or has_think_tags or bool(self.effective_profile.get("reasoning_support")):
            native_reasoning = True
        else:
            native_reasoning = False

        if self.profile_key == "vibethinker_3b":
            can_disable = False
            supports_tmpl_toggle = False
        else:
            supports_tmpl_toggle = has_enable_thinking
            can_disable = native_reasoning and (has_enable_thinking or "none" in (caps.get("reasoning_effort_levels") or []))

        if not native_reasoning:
            r_fmt = "none"
            supported_modes = ["instant", "auto"]
            unsupported_reasons = {
                "thinking": "This model has no native thinking tokens (uses structured prompt guidance if forced).",
                "deep_thinking": "This model has no native thinking tokens; use Everyday, Balanced, or Think Mini for native reasoning.",
            }
        elif not can_disable:
            r_fmt = "think_tags"
            supported_modes = ["auto", "thinking", "deep_thinking"]
            unsupported_reasons = {
                "instant": "This reasoning model always emits <think> blocks (chat template cannot disable thinking).",
            }
        else:
            r_fmt = "gemma4_channel" if has_channel_thought else "think_tags"
            supported_modes = ["instant", "auto", "thinking", "deep_thinking"]
            unsupported_reasons = {}

        # Optional hardware / audio cap check from loaded /props when available
        audio_live = self.audio_supported
        if "audio" in (props.get("modalities") or {}):
            audio_live = bool(props["modalities"]["audio"])

        return {
            "native_reasoning": native_reasoning,
            "can_disable_reasoning": can_disable,
            "supports_budget": native_reasoning,
            "supports_template_toggle": supports_tmpl_toggle,
            "prompt_guidance_only": not native_reasoning,
            "reasoning_format": r_fmt,
            "supported_modes": supported_modes,
            "unsupported_reasons": unsupported_reasons,
            "audio_supported": audio_live,
            "audio_projector_type": self.audio_projector_type,
        }

    def to_curated_dict(self) -> dict[str, Any]:
        """Minimal user-facing descriptor hiding low-level quant/size/VRAM clutter."""
        rcaps = self.reasoning_capabilities()
        caps: list[str] = []
        if self.vision_supported:
            caps.append("Vision")
        if self.audio_supported:
            caps.append("Audio")
        if rcaps["native_reasoning"]:
            caps.append("Reasoning")
        if self.profile_key == "qwen25_coder_7b":
            caps.append("Code")
        if self.memory_estimate and self.memory_estimate.admission_mode == "rigel_out_of_core":
            caps.append("Out-of-Core")
        return {
            "id": self.id,
            "label": self.label,
            "purpose": self.purpose,
            "profile_key": self.profile_key,
            "capabilities": caps,
            "vision_supported": self.vision_supported,
            "audio_supported": self.audio_supported,
            "reasoning_capabilities": rcaps,
            "admission_mode": self.memory_estimate.admission_mode if self.memory_estimate else "in_memory",
            "available": self.available,
            "availability_note": self.availability_note,
            "healthy": self.healthy,
            "health_note": self.health_note,
        }

    def to_dict(self) -> dict[str, Any]:
        """Full technical descriptor for Advanced Model Settings."""
        base = self.to_curated_dict()
        base.update(
            {
                "path": str(self.path),
                "filename": self.filename,
                "architecture": self.architecture,
                "architecture_supported": self.architecture_supported,
                "quantization": self.quantization,
                "size_label": self.size_label,
                "work_name": self.identity_name or self.filename.removesuffix(".gguf"),
                "total_bytes": self.total_bytes,
                "size_gb": round(self.total_bytes / (1024**3), 2),
                "split_count": len(self.split_files),
                "projector": str(self.projector_path) if self.projector_path else None,
                "projector_name": self.projector_name,
                "duplicate_group": self.duplicate_group,
                "is_duplicate": self.is_duplicate,
                "is_curated": self.is_curated,
                "curated_primary": self.curated_primary,
                "context_train": self.context_train,
                "has_chat_template": self.has_chat_template,
                "profile": self.effective_profile,
                "orchestration": self.orchestration_capabilities(),
                "memory_estimate": self.memory_estimate.to_dict() if self.memory_estimate else None,
                "mtp_support": self.mtp_support,
                "speculation": self.effective_profile.get("speculation") or {"mode": "off"},
            }
        )
        return base


def _default_profile_for_model(meta: GGUFMetadata, size_bytes: int) -> tuple[str, str, str, dict[str, Any]]:
    """Map discovered GGUF metadata to curated or custom profile defaults."""
    arch = meta.architecture.lower()
    name_l = f"{meta.name} {meta.path.name} {meta.general_basename}".lower()
    size_l = meta.size_label.lower()
    gb = size_bytes / (1024**3)

    if arch == "gemma4" and ((meta.expert_count or 0) > 1 or "26b" in (name_l + size_l) or "a4b" in (name_l + size_l)):
        # Empirically verified on RX 6500M: -fa off + --cpu-moe + --no-repack + -ngl 99
        # runs coherently (~11.3 tok/s, ~7.2 GiB RSS, 0 swap); external expert scales preclude expert_source=read.
        return (
            "gemma4_26b_moe",
            meta.name or "Gemma 4 26B A4B",
            "Gemma 4 MoE reasoning & general assistant",
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.7,
                "top_p": 0.95,
                "top_k": 40,
                "min_p": 0.05,
                "repetition_penalty": 1.05,
                "threads": 6,
                "gpu_layers": 99,
                "split_mode": "none",
                "fit": "off",
                "no_repack": True,
                "load_mode": "mmap",
                "no_warmup": True,
                "cpu_moe": True,
                "batch_size": 256,
                "ubatch_size": 64,
                "kv_cache_type_k": "f16",
                "kv_cache_type_v": "f16",
                "flash_attention": "off",
                "reasoning": "auto",
                "native_tool_reliability": "medium",
                "fallback_tool_reliability": "high",
                "max_tool_schema_tokens": 1000,
                "preferred_verification": "hybrid_native",
                "max_tool_iterations": 4,
                "max_research_budget": 4,
                "reasoning_support": True,
            },
        )
    if arch == "gemma4" and ("e4b" in name_l or "7.5b" in size_l or gb < 7.0):
        lbl, purp = CURATED_LABELS["gemma4_e4b"]
        return (
            "gemma4_e4b",
            lbl,
            purp,
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.7,
                "top_p": 0.95,
                "top_k": 40,
                "min_p": 0.05,
                "repetition_penalty": 1.05,
                "threads": 6,
                "gpu_layers": 14,
                "batch_size": 512,
                "ubatch_size": 256,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "reasoning": "auto",
                "native_tool_reliability": "high",
                "fallback_tool_reliability": "medium",
                "max_tool_schema_tokens": 900,
                "preferred_verification": "hybrid_native",
                "max_tool_iterations": 4,
                "max_research_budget": 4,
                "reasoning_support": True,
            },
        )
    if ("qwen2.5" in name_l or "qwen-2.5" in name_l) and "coder" in name_l:
        lbl, purp = CURATED_LABELS["qwen25_coder_7b"]
        return (
            "qwen25_coder_7b",
            lbl,
            purp,
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.25,
                "top_p": 0.9,
                "top_k": 40,
                "min_p": 0.05,
                "repetition_penalty": 1.05,
                "threads": 6,
                "gpu_layers": 16,
                "batch_size": 512,
                "ubatch_size": 256,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "native_tool_reliability": "low",
                "fallback_tool_reliability": "medium",
                "max_tool_schema_tokens": 0,
                "preferred_verification": "sandbox_self_check",
                "max_tool_iterations": 4,
                "max_research_budget": 3,
                "reasoning_support": False,
            },
        )
    if arch == "llama" and ("3.1" in name_l and "8b" in (name_l + size_l)):
        lbl, purp = CURATED_LABELS["llama31_8b"]
        return (
            "llama31_8b",
            lbl,
            purp,
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.7,
                "top_p": 0.9,
                "top_k": 40,
                "min_p": 0.05,
                "repetition_penalty": 1.05,
                "threads": 6,
                "gpu_layers": 16,
                "batch_size": 512,
                "ubatch_size": 256,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "native_tool_reliability": "low",
                "fallback_tool_reliability": "medium",
                "max_tool_schema_tokens": 500,
                "preferred_verification": "deterministic_precall",
                "max_tool_iterations": 3,
                "max_research_budget": 2,
                "reasoning_support": False,
            },
        )
    if arch in ("qwen35moe", "qwen3moe") or ("35b" in (name_l + size_l) and "a3b" in (name_l + size_l)):
        lbl, purp = CURATED_LABELS["qwen36_35b_moe"]
        is_large_quant = gb >= 12.0
        prof: dict[str, Any] = {
            "context": 2048 if is_large_quant else 4096,
            "max_tokens": 1024 if is_large_quant else 2048,
            "temperature": 0.6,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "repetition_penalty": 1.02,
            "threads": 4,
            "gpu_layers": 99,
            "device": "auto",
            "split_mode": "none",
            "fit": "off",
            "no_repack": True,
            "load_mode": "mmap",
            "no_warmup": True,
            "parallel": 1,
            "cpu_moe": True,
            "moe_cache_mib": 512,
            "moe_cache_cpu_share": 0.95,
            "batch_size": 256,
            "ubatch_size": 64,
            "kv_cache_type_k": "f16" if is_large_quant else "q8_0",
            "kv_cache_type_v": "f16" if is_large_quant else "q8_0",
            "flash_attention": "on",
            "reasoning": "auto",
            "native_tool_reliability": "high",
            "fallback_tool_reliability": "high",
            "max_tool_schema_tokens": 1400,
            "preferred_verification": "hybrid_native",
            "max_tool_iterations": 6,
            "max_research_budget": 5,
            "reasoning_support": True,
        }
        if is_large_quant:
            prof.update(
                {
                    "expert_source": "read",
                    "expert_hybrid": True,
                    "expert_cache_mib": 1024,
                    "expert_workers": 4,
                    "expert_queue": 8,
                    "expert_inflight_mib": 64,
                    "expert_streaming": True,
                    "expert_direct": True,
                    "expert_cache_reuse": True,
                    "expert_cache_index": True,
                    "mmap_prefetch": False,
                    "rigel_memory_mode": "enforced",
                    "rigel_host_mib": 11264,
                    "rigel_vram_mib": 3584,
                }
            )
        return (
            "qwen36_35b_moe",
            lbl,
            purp,
            prof,
        )
    if arch in ("qwen35", "qwen3") and ("27b" in (name_l + size_l) or "qwen3.8" in name_l or "qwen38" in name_l):
        # Empirically verified on RX 6500M: --no-repack -ngl 14 avoids double-weight repack RAM spike (~7.5 GiB RSS, 0 swap).
        return (
            "qwen38_27b",
            meta.name or "Qwen 3.8 27B",
            "Dense deep reasoning & structured analysis",
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.6,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.05,
                "threads": 6,
                "gpu_layers": 14,
                "split_mode": "none",
                "fit": "off",
                "no_repack": True,
                "load_mode": "mmap",
                "no_warmup": True,
                "batch_size": 256,
                "ubatch_size": 64,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "reasoning": "auto",
                "native_tool_reliability": "high",
                "fallback_tool_reliability": "high",
                "max_tool_schema_tokens": 1200,
                "preferred_verification": "hybrid_native",
                "max_tool_iterations": 5,
                "max_research_budget": 4,
                "reasoning_support": True,
            },
        )
    if arch == "qwen35" and ("4b" in (name_l + size_l) or gb < 4.5):
        return (
            "qwen35_4b",
            meta.name or "Qwen3.5 4B",
            "Compact multimodal assistant & tool runner",
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.6,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.05,
                "threads": 6,
                "gpu_layers": 26,
                "split_mode": "none",
                "fit": "off",
                "no_repack": True,
                "load_mode": "mmap",
                "no_warmup": True,
                "batch_size": 512,
                "ubatch_size": 256,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "reasoning": "auto",
                "native_tool_reliability": "medium",
                "fallback_tool_reliability": "high",
                "max_tool_schema_tokens": 700,
                "preferred_verification": "hybrid_native",
                "max_tool_iterations": 4,
                "max_research_budget": 3,
                "reasoning_support": True,
            },
        )
    if arch == "qwen3" and "14b" in (name_l + size_l):
        lbl, purp = CURATED_LABELS["qwen3_14b"]
        return (
            "qwen3_14b",
            lbl,
            purp,
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.6,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.1,
                "threads": 8,
                "gpu_layers": 26 if gb < 4.5 else 14,
                "batch_size": 512,
                "ubatch_size": 256,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "reasoning": "auto",
                "native_tool_reliability": "low",
                "fallback_tool_reliability": "medium",
                "max_tool_schema_tokens": 0,
                "preferred_verification": "hybrid_native",
                "max_tool_iterations": 4,
                "max_research_budget": 3,
                "reasoning_support": True,
            },
        )
    if "vibethinker" in name_l or ("3b" in (name_l + size_l) and "snap" in name_l):
        lbl, purp = CURATED_LABELS["vibethinker_3b"]
        return (
            "vibethinker_3b",
            lbl,
            purp,
            {
                "context": 4096,
                "max_tokens": 2048,
                "temperature": 0.6,
                "top_p": 0.95,
                "top_k": 40,
                "min_p": 0.05,
                "repetition_penalty": 1.02,
                "threads": 6,
                "gpu_layers": 20,
                "batch_size": 512,
                "ubatch_size": 256,
                "kv_cache_type_k": "q8_0",
                "kv_cache_type_v": "q8_0",
                "flash_attention": "on",
                "native_tool_reliability": "low",
                "fallback_tool_reliability": "medium",
                "max_tool_schema_tokens": 0,
                "preferred_verification": "deterministic_precall",
                "max_tool_iterations": 2,
                "max_research_budget": 1,
                "reasoning_support": True,
            },
        )
    if arch == "llama" and ("1b" in (name_l + size_l) or "3.2" in name_l):
        lbl, purp = CURATED_LABELS["llama32_1b"]
        prof: dict[str, Any] = {
            "context": 4096,
            "max_tokens": 1024,
            "temperature": 0.2,
            "top_p": 0.9,
            "top_k": 40,
            "min_p": 0.05,
            "repetition_penalty": 1.1,
            "threads": 6,
            "gpu_layers": 99,
            "batch_size": 512,
            "ubatch_size": 256,
            "kv_cache_type_k": "q8_0",
            "kv_cache_type_v": "q8_0",
            "flash_attention": "on",
            "native_tool_reliability": "none",
            "fallback_tool_reliability": "low",
            "max_tool_schema_tokens": 0,
            "preferred_verification": "deterministic_precall",
            "max_tool_iterations": 1,
            "max_research_budget": 1,
            "reasoning_support": False,
        }
        # Only override template when GGUF embeds NO chat_template and uses base EOS (128001),
        # preventing llama-server's ChatML fallback from emitting unstopped <|im_end|> / <|im_start|> turns.
        if not meta.has_chat_template:
            prof["chat_template"] = _VICUNA_JINJA
            prof["stop_sequences"] = [
                "\nUSER:",
                "\nUser:",
                "\nASSISTANT:",
                "\nSYSTEM:",
                "\nHuman:",
                "<|end_of_text|>",
                "<|eot_id|>",
                "<|im_end|>",
                "<|im_start|>",
            ]
        return ("llama32_1b", lbl, purp, prof)

    if arch == "qwen3" and "4b" in (name_l + size_l):
        q3_4b_prof: dict[str, Any] = {
            "context": 4096,
            "max_tokens": 2048,
            "temperature": 0.6,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "repetition_penalty": 1.05,
            "threads": 6,
            "gpu_layers": 99,
            "split_mode": "none",
            "fit": "off",
            "no_repack": True,
            "load_mode": "mmap",
            "no_warmup": True,
            "batch_size": 512,
            "ubatch_size": 256,
            "kv_cache_type_k": "q8_0",
            "kv_cache_type_v": "q8_0",
            "flash_attention": "on",
            "reasoning": "auto",
            "native_tool_reliability": "none" if not meta.has_chat_template else "low",
            "fallback_tool_reliability": "medium",
            "max_tool_schema_tokens": 0 if not meta.has_chat_template else 400,
            "preferred_verification": "hybrid_native",
            "max_tool_iterations": 3,
            "max_research_budget": 2,
            "reasoning_support": True,
        }
        if not meta.has_chat_template:
            q3_4b_prof["chat_template"] = _CHATML_JINJA
            q3_4b_prof["stop_sequences"] = ["<|im_end|>", "<|endoftext|>"]
        return ("qwen3_4b", meta.name or "Qwen3 4B", "Fast compact reasoning", q3_4b_prof)

    est_layers = meta.block_count or 32
    safe_ngl = 99 if gb <= 2.4 else max(0, int(est_layers * min(1.0, 2.2 / max(gb, 0.5))))
    return (
        "custom",
        meta.name or meta.path.stem,
        f"Custom ({arch}{' ' + meta.size_label if meta.size_label else ''})",
        {
            "context": 4096,
            "max_tokens": 2048,
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 40,
            "min_p": 0.05,
            "repetition_penalty": 1.05,
            "threads": 6,
            "gpu_layers": safe_ngl,
            "split_mode": "none",
            "fit": "off",
            "no_repack": gb >= 4.0,
            "load_mode": "mmap",
            "cpu_moe": (meta.expert_count or 0) > 1 and gb > 3.5,
            "batch_size": 512,
            "ubatch_size": 256,
            "kv_cache_type_k": "q8_0",
            "kv_cache_type_v": "q8_0",
            "flash_attention": "on",
        },
    )


def _match_projector(meta: GGUFMetadata, projectors: list[GGUFMetadata]) -> GGUFMetadata | None:
    if not projectors:
        return None
    m_name = f"{meta.name} {meta.path.name}".lower()
    m_arch = meta.architecture.lower()
    best_score = 0
    best_proj: GGUFMetadata | None = None

    for proj in projectors:
        p_name = f"{proj.name} {proj.path.name} {proj.clip_projector_type}".lower()
        score = 0
        if proj.path.parent == meta.path.parent:
            score += 2
        if m_arch == "gemma4" and "gemma" in p_name:
            score += 5
            if "e4b" in m_name and "e4b" in p_name:
                score += 10
            elif "26b" in m_name and "e4b" in p_name:
                score -= 5
        elif m_arch in ("qwen35", "qwen35moe") and (
            "qwen3.5" in p_name or "qwen35" in p_name or "qwen3vl" in p_name
        ):
            score += 6
            m_scale = (meta.size_label or "").lower()
            if ("4b" in m_name or m_scale == "4b") and "4b" in p_name:
                score += 8
            elif "4b" in p_name and ("27b" in m_name or "35b" in m_name or m_scale in ("27b", "35b-a3b")):
                score -= 10
        elif m_arch in ("qwen2vl", "qwen3vl", "qwen3vlmoe") and m_arch[:5] in p_name:
            score += 6
        elif meta.name and meta.name.lower() in p_name:
            score += 6

        if score > best_score and score >= 8:
            best_score = score
            best_proj = proj
    return best_proj


class ModelCatalog:
    """Discovers GGUF files and maps the 7 curated consumer-facing model profiles."""

    def __init__(
        self,
        cfg: AppConfig,
        db_profiles: dict[str, dict[str, Any]] | None = None,
        capabilities: BackendCapabilities | None = None,
    ) -> None:
        self.cfg = cfg
        self.db_profiles = db_profiles or {}
        self.capabilities = capabilities
        self._entries: list[CatalogEntry] = []
        self._curated: list[CatalogEntry] = []
        self._projectors: list[GGUFMetadata] = []

    def resolved_capabilities(self) -> BackendCapabilities:
        if self.capabilities is not None:
            return self.capabilities
        from backend.inference.capabilities import probe_backend_capabilities

        bin_p = discover_server_binary(self.cfg.inference.binary_path, self.cfg.inference.source_dir)
        insp_p = (bin_p.parent / "rigel-inspect") if bin_p and not self.cfg.inference.inspect_binary_path else discover_inspect_binary(self.cfg.inference.inspect_binary_path, self.cfg.inference.source_dir)
        return probe_backend_capabilities(bin_p, insp_p)

    def scan(self, db_profiles: dict[str, dict[str, Any]] | None = None) -> list[CatalogEntry]:
        if db_profiles is not None:
            self.db_profiles = db_profiles
        caps = self.resolved_capabilities()

        seen_paths: set[Path] = set()
        raw_metas: list[GGUFMetadata] = []
        for raw_dir in self.cfg.models.directories:
            root = Path(os.path.expanduser(raw_dir))
            if not root.is_dir():
                continue
            for p in sorted(root.rglob("*.gguf")):
                if p.name.startswith("ggml-vocab-"):
                    continue
                rp = p.resolve()
                if rp in seen_paths:
                    continue
                seen_paths.add(rp)
                meta = inspect_gguf(rp)
                if meta.valid:
                    raw_metas.append(meta)

        projectors = [m for m in raw_metas if m.is_projector]
        models = [m for m in raw_metas if not m.is_projector]

        groups: dict[str, list[GGUFMetadata]] = {}
        standalone: list[GGUFMetadata] = []
        for m in models:
            sm = _SPLIT_RE.match(m.path.name)
            if sm:
                stem = str(m.path.parent / sm.group("stem"))
                groups.setdefault(stem, []).append(m)
            elif m.split_count > 1:
                stem = re.sub(r"-\d+-of-\d+$", "", str(m.path.with_suffix("")))
                groups.setdefault(stem, []).append(m)
            else:
                standalone.append(m)

        grouped_entries: list[tuple[GGUFMetadata, list[Path], int]] = []
        for m in standalone:
            grouped_entries.append((m, [m.path], m.path.stat().st_size))
        for _stem, shards in sorted(groups.items()):
            shards.sort(key=lambda x: (x.split_no, x.path.name))
            grouped_entries.append((shards[0], [s.path for s in shards], sum(s.path.stat().st_size for s in shards)))

        dup_counts: dict[str, int] = {}
        used_ids: set[str] = set()
        entries: list[CatalogEntry] = []
        for meta, split_paths, total_bytes in grouped_entries:
            prof_key, label, purpose, base_prof = _default_profile_for_model(meta, total_bytes)
            matched_proj = _match_projector(meta, projectors)

            rel_id = meta.path.name
            for raw_dir in self.cfg.models.directories:
                root = Path(os.path.expanduser(raw_dir)).resolve()
                try:
                    rel_id = str(meta.path.relative_to(root))
                    break
                except ValueError:
                    continue
            if rel_id in used_ids:
                parent_tag = meta.path.parent.name or "alt"
                cand_id = f"{parent_tag}/{rel_id}"
                idx = 2
                while cand_id in used_ids:
                    cand_id = f"{parent_tag}/{idx}-{rel_id}"
                    idx += 1
                rel_id = cand_id
            used_ids.add(rel_id)

            eff = dict(base_prof)
            for key_cand in (prof_key, rel_id, meta.path.name):
                toml_ov = self.cfg.models.profiles.get(key_cand)
                if isinstance(toml_ov, ModelProfileConfig):
                    eff.update(toml_ov.model_dump(exclude_none=True, exclude_unset=True))
                elif isinstance(toml_ov, dict):
                    eff.update({k: v for k, v in toml_ov.items() if v is not None})
            for key_cand in (rel_id, meta.path.name):
                db_ov = self.db_profiles.get(key_cand)
                if isinstance(db_ov, dict):
                    eff.update({k: v for k, v in db_ov.items() if v is not None})

            if eff.get("label"):
                label = str(eff["label"])
            if eff.get("purpose"):
                purpose = str(eff["purpose"])

            eff.setdefault("speculation", {"mode": "off"})

            proj_path: Path | None = matched_proj.path if matched_proj else None
            proj_name: str | None = matched_proj.path.name if matched_proj else None
            if "projector" in eff:
                if eff["projector"]:
                    cand_p = Path(os.path.expanduser(str(eff["projector"])))
                    if not cand_p.is_absolute():
                        cand_p = meta.path.parent / cand_p
                    if cand_p.is_file():
                        proj_path = cand_p.resolve()
                        proj_name = proj_path.name
                else:
                    proj_path = None
                    proj_name = None

            if not eff.get("device") or eff["device"] == "auto":
                eff["device"] = caps.discrete_vulkan_device or "auto"

            proj_bytes = proj_path.stat().st_size if proj_path and proj_path.is_file() else 0
            mem_est = estimate_memory(
                meta,
                total_bytes=total_bytes,
                projector_bytes=proj_bytes,
                context_size=int(eff.get("context") or self.cfg.inference.default_context),
                gpu_layers=int(
                    eff["gpu_layers"]
                    if eff.get("gpu_layers") is not None
                    else self.cfg.inference.default_gpu_layers
                ),
                kv_type_k=str(eff.get("kv_cache_type_k") or self.cfg.inference.default_cache_type_k),
                kv_type_v=str(eff.get("kv_cache_type_v") or self.cfg.inference.default_cache_type_v),
                cpu_moe=bool(eff.get("cpu_moe", False)),
                n_cpu_moe=eff.get("n_cpu_moe"),
                moe_cache_mib=eff.get("moe_cache_mib"),
                vram_budget_mib=float(self.cfg.inference.vram_budget_mib),
                ram_budget_mib=float(self.cfg.inference.ram_budget_mib),
                safety_margin_mib=float(self.cfg.inference.safety_margin_mib),
                expert_source=str(eff.get("expert_source") or "off"),
                expert_cache_mib=eff.get("expert_cache_mib"),
                expert_inflight_mib=int(eff.get("expert_inflight_mib") or 64),
                backend_supports_out_of_core=(caps.supports_out_of_core_moe if caps.binary_found else None),
                speculation=eff.get("speculation"),
                rigel_host_mib=eff.get("rigel_host_mib"),
                rigel_vram_mib=eff.get("rigel_vram_mib"),
                batch_size=int(eff.get("batch_size") or self.cfg.inference.default_batch_size),
                no_repack=bool(eff.get("no_repack")),
            )

            allow_over = bool(eff.get("allow_over_budget", False))
            available = True
            avail_note = mem_est.admission_reason if mem_est.admission_mode == "rigel_out_of_core" else ""
            healthy = True
            health_note = ""
            # Mark known empirically broken weight dump unhealthy unless overridden
            if (
                meta.path.name == "meta-llama-3.1-8b-instruct-abliterated.Q4_K_M.gguf"
                and total_bytes == 4920734784
            ):
                healthy = False
                health_note = (
                    "Verified unhealthy on pristine upstream & Vulkan CPU (-ngl 0): emits repeated 'G'/punctuation tokens despite valid headers; replace GGUF weights."
                )
                if not allow_over:
                    available = False
                    avail_note = health_note
            if not meta.architecture_supported:
                available = False
                avail_note = f"Unsupported architecture ({meta.architecture})"
            elif mem_est.fit_status == "exceeds_memory" and not allow_over:
                available = False
                avail_note = mem_est.admission_reason or (
                    "Requires smaller quantisation or validated Rigel out-of-core profile "
                    f"(estimated {round(mem_est.estimated_ram_mib / 1024, 1)} GB RAM)"
                )

            proj_meta = matched_proj
            if proj_path is not None and (proj_meta is None or proj_meta.path.resolve() != proj_path):
                proj_meta = inspect_gguf(proj_path)

            dup_sig = f"{meta.architecture}:{meta.size_label or meta.name}:{meta.quantization}".lower()
            dup_counts[dup_sig] = dup_counts.get(dup_sig, 0) + 1

            entries.append(
                CatalogEntry(
                    id=rel_id,
                    path=meta.path,
                    filename=meta.path.name,
                    identity_name=meta.name,
                    label=label,
                    purpose=purpose,
                    profile_key=prof_key,
                    architecture=meta.architecture,
                    architecture_supported=meta.architecture_supported,
                    quantization=meta.quantization,
                    size_label=meta.size_label,
                    total_bytes=total_bytes,
                    split_files=split_paths,
                    projector_path=proj_path,
                    projector_name=proj_name,
                    vision_supported=bool(proj_path is not None and (proj_meta is None or proj_meta.has_vision_encoder)),
                    audio_supported=bool(proj_path is not None and proj_meta and proj_meta.has_audio_encoder),
                    audio_projector_type=proj_meta.audio_projector_type if proj_meta else "",
                    duplicate_group=dup_sig,
                    is_curated=prof_key in CURATED_ORDER,
                    available=available,
                    availability_note=avail_note,
                    healthy=healthy,
                    health_note=health_note,
                    context_train=meta.context_length,
                    has_chat_template=meta.has_chat_template,
                    chat_template=meta.chat_template or str(eff.get("chat_template") or ""),
                    effective_profile=eff,
                    memory_estimate=mem_est,
                    mtp_support={
                        "nextn_predict_layers": meta.nextn_predict_layers,
                        "nextn_tensor_count": meta.nextn_tensor_count,
                        "nextn_routed_bytes": meta.nextn_routed_bytes,
                        "nextn_other_bytes": meta.nextn_other_bytes,
                        "inventory_complete": meta.nextn_inventory_complete,
                        "reference_candidate": bool(
                            meta.architecture == "qwen35moe" and meta.nextn_predict_layers == 1
                            and meta.nextn_inventory_complete and len(split_paths) == 1
                            and total_bytes == 22285080192 and meta.quantization == "Q4_K_M"
                            and meta.nextn_routed_bytes == 855638016 and meta.nextn_other_bytes == 42317824
                            and meta.embedding_length == 2048 and meta.expert_used_count == 8
                        ),
                        "runtime_compatibility": "unverified; reference checksum required at launch",
                    },
                )
            )

        for entry in entries:
            entry.is_duplicate = dup_counts.get(entry.duplicate_group, 0) > 1

        # Select exactly one primary entry per curated slot (preferring fitting & non-WhiteRabbit canonical names)
        curated_best: dict[str, CatalogEntry] = {}
        for slot_key, _, _ in CURATED_SLOTS:
            candidates = [e for e in entries if e.profile_key == slot_key]
            if not candidates:
                continue
            candidates.sort(
                key=lambda e: (
                    0 if e.available else 1,
                    0 if "whiterabbit" not in e.filename.lower() else 1,
                    0 if (e.profile_key != "qwen36_35b_moe" or "abliterated" not in e.filename.lower()) else 1,
                    e.total_bytes,
                )
            )
            winner = candidates[0]
            winner.curated_primary = True
            curated_best[slot_key] = winner

        # Eliminate duplicate UI/catalog labels across non-primary duplicate variants and custom names
        seen_labels: dict[str, int] = {}
        for e in sorted(entries, key=lambda x: (0 if x.curated_primary else 1, x.filename.lower())):
            if e.label in seen_labels:
                variant = "WhiteRabbitNeo" if "whiterabbit" in e.filename.lower() else (e.quantization or e.path.stem[:18])
                cand_lbl = f"{e.label} ({variant})"
                while cand_lbl in seen_labels:
                    seen_labels[e.label] += 1
                    cand_lbl = f"{e.label} ({variant} #{seen_labels[e.label]})"
                e.label = cand_lbl
                seen_labels[cand_lbl] = 1
            else:
                seen_labels[e.label] = 1

        self._projectors = projectors
        self._entries = entries
        self._curated = [curated_best[k] for k, _, _ in CURATED_SLOTS if k in curated_best]
        return entries

    @property
    def entries(self) -> list[CatalogEntry]:
        return self._entries

    @property
    def curated_entries(self) -> list[CatalogEntry]:
        return self._curated

    @property
    def projectors(self) -> list[GGUFMetadata]:
        return self._projectors

    def get(self, model_id: str) -> CatalogEntry | None:
        for e in self._entries:
            if e.id == model_id or e.filename == model_id:
                return e
        return None
