#!/usr/bin/env python3
"""Clean an inference orphan using the same verified identity policy as Hub startup."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config.loader import load_config, resolve_storage_paths
from backend.inference.lifecycle import InferenceManager

if __name__ == "__main__":
    cfg, _ = load_config(base_dir=ROOT)
    paths = resolve_storage_paths(cfg, ROOT)
    InferenceManager(cfg, data_dir=paths["data_dir"], logs_dir=paths["logs_dir"])
