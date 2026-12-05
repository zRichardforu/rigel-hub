"""Rigel.cpp adapter: discovery, provenance, capabilities and live admission policy."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from backend.config.loader import authoritative_source, discover_server_binary, discover_inspect_binary
from backend.config.schema import AppConfig
from backend.models.catalog import CatalogEntry
from backend.models.memory import probe_system_memory
from .capabilities import BackendCapabilities, probe_backend_capabilities
from .provenance import inspect_provenance


class RigelCppBackend:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg

    @property
    def source(self) -> Path:
        return authoritative_source(self.cfg.inference.source_dir)

    @property
    def binary(self) -> Path | None:
        return discover_server_binary(self.cfg.inference.binary_path, self.cfg.inference.source_dir)

    @property
    def inspect_binary(self) -> Path | None:
        if self.cfg.inference.inspect_binary_path:
            return discover_inspect_binary(self.cfg.inference.inspect_binary_path, self.cfg.inference.source_dir)
        binary = self.binary
        candidate = binary.parent / "rigel-inspect" if binary else None
        return candidate if candidate and candidate.is_file() else None

    def capabilities(self, *, refresh: bool = False) -> BackendCapabilities:
        return probe_backend_capabilities(self.binary, self.inspect_binary, force_refresh=refresh)

    def provenance(self) -> dict[str, Any]:
        return inspect_provenance(self.binary, self.source)

    def validate_launch(self, entry: CatalogEntry) -> BackendCapabilities:
        provenance = self.provenance()
        if provenance["status"] != "verified":
            raise RuntimeError(f"Rigel.cpp build {provenance['status']}: {provenance['reason']}. Run scripts/build_backend.py and select its binary.")
        caps = self.capabilities(refresh=True)
        if not caps.is_rigel_backend:
            raise RuntimeError("Selected build lacks custom Rigel.cpp functionality")
        prof = entry.effective_profile
        if int(prof.get("gpu_layers", self.cfg.inference.default_gpu_layers)) > 0:
            device = str(prof.get("device") or "auto")
            if device == "auto":
                device = caps.discrete_vulkan_device or ""
                if not device:
                    raise RuntimeError("No verified discrete Vulkan device. Select a discovered device explicitly or a CPU profile with gpu_layers=0; no silent CPU fallback.")
                prof["device"] = device
            if device not in {d["name"] for d in caps.devices if d["backend"] != "CPU"}:
                raise RuntimeError(f"Configured GPU {device!r} is unavailable; rescan devices and select explicitly")
        if prof.get("expert_source") == "read":
            if not (caps.supports_out_of_core_moe and caps.supports_memory_ledger and caps.supports_expert_streaming):
                raise RuntimeError("Build lacks required source-backed MoE, streaming or managed memory controls")
            if prof.get("rigel_memory_mode") != "enforced":
                raise RuntimeError("Out-of-core execution requires enforced managed memory protection")
            if not prof.get("rigel_host_mib") or (int(prof.get("gpu_layers", 0)) > 0 and not prof.get("rigel_vram_mib")):
                raise RuntimeError("Out-of-core execution requires explicit host/device budgets")
        options = {"device": "--device", "split_mode": "--split-mode", "fit": "--fit", "no_repack": "--no-repack",
                   "no_warmup": "--no-warmup", "parallel": "--parallel", "cpu_moe": "--cpu-moe",
                   "moe_cache_mib": "--moe-cache-mib", "reasoning": "--reasoning", "reasoning_format": "--reasoning-format",
                   "reasoning_budget": "--reasoning-budget", "chat_template": "--chat-template"}
        for key, flag in options.items():
            if prof.get(key) is not None and prof.get(key) is not False and flag not in caps.cli_flags:
                raise RuntimeError(f"Build does not advertise requested option {flag}")
        memory = probe_system_memory()
        estimate = entry.memory_estimate
        if estimate:
            required = estimate.estimated_ram_mib + self.cfg.inference.safety_margin_mib
            if required > memory["ram_available_mib"]:
                raise RuntimeError(f"Insufficient currently available RAM: need {required:.0f} MiB including reserve, available {memory['ram_available_mib']:.0f} MiB")
            if int(prof.get("gpu_layers", self.cfg.inference.default_gpu_layers)) > 0:
                selected = next(d for d in caps.devices if d["name"] == prof["device"])
                free = selected.get("available_bytes", 0) / 1024**2
                if not free or estimate.estimated_vram_mib + self.cfg.inference.safety_margin_mib > free:
                    raise RuntimeError(f"Insufficient verified free VRAM on {selected['name']}: {free:.0f} MiB")
        return caps


def vulkan_budget_key(device: str) -> str:
    if not re.fullmatch(r"Vulkan(?:[0-9]|1[0-5])", device, re.IGNORECASE):
        raise ValueError(f"A discovered Vulkan device is required for a Vulkan budget: {device!r}")
    return f"GGML_RIGEL_{device.upper()}_MIB"
