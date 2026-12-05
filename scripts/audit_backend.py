#!/usr/bin/env python3
"""Record real local engine evidence; CPU smoke runs are explicit and never GPU benchmarks."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config.loader import load_config
from backend.inference.rigel import RigelCppBackend
from backend.models.gguf_meta import inspect_gguf
from backend.models.memory import probe_system_memory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "data/validation/phase7")
    parser.add_argument("--hash-model", type=Path)
    parser.add_argument("--cpu-smoke", type=Path, action="append", default=[])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cfg, _ = load_config(base_dir=ROOT)
    adapter = RigelCppBackend(cfg)
    binary = adapter.binary
    if not binary:
        raise SystemExit("No authoritative binary")
    report = {"provenance": adapter.provenance(), "capabilities": adapter.capabilities(refresh=True).to_dict(),
              "memory_before": probe_system_memory(), "gpu_nodes_available": Path("/dev/dri").is_dir()}
    for tool in ("llama-server", "llama-cli", "llama-bench", "rigel-inspect"):
        command = [str(binary.parent / tool), "--help"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        (args.output / f"{tool}-help.txt").write_text(result.stdout + result.stderr)
    result = subprocess.run([str(binary.parent / "rigel-inspect")], capture_output=True, text=True, timeout=15)
    (args.output / "devices.json").write_text(result.stdout)
    inventory = []
    for directory in cfg.models.directories:
        root = Path(directory).expanduser()
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.gguf")):
            meta = asdict(inspect_gguf(path))
            template = meta.pop("chat_template", "")
            meta["chat_template_chars"] = len(template)
            meta["chat_template_sha256"] = hashlib.sha256(template.encode()).hexdigest()
            meta["total_bytes"] = path.stat().st_size
            inventory.append(meta)
    report["models"] = inventory
    if args.hash_model:
        path = args.hash_model.expanduser().resolve()
        h = hashlib.sha256()
        before = path.stat()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
                h.update(block)
        if (before.st_size, before.st_mtime_ns) != (path.stat().st_size, path.stat().st_mtime_ns):
            raise RuntimeError("Model changed during hashing")
        sys.path.insert(0, str(adapter.source / "gguf-py"))
        # Ubuntu provides PyYAML for its own Python; reuse it when the venv lacks it.
        import importlib.util
        if importlib.util.find_spec("yaml") is None and Path("/usr/lib/python3/dist-packages/yaml").is_dir():
            sys.path.append("/usr/lib/python3/dist-packages")
        import gguf
        reader = gguf.GGUFReader(str(path), mode="r")
        bad = [tensor.name for tensor in reader.tensors if tensor.data_offset + tensor.n_bytes > before.st_size]
        if bad:
            raise RuntimeError(f"Tensor data outside GGUF: {bad}")
        report["model_integrity"] = {"path": str(path), "bytes": before.st_size, "sha256": h.hexdigest(),
                                      "tensor_count": len(reader.tensors), "tensor_ranges_within_file": True,
                                      "scope": "Full content checksum and structural ranges; numerical correctness requires inference"}
        del reader
    report["cpu_smoke"] = []
    for idx, path in enumerate(args.cpu_smoke):
        meta = inspect_gguf(path.expanduser())
        question = "Reply with the result of 2 + 2 and a short explanation."
        if meta.architecture != "llama":
            raise ValueError("CPU smoke currently supports inspected Llama templates only")
        prompt = ("<|start_header_id|>user<|end_header_id|>\n\n" + question + "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n"
                  if meta.has_chat_template else "A chat between a curious user and an artificial intelligence assistant.\nUSER: " + question + "\nASSISTANT:")
        # Current llama-cli launches an embedded HTTP server. Completion permits a socket-free CPU gate.
        command = [str(binary.parent / "llama-completion"), "-m", str(path.expanduser()), "-ngl", "0", "-c", "1024",
                   "-b", "64", "-ub", "64", "-t", "4", "-n", "32", "--temp", "0", "--seed", "42",
                   "--no-display-prompt", "--no-warmup", "--no-repack", "--no-conversation", "--simple-io", "-p", prompt]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GGML_RIGEL_", "GGML_VK_RIGEL_", "LLAMA_ARG_", "LLAMA_RIGEL_"))}
        env["GGML_RIGEL_MEMORY_MODE"] = "enforced"
        env["GGML_RIGEL_HOST_MIB"] = "6144"
        memory_before = probe_system_memory()
        started = time.monotonic()
        peak_rss = 0
        timed_out = False
        with (args.output / f"cpu-{idx}.stdout").open("w") as out, (args.output / f"cpu-{idx}.stderr").open("w") as err:
            proc = subprocess.Popen(command, stdout=out, stderr=err, stdin=subprocess.DEVNULL, env=env)
            while proc.poll() is None:
                try:
                    status = Path(f"/proc/{proc.pid}/status").read_text()
                    match = re.search(r"^VmHWM:\s+(\d+)", status, re.M)
                    if match:
                        peak_rss = max(peak_rss, int(match[1]))
                except OSError:
                    pass
                if time.monotonic() - started > 60:
                    timed_out = True
                    proc.kill()
                    proc.wait()
                    break
                time.sleep(0.05)
        memory_after = probe_system_memory()
        report["cpu_smoke"].append({"command": command, "returncode": proc.returncode, "timed_out": timed_out,
                                    "wall_seconds": time.monotonic() - started, "sampled_peak_rss_mib": peak_rss / 1024,
                                    "swap_delta_mib": memory_after["swap_used_mib"] - memory_before["swap_used_mib"],
                                    "measurement_scope": "CPU-only completion, explicit inspected Llama/Vicuna prompt, 1024 context, 32 output cap; not server template or Hub/Vulkan validation"})
        report["cpu_smoke"][-1]["managed_environment"] = {"GGML_RIGEL_MEMORY_MODE": "enforced", "GGML_RIGEL_HOST_MIB": "6144"}
    report["memory_after"] = probe_system_memory()
    (args.output / "backend-audit.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(json.dumps({"provenance": report["provenance"]["status"], "models": len(inventory), "cpu_runs": len(report["cpu_smoke"]),
                      "gpu_nodes_available": report["gpu_nodes_available"]}))


if __name__ == "__main__":
    main()
