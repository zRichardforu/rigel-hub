"""Admission for the measured P5 Qwen same-model MTP integration."""

from __future__ import annotations

import re
from typing import Any

from backend.config.schema import SpeculationConfig

REFERENCE_SHA256 = "b46fedd33e0bfb0cae308aa3c158d0a4b2c4a1d2185a1ed6f093cdaf39064772"


def speculation_settings(profile: dict[str, Any]) -> SpeculationConfig:
    return SpeculationConfig.model_validate(profile.get("speculation") or {})


def validate_speculation_profile(entry, caps) -> None:
    s = speculation_settings(entry.effective_profile)
    if s.mode == "off":
        return
    if not caps or not caps.supports_draft_mtp:
        raise ValueError("Backend does not advertise the required native draft-mtp CLI; select speculation off")
    if s.draft_sampling not in caps.draft_sampling_modes:
        raise ValueError(f"Backend does not advertise draft sampling mode {s.draft_sampling}")
    if not entry.mtp_support.get("reference_candidate"):
        raise ValueError("MTP admission requires the P5 Qwen GGUF NextN tensor inventory; filename/architecture alone are insufficient")
    p = entry.effective_profile
    # These are the measured P5 launch settings. Expanding them needs a new memory/runtime validation.
    required = {
        "context": 2048, "batch_size": 256, "ubatch_size": 64, "threads": 4,
        "gpu_layers": 99, "split_mode": "none", "fit": "off",
        "kv_cache_type_k": "f16", "kv_cache_type_v": "f16", "flash_attention": "on",
        "parallel": 1, "cpu_moe": True, "moe_cache_mib": 512, "moe_cache_cpu_share": 0.95,
        "expert_source": "read", "expert_streaming": True, "expert_direct": True,
        "expert_hybrid": True, "expert_cache_mib": 1024, "expert_workers": 4,
        "expert_queue": 8, "expert_inflight_mib": 64, "expert_cache_index": True,
        "expert_cache_reuse": True, "rigel_memory_mode": "enforced",
        "rigel_host_mib": 11264, "rigel_vram_mib": 3584,
        "no_repack": True, "load_mode": "mmap", "no_warmup": True, "mmap_prefetch": False,
    }
    mismatches = [f"{key}={value}" for key, value in required.items() if p.get(key) != value]
    device = str(p.get("device") or "")
    if not re.fullmatch(r"Vulkan(?:[0-9]|1[0-5])", device):
        mismatches.append("device must be an explicitly resolved Vulkan device")
    if caps.discrete_vulkan_device and device != caps.discrete_vulkan_device:
        mismatches.append("device must be the discovered discrete Vulkan device")
    if mismatches:
        raise ValueError("MTP requires the validated P5 launch profile: " + ", ".join(mismatches))
    required_flags = {"--parallel", "--cpu-moe", "--moe-cache-mib", "--moe-cache-cpu-share",
                      "--device", "--split-mode", "--fit", "--no-repack", "--no-warmup"}
    if not required_flags <= caps.cli_flags or not ({"-lm", "--load-mode"} & caps.cli_flags):
        raise ValueError("Backend lacks required P5 placement/cache launch flags")
    if not (caps.supports_out_of_core_moe and caps.supports_memory_ledger and caps.supports_expert_streaming):
        raise ValueError("MTP requires Rigel source-backed execution and enforced managed memory support")
    if s.mtp_cache_mib >= int(p["expert_cache_mib"]):
        raise ValueError("MTP partition must be inside, and smaller than, the total host expert-cache cap")
    if s.mtp_cache_mib and not caps.supports_mtp_cache_partition:
        raise ValueError("Backend does not advertise the optional MTP host-cache partition")
    if s.mode == "adaptive":
        if not caps.supports_adaptive_mtp:
            raise ValueError("Backend does not advertise experimental adaptive MTP")
        if p.get("temperature") != 0:
            raise ValueError("Adaptive MTP requires temperature exactly 0; Advanced defaults to 0.6. Change it explicitly or select fixed/off")
    if p.get("extra_args") or entry.projector_path:
        raise ValueError("MTP with extra CLI arguments or a multimodal projector is unverified and unsupported")
    if entry.memory_estimate and entry.memory_estimate.fit_status == "exceeds_memory":
        raise ValueError(entry.memory_estimate.admission_reason)


def validate_speculation_request(profile, payload, *, tools_enabled=False, has_media=False):
    s = speculation_settings(profile)
    if s.mode == "off":
        return
    if tools_enabled or payload.get("tools") or payload.get("tool_choice") not in (None, "none"):
        raise ValueError("MTP with tool orchestration is unverified. Select speculation off or explicitly disable tools for this turn")
    if has_media or any(isinstance(m.get("content"), list) and any(
        part.get("type") != "text" for part in m["content"] if isinstance(part, dict)
    ) for m in payload.get("messages", [])):
        raise ValueError("MTP multimodal requests are unsupported")
    if payload.get("grammar") or payload.get("json_schema") or payload.get("response_format") not in (None, {"type": "text"}):
        raise ValueError("MTP constrained generation is unverified; use speculation off")
    if any(m.get("role") == "tool" or m.get("tool_calls") for m in payload.get("messages", [])):
        raise ValueError("MTP tool-result histories are unverified; use speculation off")
    if payload.get("n", 1) != 1:
        raise ValueError("Hub MTP supports one completion only")
    if s.mode == "adaptive" and payload.get("temperature") != 0:
        raise ValueError("Experimental adaptive MTP requires temperature exactly 0; sampling parameters were not changed")
