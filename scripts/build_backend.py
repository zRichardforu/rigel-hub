#!/usr/bin/env python3
"""Build original Rigel.cpp into Hub-owned storage and record content provenance."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config.loader import authoritative_source
from backend.inference.provenance import source_identity, runtime_identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="")
    parser.add_argument("--build-dir", type=Path, default=ROOT / "data/backends/rigel-vulkan")
    parser.add_argument("--jobs", type=int, default=2, choices=range(1, 13))
    args = parser.parse_args()
    source = authoritative_source(args.source)
    dest = args.build_dir.resolve()
    if source == dest or source in dest.parents:
        parser.error("Use a separate build directory; the original repository is preserved")
    before = source_identity(source)
    dest.mkdir(parents=True, exist_ok=True)
    receipt = dest / "rigel-build.json"
    receipt.unlink(missing_ok=True)
    commands = [
        ["cmake", "-S", str(source), "-B", str(dest), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
         "-DGGML_VULKAN=ON", "-DLLAMA_BUILD_RIGEL=ON", "-DLLAMA_BUILD_TESTS=ON",
         "-DGGML_CCACHE=OFF",
         "-DLLAMA_BUILD_UI=OFF", "-DLLAMA_USE_PREBUILT_UI=OFF", "-DLLAMA_BUILD_EXAMPLES=OFF"],
        ["cmake", "--build", str(dest), "--parallel", str(args.jobs), "--target", "llama-server", "llama-cli", "llama-bench", "llama-completion", "rigel-inspect",
         "test-rigel-memory", "test-rigel-budget", "test-rigel-storage", "test-rigel-mtp-controller", "test-arg-parser"],
    ]
    for command in commands:
        subprocess.run(command, check=True)
    after = source_identity(source)
    if before["source_sha256"] != after["source_sha256"]:
        raise RuntimeError("Sources changed during build; rerun before using this build")
    version = subprocess.run([str(dest / "bin/llama-server"), "--version"], capture_output=True, text=True, check=True)
    saved = {**after, **runtime_identity(dest / "bin/llama-server"), "built_at": datetime.now(timezone.utc).isoformat(),
             "version": (version.stdout + version.stderr).strip(), "commands": commands}
    temp = receipt.with_suffix(".tmp")
    temp.write_text(json.dumps(saved, indent=2) + "\n")
    os.chmod(temp, 0o600)
    temp.replace(receipt)
    print(f"Verified build receipt: {receipt}")


if __name__ == "__main__":
    main()
