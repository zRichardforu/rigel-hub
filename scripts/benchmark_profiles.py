"""Measure real load time, TTFT, and token throughput via Rigel.cpp llama-server."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.loader import load_config, resolve_storage_paths
from backend.inference.lifecycle import InferenceManager
from backend.inference.metrics import summarize_timings
from backend.models.catalog import ModelCatalog


async def run_benchmark(model_id: str, prompt: str, max_tokens: int) -> dict:
    cfg, _ = load_config(base_dir=HUB_ROOT)
    paths = resolve_storage_paths(cfg, base_dir=HUB_ROOT)
    catalog = ModelCatalog(cfg)
    catalog.scan()

    entry = catalog.get(model_id)
    if not entry:
        raise SystemExit(f"Model not found: {model_id}")

    mgr = InferenceManager(cfg, data_dir=paths["data_dir"], logs_dir=paths["logs_dir"])
    try:
        t0 = time.monotonic()
        await mgr.ensure_loaded(entry)
        load_s = round(time.monotonic() - t0, 2)

        timings = None
        ttft_ms = None
        chars = 0
        reasoning_chars = 0
        async for chunk in mgr.client.stream_chat(
            {
                "model": entry.id,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "temperature": 0.2,
            }
        ):
            if chunk.timings and ttft_ms is None and "_ttft_ms" in chunk.timings:
                ttft_ms = chunk.timings["_ttft_ms"]
            if chunk.timings and "predicted_per_second" in chunk.timings:
                timings = chunk.timings
            chars += len(chunk.content)
            reasoning_chars += len(chunk.reasoning)

        return {
            "model_id": entry.id,
            "label": entry.label,
            "quantization": entry.quantization,
            "load_seconds": load_s,
            "output_chars": chars,
            "reasoning_chars": reasoning_chars,
            "metrics": summarize_timings(timings, ttft_ms),
        }
    finally:
        await mgr.unload()


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark a real GGUF model via llama-server.")
    parser.add_argument("model_id", help="Model ID or filename from catalog")
    parser.add_argument("--prompt", default="Explain binary search in 4 concise sentences.")
    parser.add_argument("--max-tokens", type=int, default=128)
    args = parser.parse_args()

    res = asyncio.run(run_benchmark(args.model_id, args.prompt, args.max_tokens))
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
