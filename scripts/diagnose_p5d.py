#!/usr/bin/env python3
"""Read saved P5b/P5c artifacts; never load a model or write into the engine tree."""

import argparse
import importlib.util
import json
import math
from pathlib import Path
import re


def diagnose(engine: Path):
    root = engine / "build-rigel-results"
    reports = {k: json.loads((root / p / "report.json").read_text()) for k, p in (
        ("fixed", "p5b/rigel-mtp"), ("adaptive", "p5c/adaptive"))}
    a, b = [reports[k]["response"] for k in ("fixed", "adaptive")]
    first_token = next(i for i, (x, y) in enumerate(zip(a["tokens"], b["tokens"])) if x != y)
    rows = []
    for i, (x, y) in enumerate(zip(a["completion_probabilities"], b["completion_probabilities"])):
        if i > first_token:
            break
        if x != y:
            p, q = [{t["id"]: math.exp(t["logprob"]) for t in v["top_logprobs"]} for v in (x, y)]
            rows.append({"position": i, "same_history": a["tokens"][:i] == b["tokens"][:i],
                         "fixed_token": x["id"], "adaptive_token": y["id"],
                         "max_common_top5_probability_difference": max(abs(p[k] - q[k]) for k in p.keys() & q.keys()),
                         "fixed_top5": p, "adaptive_top5": q})
    spec = importlib.util.spec_from_file_location("cache_reader", engine / "scripts/moe-cache-tune.py")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    traces, headers, rounds = {}, {}, {}
    for name, path in (("fixed", "p5b/rigel-mtp"), ("adaptive", "p5c/adaptive")):
        nl, nu, groups, records = reader.read_trace(root / path / "cache.mct")
        headers[name] = {"layers": nl, "experts_used": nu, "groups": [vars(g) for g in groups]}
        batches, batch = [], {}
        for layer, used, ids in records:
            if layer in batch:
                batches.append(batch)
                batch = {}
            batch[layer] = tuple(tuple(ids[i:i + used]) for i in range(0, len(ids), used))
        if batch:
            batches.append(batch)
        traces[name] = batches
        log = (root / path / "server.log").read_text()
        rounds[name] = [tuple(map(int, x)) for x in re.findall(r"accepted\s+(\d+)/\s*(\d+) draft tokens", log)]
    first_batch = next(i for i, (x, y) in enumerate(zip(traces["fixed"], traces["adaptive"])) if x != y)
    left, right = traces["fixed"][first_batch], traces["adaptive"][first_batch]
    layers_different = [k for k in left.keys() & right.keys() if left[k][0] != right[k][0]]
    result = {
        "scope": "Saved same-history top-five rows and native router cache-plan traces; no model run",
        "prompt_ids_equal": reports["fixed"]["input_tokens"] == reports["adaptive"]["input_tokens"],
        "first_token_mismatch": first_token, "first_probability_difference": rows[0],
        "divergent_same_history_rows": rows,
        "cache_geometry_equal": headers["fixed"] == headers["adaptive"],
        "identical_cache_plan_batches_before_change": first_batch,
        "changed_batch_widths": {k: {str(layer): len(v) for layer, v in traces[k][first_batch].items()} for k in traces},
        "changed_batch_same_first_input_router_differences": layers_different,
        "acceptance_rounds": rounds,
        "unobserved": ["full-vocabulary trajectory logits", "per-expert CPU/GPU residency and assignments",
                       "recurrent/attention intermediate tensors", "full-model pending hidden rows"],
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = diagnose(args.engine)
    args.out.write_text(json.dumps(data, indent=2) + "\n")
    print(json.dumps({k: v for k, v in data.items() if k not in ("changed_batch_widths", "divergent_same_history_rows", "acceptance_rounds")}, indent=2))
