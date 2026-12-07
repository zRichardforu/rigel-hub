"""Runtime discovery of Rigel.cpp / llama-server backend capabilities and devices."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


_RIGEL_ENV_MARKERS = (
    b"GGML_RIGEL_EXPERT_SOURCE",
    b"GGML_RIGEL_MEMORY_MODE",
    b"GGML_RIGEL_EXPERT_STREAMING",
    b"GGML_RIGEL_EXPERT_DIRECT",
    b"GGML_RIGEL_EXPERT_HYBRID",
    b"GGML_RIGEL_EXPERT_CACHE_MIB",
    b"GGML_RIGEL_HOST_MIB",
    b"GGML_RIGEL_VULKAN1_MIB",
    b"GGML_VK_RIGEL_SCALED_MATMUL",
    b"GGML_RIGEL_EXPERT_MTP_CACHE_MIB",
    b"GGML_RIGEL_ADAPTIVE_MTP",
    b"rigel_mtp",
    b"draft_n_accepted",
    b"target_verification_ms",
)

_CLI_FLAG_RE = re.compile(r"(?:^|[\s,])(--[a-z0-9][a-z0-9-]*|-lm|-sm|-fit|-cmoe|-ncmoe|-dev)\b", re.IGNORECASE)


@dataclass
class BackendCapabilities:
    """Discovered inference backend flags, out-of-core MoE support, and compute devices."""

    binary_path: str = ""
    inspect_path: str = ""
    binary_found: bool = False
    is_rigel_backend: bool = False
    supports_out_of_core_moe: bool = False
    supports_expert_source_read: bool = False
    supports_expert_streaming: bool = False
    supports_memory_ledger: bool = False
    supports_moe_cache: bool = False
    supports_no_repack: bool = False
    supports_device_select: bool = False
    supports_fit_flag: bool = False
    cli_flags: set[str] = field(default_factory=set)
    env_features: set[str] = field(default_factory=set)
    devices: list[dict[str, Any]] = field(default_factory=list)
    discrete_vulkan_device: str | None = None
    supports_draft_mtp: bool = False
    draft_sampling_modes: set[str] = field(default_factory=set)
    mtp_telemetry_markers: set[str] = field(default_factory=set)
    supports_mtp_cache_partition: bool = False
    supports_adaptive_mtp: bool = False
    version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "binary_path": self.binary_path,
            "inspect_path": self.inspect_path,
            "binary_found": self.binary_found,
            "version": self.version,
            "capability_evidence": "CLI advertisement and runtime markers; model-specific functionality requires live verification",
            "supports_streaming": "--host" in self.cli_flags,
            "supports_reasoning_budget": "--reasoning-budget" in self.cli_flags,
            "supports_chat_templates": "--chat-template" in self.cli_flags,
            "supports_multimodal_projector": "--mmproj" in self.cli_flags,
            "native_video_verified": False,
            "is_rigel_backend": self.is_rigel_backend,
            "supports_out_of_core_moe": self.supports_out_of_core_moe,
            "supports_expert_source_read": self.supports_expert_source_read,
            "supports_expert_streaming": self.supports_expert_streaming,
            "supports_memory_ledger": self.supports_memory_ledger,
            "supports_moe_cache": self.supports_moe_cache,
            "supports_no_repack": self.supports_no_repack,
            "supports_device_select": self.supports_device_select,
            "supports_fit_flag": self.supports_fit_flag,
            "discrete_vulkan_device": self.discrete_vulkan_device,
            "env_features": sorted(self.env_features),
            "devices": self.devices,
            "cli_flags": sorted(self.cli_flags),
            "supports_draft_mtp": self.supports_draft_mtp,
            "speculative_cli_flags": sorted(f for f in self.cli_flags if f.startswith("--spec-")),
            "draft_sampling_modes": sorted(self.draft_sampling_modes),
            "supports_mtp_cache_partition": self.supports_mtp_cache_partition,
            "supports_adaptive_mtp": self.supports_adaptive_mtp,
            "mtp_telemetry_markers": sorted(self.mtp_telemetry_markers),
            "mtp_evidence": "CLI advertisement and binary markers; functional runtime compatibility unverified",
        }


_CAPS_CACHE: dict[tuple[str, str], BackendCapabilities] = {}


def clear_capabilities_cache() -> None:
    _CAPS_CACHE.clear()


def _scan_elf_features(binary_path: Path) -> set[str]:
    """Scan binary and sibling shared libraries for Rigel runtime feature markers."""
    found: set[str] = set()
    candidates: list[Path] = [binary_path]
    parent = binary_path.parent
    if parent.is_dir():
        for name_glob in ("libllama*.so*", "libggml*.so*"):
            for lib in sorted(parent.glob(name_glob)):
                if lib.is_file() and not lib.is_symlink():
                    candidates.append(lib)
    # Deduplicate resolved paths
    seen: set[Path] = set()
    for path in candidates:
        try:
            rp = path.resolve()
        except OSError:
            continue
        if rp in seen or not rp.is_file():
            continue
        seen.add(rp)
        try:
            # Read ELF contents in bounded chunks with small overlap to catch boundary strings
            with open(rp, "rb") as fh:
                prev_tail = b""
                while True:
                    chunk = fh.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    window = prev_tail + chunk
                    for marker in _RIGEL_ENV_MARKERS:
                        if marker in window:
                            found.add(marker.decode("ascii"))
                    prev_tail = chunk[-64:]
                    if len(found) == len(_RIGEL_ENV_MARKERS):
                        return found
        except OSError:
            continue
    return found


def _probe_help_text(binary_path: Path) -> str:
    try:
        proc = subprocess.run(
            [str(binary_path), "--help"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception:
        pass
    return ""


def _probe_cli_help(binary_path: Path) -> set[str]:
    return {m.group(1).lower() for m in _CLI_FLAG_RE.finditer(_probe_help_text(binary_path))}


def _probe_devices(binary_path: Path, inspect_path: Path | None) -> list[dict[str, Any]]:
    if inspect_path and inspect_path.is_file() and os.access(inspect_path, os.X_OK):
        try:
            proc = subprocess.run(
                [str(inspect_path)],
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                devs = data.get("devices")
                if isinstance(devs, list) and devs:
                    return [
                        {
                            "name": str(d.get("name") or ""),
                            "backend": str(d.get("backend") or ""),
                            "description": str(d.get("description") or ""),
                            "topology": str(d.get("topology") or ""),
                            "total_bytes": int(d.get("total_bytes") or 0),
                            "available_bytes": int(d.get("available_bytes") or 0),
                        }
                        for d in devs
                        if isinstance(d, dict)
                    ]
        except Exception:
            pass

    # Fallback: parse `llama-server --list-devices`
    devices: list[dict[str, Any]] = []
    try:
        proc = subprocess.run(
            [str(binary_path), "--list-devices"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        for line in out.splitlines():
            m = re.match(
                r"^\s*(Vulkan\d+|CUDA\d+|ROCm\d+|CPU)\s*:\s*(.+?)\s*\((\d+)\s*MiB,\s*(\d+)\s*MiB\s+free\)",
                line,
                re.IGNORECASE,
            )
            if m:
                name, desc, tot_mib, free_mib = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
                # The list-devices format contains no memory topology evidence.
                topo = "unknown" if name.lower().startswith("vulkan") else "host_only"
                devices.append(
                    {
                        "name": name,
                        "backend": "Vulkan" if name.lower().startswith("vulkan") else name,
                        "description": desc,
                        "topology": topo,
                        "total_bytes": tot_mib * 1024 * 1024,
                        "available_bytes": free_mib * 1024 * 1024,
                    }
                )
    except Exception:
        pass
    return devices


def probe_backend_capabilities(
    binary_path: Path | None,
    inspect_path: Path | None = None,
    *,
    force_refresh: bool = False,
) -> BackendCapabilities:
    """Discover real capabilities of the configured inference server and inspect tool."""
    if not binary_path or not binary_path.is_file() or not os.access(binary_path, os.X_OK):
        return BackendCapabilities(
            binary_path=str(binary_path or ""),
            inspect_path=str(inspect_path or ""),
            binary_found=False,
        )

    b_key = str(binary_path.resolve())
    i_key = str(inspect_path.resolve()) if inspect_path and inspect_path.is_file() else ""
    # Replacing a build at the same path must invalidate discovery, including shared libraries.
    fingerprints = tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns)
                         for p in [binary_path, *sorted(binary_path.parent.glob("lib*.so*"))] if p.is_file())
    cache_key = (b_key, str((i_key, fingerprints)))
    if not force_refresh and cache_key in _CAPS_CACHE:
        return _CAPS_CACHE[cache_key]

    help_text = _probe_help_text(binary_path)
    cli_flags = {m.group(1).lower() for m in _CLI_FLAG_RE.finditer(help_text)}
    env_features = _scan_elf_features(binary_path)
    devices = _probe_devices(binary_path, inspect_path)

    vulkan_devs = [d for d in devices if str(d.get("backend", "")).lower() == "vulkan"]
    discrete_dev: str | None = None
    for d in vulkan_devs:
        if str(d.get("topology", "")).lower() == "discrete":
            discrete_dev = str(d.get("name"))
            break

    runtime_caps = None
    if "--rigel-capabilities" in cli_flags:
        try:
            probe = subprocess.run([str(binary_path), "--rigel-capabilities"],
                                   capture_output=True, text=True, timeout=5, check=True)
            runtime_caps = json.loads(probe.stdout)
            if not isinstance(runtime_caps, dict) or runtime_caps.get("schema_version") != 1:
                runtime_caps = {}
        except (OSError, subprocess.SubprocessError, ValueError):
            runtime_caps = {}
    supports_expert_read = (runtime_caps.get("expert_source") is True if runtime_caps is not None
                            else "GGML_RIGEL_EXPERT_SOURCE" in env_features)
    supports_streaming = (runtime_caps.get("expert_streaming") is True if runtime_caps is not None
                          else "GGML_RIGEL_EXPERT_STREAMING" in env_features)
    supports_ledger = (runtime_caps.get("memory_ledger") is True if runtime_caps is not None
                       else "GGML_RIGEL_MEMORY_MODE" in env_features)
    supports_moe_cache = "--moe-cache-mib" in cli_flags and "--cpu-moe" in cli_flags
    supports_no_repack = "--no-repack" in cli_flags
    supports_device_select = "--device" in cli_flags
    supports_fit_flag = "--fit" in cli_flags
    is_rigel = bool(supports_expert_read or supports_ledger)
    supports_out_of_core = bool(supports_expert_read and supports_moe_cache)
    spec_flags = {"--spec-type", "--spec-draft-n-max", "--spec-draft-n-min", "--spec-draft-p-min", "--spec-draft-sampling"}
    type_line = re.search(r"--spec-type[^\n]*", help_text)
    supports_mtp = bool(spec_flags <= cli_flags and type_line and re.search(r"\bdraft-mtp\b", type_line[0]))
    sampling_line = re.search(r"--spec-draft-sampling[^\n]*", help_text)
    sampling_modes = set(re.findall(r"\b(greedy|probabilistic)\b", sampling_line[0])) if sampling_line else set()

    caps = BackendCapabilities(
        binary_path=b_key,
        inspect_path=i_key,
        binary_found=True,
        is_rigel_backend=is_rigel,
        supports_out_of_core_moe=supports_out_of_core,
        supports_expert_source_read=supports_expert_read,
        supports_expert_streaming=supports_streaming,
        supports_memory_ledger=supports_ledger,
        supports_moe_cache=supports_moe_cache,
        supports_no_repack=supports_no_repack,
        supports_device_select=supports_device_select,
        supports_fit_flag=supports_fit_flag,
        cli_flags=cli_flags,
        env_features=env_features,
        devices=devices,
        discrete_vulkan_device=discrete_dev,
        supports_draft_mtp=supports_mtp,
        draft_sampling_modes=sampling_modes,
        supports_mtp_cache_partition=supports_mtp and "GGML_RIGEL_EXPERT_MTP_CACHE_MIB" in env_features,
        supports_adaptive_mtp=supports_mtp and supports_out_of_core and "GGML_RIGEL_ADAPTIVE_MTP" in env_features,
        mtp_telemetry_markers=env_features & {"rigel_mtp", "draft_n_accepted", "target_verification_ms"},
    )
    try:
        version = subprocess.run([str(binary_path), "--version"], capture_output=True, text=True, timeout=5, check=False)
        if version.returncode == 0:
            caps.version = ((version.stdout or "") + (version.stderr or "")).strip()[:2000]
    except (OSError, subprocess.SubprocessError):
        pass
    _CAPS_CACHE[cache_key] = caps
    return caps
