"""Process and inference performance metrics helpers."""

from __future__ import annotations

from pathlib import Path
from copy import deepcopy
import math
from typing import Any


def read_process_rss_mib(pid: int | None) -> float | None:
    """Read resident set size (VmRSS) in MiB for a running Linux process."""
    if not pid or pid <= 0:
        return None
    status = Path(f"/proc/{pid}/status")
    if not status.is_file():
        return None
    try:
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2:
                    return round(int(parts[1]) / 1024.0, 1)
    except Exception:
        return None
    return None


def summarize_timings(timings: dict[str, Any] | None, ttft_ms: float | None = None) -> dict[str, Any]:
    """Normalize llama-server timings JSON into UI metrics."""
    if not timings:
        return {"ttft_ms": ttft_ms}
    result = {
        "prompt_tokens": timings.get("prompt_n"),
        "completion_tokens": timings.get("predicted_n"),
        "cached_tokens": timings.get("cache_n"),
        "prompt_ms": timings.get("prompt_ms"),
        "predicted_ms": timings.get("predicted_ms"),
        "prompt_tps": round(float(timings["prompt_per_second"]), 2)
        if timings.get("prompt_per_second") is not None
        else None,
        "gen_tps": round(float(timings["predicted_per_second"]), 2)
        if timings.get("predicted_per_second") is not None
        else None,
        "ttft_ms": ttft_ms if ttft_ms is not None else timings.get("_ttft_ms"),
    }
    for key in ("draft_n", "draft_n_accepted", "draft_n_rejected", "draft_acceptance",
                "draft_verification_passes", "draft_emitted", "target_verification_ms", "draft_tokens_per_verification"):
        if key in timings:
            result[key] = timings[key]
    if isinstance(timings.get("rigel_mtp"), dict):
        result["rigel_mtp"] = deepcopy(timings["rigel_mtp"])
    return result


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


class TurnMetrics:
    """Keep individual inference scopes and sum only additive request counters."""

    def __init__(self):
        self.steps: list[dict[str, Any]] = []

    def add(self, timings, ttft_ms=None, *, label="generation", wall_ms=None, speculation=None):
        step = summarize_timings(timings, ttft_ms)
        step.update(step_index=len(self.steps) + 1, label=label, inference_wall_ms=wall_ms)
        if speculation and speculation.get("mode", "off") != "off":
            step["configured_speculation"] = deepcopy(speculation)
        self.steps.append(step)
        return self.summary()

    def summary(self):
        if not self.steps:
            return {}
        def total(key):
            values = [_number(s.get(key)) for s in self.steps]
            return sum(values) if all(v is not None for v in values) else None
        result = {key: total(key) for key in (
            "prompt_tokens", "completion_tokens", "cached_tokens", "prompt_ms", "predicted_ms",
            "draft_n", "draft_n_accepted", "draft_n_rejected", "draft_verification_passes",
            "draft_emitted", "target_verification_ms", "inference_wall_ms")}
        result.update(scope="whole_turn", inference_steps=deepcopy(self.steps), step_count=len(self.steps),
                      ttft_ms=self.steps[0].get("ttft_ms"))
        proposed, accepted = result["draft_n"], result["draft_n_accepted"]
        result["draft_acceptance"] = accepted / proposed if proposed and accepted is not None else None
        for rate, duration in (("gen_tps", "predicted_ms"), ("prompt_tps", "prompt_ms")):
            if len(self.steps) == 1:
                result[rate] = self.steps[0].get(rate)
            elif result[duration] and all(_number(s.get(rate)) is not None and _number(s.get(duration)) is not None for s in self.steps):
                result[rate] = round(sum(s[rate] * s[duration] for s in self.steps) / result[duration], 2)
            else:
                result[rate] = None
        adaptive = [s.get("rigel_mtp") for s in self.steps]
        if all(isinstance(m, dict) for m in adaptive):
            groups = {}
            for group in ("target", "mtp"):
                values = [_number((m.get("groups", {}).get(group) or {}).get("generation_read_bytes")) for m in adaptive]
                groups[group] = sum(values) if all(v is not None for v in values) else None
            counts = [_number(s.get("completion_tokens")) for s in self.steps]
            denominator = sum(max(0, n - 1) for n in counts) if all(n is not None for n in counts) else None
            result["mtp_turn_totals"] = {
                "generation_logical_read_bytes": groups,
                "post_prefill_emissions": denominator,
                "generation_logical_read_bytes_per_emitted": sum(groups.values()) / denominator
                    if denominator and all(v is not None for v in groups.values()) else None,
                "scope": "Generation only; first target token excluded per inference step. Physical SSD reads unknown.",
            }
        return result
