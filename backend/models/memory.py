"""Hardware memory probing and conservative memory fit estimation."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .gguf_meta import GGUFMetadata


def _read_int_file(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def probe_system_memory(inspect_binary: Path | None = None) -> dict[str, Any]:
    """Read live Linux RAM and AMD DRM VRAM usage without guessing."""
    ram_total_mib = 0.0
    ram_available_mib = 0.0
    swap_total_mib = 0.0
    swap_free_mib = 0.0

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^(\w+):\s+(\d+)\s+kB", line)
            if not m:
                continue
            key, val_kb = m.group(1), int(m.group(2))
            if key == "MemTotal":
                ram_total_mib = val_kb / 1024.0
            elif key == "MemAvailable":
                ram_available_mib = val_kb / 1024.0
            elif key == "SwapTotal":
                swap_total_mib = val_kb / 1024.0
            elif key == "SwapFree":
                swap_free_mib = val_kb / 1024.0

    # Pick discrete GPU DRM node with largest dedicated VRAM
    vram_total_mib: float | None = None
    vram_used_mib: float | None = None
    vram_device: str | None = None
    drm_root = Path("/sys/class/drm")
    if drm_root.is_dir():
        best_total = 0
        for card in sorted(drm_root.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev_dir = card / "device"
            tot = _read_int_file(dev_dir / "mem_info_vram_total")
            used = _read_int_file(dev_dir / "mem_info_vram_used")
            if tot and tot > best_total:
                best_total = tot
                vram_total_mib = round(tot / (1024.0 * 1024.0), 1)
                vram_used_mib = round((used or 0) / (1024.0 * 1024.0), 1)
                vram_device = card.name

    rigel_inspect_info: dict[str, Any] | None = None
    if inspect_binary and inspect_binary.is_file() and os.access(inspect_binary, os.X_OK):
        try:
            proc = subprocess.run(
                [str(inspect_binary)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    parsed = json.loads(proc.stdout)
                    if isinstance(parsed, dict):
                        rigel_inspect_info = {"devices": parsed.get("devices") or []}
                except Exception:
                    rigel_inspect_info = {"stdout": proc.stdout.strip()[:2000]}
        except Exception:
            pass

    return {
        "ram_total_mib": round(ram_total_mib, 1),
        "ram_available_mib": round(ram_available_mib, 1),
        "ram_used_mib": round(max(0.0, ram_total_mib - ram_available_mib), 1),
        "swap_total_mib": round(swap_total_mib, 1),
        "swap_free_mib": round(swap_free_mib, 1),
        "swap_used_mib": round(max(0.0, swap_total_mib - swap_free_mib), 1),
        "vram_total_mib": vram_total_mib,
        "vram_used_mib": vram_used_mib,
        "vram_free_mib": (
            round(max(0.0, vram_total_mib - (vram_used_mib or 0.0)), 1)
            if vram_total_mib is not None
            else None
        ),
        "vram_device": vram_device,
        "rigel_inspect": rigel_inspect_info,
    }


_KV_BYTES_PER_ELEM = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 1.0625,
    "q4_0": 0.5625,
    "q4_1": 0.625,
    "q5_0": 0.6875,
    "q5_1": 0.75,
}


@dataclass
class MemoryEstimate:
    """Backend-aware memory placement estimate for a model + profile."""

    total_weights_mib: float
    projector_mib: float
    kv_cache_mib: float
    compute_overhead_mib: float
    estimated_vram_mib: float
    estimated_ram_mib: float
    vram_budget_mib: float
    ram_budget_mib: float
    fit_status: str  # "fits_vram" | "fits_hybrid" | "tight_ram" | "exceeds_memory"
    warnings: list[str]
    admission_mode: str = "in_memory"  # "in_memory" | "rigel_out_of_core" | "exceeds_memory"
    admission_reason: str = ""
    mapped_file_mib: float = 0.0
    resident_ram_mib: float = 0.0
    host_cache_mib: float = 0.0
    gpu_cache_mib: float = 0.0
    os_reserve_mib: float = 512.0
    mtp_components_mib: dict[str, float] = field(default_factory=dict)
    mtp_partition_mib: int = 0
    managed_host_limit_mib: float | None = None
    managed_device_limit_mib: float | None = None
    cpu_repack_allowance_mib: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_weights_mib": round(self.total_weights_mib, 1),
            "projector_mib": round(self.projector_mib, 1),
            "kv_cache_mib": round(self.kv_cache_mib, 1),
            "compute_overhead_mib": round(self.compute_overhead_mib, 1),
            "estimated_vram_mib": round(self.estimated_vram_mib, 1),
            "estimated_ram_mib": round(self.estimated_ram_mib, 1),
            "vram_budget_mib": round(self.vram_budget_mib, 1),
            "ram_budget_mib": round(self.ram_budget_mib, 1),
            "fit_status": self.fit_status,
            "warnings": self.warnings,
            "admission_mode": self.admission_mode,
            "admission_reason": self.admission_reason,
            "mapped_file_mib": round(self.mapped_file_mib or self.total_weights_mib, 1),
            "resident_ram_mib": round(self.resident_ram_mib or self.estimated_ram_mib, 1),
            "host_cache_mib": round(self.host_cache_mib, 1),
            "gpu_cache_mib": round(self.gpu_cache_mib, 1),
            "os_reserve_mib": round(self.os_reserve_mib, 1),
            "mtp_components_mib": self.mtp_components_mib,
            "mtp_partition_mib": self.mtp_partition_mib,
            "managed_host_limit_mib": self.managed_host_limit_mib,
            "managed_device_limit_mib": self.managed_device_limit_mib,
            "cpu_repack_allowance_mib": round(self.cpu_repack_allowance_mib, 1),
            "estimate_scope": "Planning estimates, not measured RSS or a complete managed allocation ledger",
        }


def _normalize_layer_metric(val: Any, n_layers: int, default: float) -> float:
    if isinstance(val, list):
        nums = [float(x) for x in val if isinstance(x, (int, float))]
        if nums:
            return sum(nums) / len(nums)
        return default
    if isinstance(val, (int, float)):
        return float(val)
    return default


def estimate_memory(
    meta: GGUFMetadata,
    *,
    total_bytes: int,
    projector_bytes: int = 0,
    context_size: int = 4096,
    gpu_layers: int = 99,
    kv_type_k: str = "q8_0",
    kv_type_v: str = "q8_0",
    cpu_moe: bool = False,
    n_cpu_moe: int | None = None,
    moe_cache_mib: int | None = None,
    vram_budget_mib: float = 3840.0,
    ram_budget_mib: float = 12288.0,
    safety_margin_mib: float = 512.0,
    expert_source: str = "off",
    expert_cache_mib: int | None = None,
    expert_inflight_mib: int = 64,
    backend_supports_out_of_core: bool | None = None,
    speculation: dict[str, Any] | None = None,
    rigel_host_mib: int | None = None,
    rigel_vram_mib: int | None = None,
    batch_size: int = 256,
    no_repack: bool = False,
) -> MemoryEstimate:
    """Backend-aware estimate of VRAM, resident host RAM, and virtual mapped footprint."""
    raw_file_mib = total_bytes / (1024.0 * 1024.0)
    weights_mib = raw_file_mib * 1.05
    proj_mib = (projector_bytes / (1024.0 * 1024.0)) * 1.05 if projector_bytes else 0.0

    n_layers = int(meta.block_count or 32)
    n_kv_heads = _normalize_layer_metric(meta.head_count_kv, n_layers, 8.0)
    embd = int(meta.embedding_length or 4096)
    default_hd = max(64.0, embd / max(1.0, n_kv_heads * 2.0))
    head_dim = _normalize_layer_metric(meta.key_length, n_layers, default_hd)
    v_dim = _normalize_layer_metric(meta.value_length, n_layers, head_dim)

    b_k = _KV_BYTES_PER_ELEM.get(kv_type_k.lower(), 2.0)
    b_v = _KV_BYTES_PER_ELEM.get(kv_type_v.lower(), 2.0)
    kv_bytes = n_layers * context_size * n_kv_heads * (head_dim * b_k + v_dim * b_v)
    kv_mib = kv_bytes / (1024.0 * 1024.0)

    compute_mib = 320.0 if gpu_layers > 0 else 192.0
    offload_ratio = min(1.0, max(0.0, gpu_layers / max(1, n_layers)))

    expert_count = int(meta.expert_count or 0)
    is_moe = expert_count > 1
    out_of_core_requested = is_moe and str(expert_source or "off").lower() in {"read", "pread"}
    out_of_core_active = bool(
        out_of_core_requested and cpu_moe and (backend_supports_out_of_core is not False)
    )

    host_cache = 0.0
    gpu_cache = float(moe_cache_mib or 0) if (is_moe and (cpu_moe or n_cpu_moe is not None)) else 0.0
    vram_kv_mib = kv_mib * offload_ratio
    warnings: list[str] = []

    if out_of_core_requested and backend_supports_out_of_core is False:
        warnings.append(
            "Out-of-core MoE profile requested, but active inference backend lacks Rigel expert_source support."
        )

    if out_of_core_active:
        # Routed experts remain streamed on demand from SSD via positioned reads into bounded host/GPU caches.
        non_routed_frac = 0.08 if expert_count >= 128 else 0.16
        non_routed_mib = raw_file_mib * non_routed_frac * 1.05
        vram_weights_mib = non_routed_mib * offload_ratio + gpu_cache
        host_cache = float(expert_cache_mib if expert_cache_mib is not None else 1024)
        inflight_buf = min(256.0, float(max(64, expert_inflight_mib) * 2))
        est_vram = vram_weights_mib + vram_kv_mib + (compute_mib if gpu_layers > 0 else 0.0) + proj_mib
        est_ram = (non_routed_mib * (1.0 - offload_ratio)) + host_cache + inflight_buf + (kv_mib - vram_kv_mib) + 384.0
    elif is_moe and cpu_moe:
        non_routed_frac = 0.10 if expert_count >= 128 else 0.15
        vram_weights_mib = weights_mib * non_routed_frac * offload_ratio + gpu_cache
        est_vram = vram_weights_mib + vram_kv_mib + (compute_mib if gpu_layers > 0 else 0.0) + proj_mib
        est_ram = (weights_mib - (weights_mib * non_routed_frac * offload_ratio)) + (kv_mib - vram_kv_mib) + (
            compute_mib if gpu_layers == 0 else 256.0
        )
    elif is_moe and n_cpu_moe is not None and n_layers > 0:
        cpu_frac = min(1.0, max(0.0, n_cpu_moe / n_layers))
        vram_weights_mib = weights_mib * offload_ratio * (1.0 - 0.85 * cpu_frac) + gpu_cache
        est_vram = vram_weights_mib + vram_kv_mib + (compute_mib if gpu_layers > 0 else 0.0) + proj_mib
        est_ram = (weights_mib - vram_weights_mib + gpu_cache) + (kv_mib - vram_kv_mib) + (
            compute_mib if gpu_layers == 0 else 256.0
        )
    else:
        vram_weights_mib = weights_mib * offload_ratio
        est_vram = vram_weights_mib + vram_kv_mib + (compute_mib if gpu_layers > 0 else 0.0) + proj_mib
        est_ram = (weights_mib - vram_weights_mib) + (kv_mib - vram_kv_mib) + (
            compute_mib if gpu_layers == 0 else 256.0
        )

    # CPU repacking can retain mapped source weights alongside a transformed copy.
    # Its exact kernel coverage varies; reserve a conservative duplicate of host weights.
    repack_allowance = 0.0
    if not no_repack and not out_of_core_active:
        repack_allowance = max(0.0, weights_mib - vram_weights_mib + gpu_cache)
        est_ram += repack_allowance
        if repack_allowance:
            warnings.append(f"Includes {repack_allowance:.0f} MiB conservative CPU repacking allowance; explicit no_repack disables this copy allowance.")

    mtp_components: dict[str, float] = {}
    mtp_error = ""
    partition = 0
    if speculation and speculation.get("mode", "off") != "off":
        partition = int(speculation.get("mtp_cache_mib") or 0)
        if not meta.nextn_inventory_complete or meta.architecture != "qwen35moe" or meta.nextn_predict_layers != 1:
            mtp_error = "MTP memory admission requires a complete supported NextN tensor inventory"
        elif not out_of_core_active:
            mtp_error = "MTP memory admission requires supported source-backed execution"
        elif partition >= host_cache:
            mtp_error = "MTP partition must be smaller than the total host expert cache, not an additional allocation"
        # Conservative P5 reference allowances. The routed tensors stay inside existing demand caches.
        mtp_components = {
            "nextn_virtual_routed": meta.nextn_routed_bytes / 1024**2,
            "nextn_other": meta.nextn_other_bytes / 1024**2,
            "draft_kv": 4.0 * context_size / 2048,
            "target_recurrent_and_rollback": 67.76,
            "draft_recurrent": 0.0,
            "draft_compute": 278.19,
            "verification_workspace": 64.0 * batch_size / 256,
            "device_hidden_handoff": 2.0 * (batch_size + 1) * embd * 4 / 1024**2,
            "host_hidden_fallback": (batch_size + 3) * embd * 4 / 1024**2,
        }
        est_vram += sum(v for k, v in mtp_components.items() if k not in {"nextn_virtual_routed", "host_hidden_fallback"})
        est_ram += mtp_components["host_hidden_fallback"]
        warnings.append("MTP allowances use the P5 Qwen context/batch geometry; native managed admission remains authoritative. NextN routed bytes are virtual and use the existing host/GPU caches.")

    eff_vram_limit = max(0.0, vram_budget_mib - safety_margin_mib)
    eff_ram_limit = max(512.0, ram_budget_mib - safety_margin_mib)

    if gpu_layers > 0 and est_vram > eff_vram_limit:
        warnings.append(
            f"Estimated VRAM ({est_vram:.0f} MiB) exceeds safe budget ({eff_vram_limit:.0f} MiB); "
            "reduce gpu_layers, moe_cache_mib, or context."
        )

    total_combined = est_vram + est_ram
    if est_ram > eff_ram_limit:
        warnings.append(
            f"Estimated resident host RAM ({est_ram:.0f} MiB) exceeds RAM budget ({eff_ram_limit:.0f} MiB); "
            "heavy swapping or OOM likely."
        )
        fit_status = "exceeds_memory"
    elif gpu_layers > 0 and est_vram > vram_budget_mib + 128.0:
        warnings.append(
            f"Estimated VRAM ({est_vram:.0f} MiB) exceeds VRAM ceiling ({vram_budget_mib:.0f} MiB)."
        )
        fit_status = "tight_ram"
    elif est_vram <= eff_vram_limit and offload_ratio >= 0.99 and not (is_moe and (cpu_moe or out_of_core_active)):
        fit_status = "fits_vram"
    elif est_ram <= eff_ram_limit * 0.85 and (gpu_layers == 0 or est_vram <= vram_budget_mib):
        fit_status = "fits_hybrid"
    elif total_combined <= (vram_budget_mib + ram_budget_mib):
        fit_status = "tight_ram"
        warnings.append("Tight memory margin; avoid running heavy background tasks concurrently.")
    else:
        fit_status = "exceeds_memory"

    model_kind = f"MoE ({expert_count} experts)" if is_moe else "dense"
    repack_note = (
        f"repack allowance {repack_allowance / 1024.0:.1f} GiB"
        if repack_allowance > 0
        else "no-repack"
    )
    if fit_status == "exceeds_memory":
        admission_mode = "exceeds_memory"
        admission_reason = (
            f"Estimated resident RAM ({est_ram / 1024.0:.1f} GiB) for {model_kind} "
            f"(GGUF {raw_file_mib / 1024.0:.1f} GiB, {repack_note}, KV {kv_mib:.0f} MiB, "
            f"compute {compute_mib:.0f} MiB, OS reserve {safety_margin_mib:.0f} MiB) "
            f"exceeds safe budget ({eff_ram_limit / 1024.0:.1f} GiB)."
        )
    elif out_of_core_active:
        admission_mode = "rigel_out_of_core"
        admission_reason = (
            f"Rigel out-of-core {model_kind} (expert_source={expert_source}, host cache {host_cache:.0f} MiB, "
            f"GPU cache {gpu_cache:.0f} MiB, no-repack; GGUF {raw_file_mib / 1024.0:.1f} GiB -> "
            f"~{est_vram / 1024.0:.1f} GiB VRAM + ~{est_ram / 1024.0:.1f} GiB RAM)."
        )
    else:
        admission_mode = "in_memory"
        admission_reason = (
            f"Standard in-memory {model_kind} ({repack_note}, KV {kv_mib:.0f} MiB; "
            f"GGUF {raw_file_mib / 1024.0:.1f} GiB -> ~{est_vram / 1024.0:.1f} GiB VRAM + "
            f"~{est_ram / 1024.0:.1f} GiB RAM; reserve {safety_margin_mib:.0f} MiB)."
        )

    if speculation and speculation.get("mode", "off") != "off":
        if rigel_host_mib is None or rigel_vram_mib is None:
            mtp_error = mtp_error or "MTP requires explicit managed host and device limits"
        elif est_ram > rigel_host_mib or est_vram > rigel_vram_mib:
            mtp_error = (f"MTP estimate {est_ram:.1f} MiB host / {est_vram:.1f} MiB device exceeds "
                         f"managed limits {rigel_host_mib}/{rigel_vram_mib} MiB")
        if mtp_error:
            fit_status = admission_mode = "exceeds_memory"
            admission_reason = mtp_error
            warnings.append(mtp_error)

    return MemoryEstimate(
        total_weights_mib=weights_mib,
        projector_mib=proj_mib,
        kv_cache_mib=kv_mib,
        compute_overhead_mib=compute_mib,
        estimated_vram_mib=est_vram,
        estimated_ram_mib=est_ram,
        vram_budget_mib=vram_budget_mib,
        ram_budget_mib=ram_budget_mib,
        fit_status=fit_status,
        warnings=warnings,
        admission_mode=admission_mode,
        admission_reason=admission_reason,
        mapped_file_mib=raw_file_mib,
        resident_ram_mib=est_ram,
        host_cache_mib=host_cache,
        gpu_cache_mib=gpu_cache,
        os_reserve_mib=float(safety_margin_mib),
        mtp_components_mib=mtp_components,
        mtp_partition_mib=partition,
        managed_host_limit_mib=rigel_host_mib,
        managed_device_limit_mib=rigel_vram_mib,
        cpu_repack_allowance_mib=repack_allowance,
    )
