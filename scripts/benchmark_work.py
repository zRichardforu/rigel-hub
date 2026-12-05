#!/usr/bin/env python3
"""Measure real rootless Work container overhead without loading an inference model."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config.schema import AppConfig
from backend.database.db import Database
from backend.work.container import PodmanWorkRuntime
from backend.work.store import WorkStore


async def main():
    with tempfile.TemporaryDirectory(prefix="rigel-work-benchmark-") as temp:
        root = Path(temp)
        store = WorkStore(Database(root / "hub.db"), root)
        runtime = PodmanWorkRuntime(AppConfig(), store)
        project = store.create_project("Container overhead measurement")
        rows = []
        try:
            for index in range(4):
                start = time.monotonic()
                result = await runtime.run_command(project, "printf RIGEL_WORK_BENCHMARK", actor="user")
                wall_ms = round((time.monotonic() - start) * 1000, 2)
                if not result["ok"] or result["stdout"] != "RIGEL_WORK_BENCHMARK":
                    raise RuntimeError(f"Benchmark command failed: {result}")
                rows.append({"cold": index == 0, "wall_ms": wall_ms, "exec_ms": result["duration_ms"]})
            stats = await asyncio.create_subprocess_exec(
                "podman", "stats", "--no-stream", "--format", "json", runtime._container_name(project["id"]),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            output, error = await stats.communicate()
            report = {
                "kind": "real_rootless_container_only_no_inference",
                "network": runtime.resolve_network_args()[1],
                "samples": rows,
                "cold_command_wall_ms": rows[0]["wall_ms"],
                "warm_command_wall_median_ms": statistics.median(row["wall_ms"] for row in rows[1:]),
                "warm_exec_median_ms": statistics.median(row["exec_ms"] for row in rows[1:]),
                "container_stats": json.loads(output) if stats.returncode == 0 else None,
                "container_stats_error": error.decode() if stats.returncode else None,
                "notes": "Wall times include rootless/image readiness probes. Execution duration excludes container setup. No model, VRAM, checkpoint snapshot or interruption measurement.",
            }
            print(json.dumps(report, indent=2))
        finally:
            await runtime.stop_all_containers()


if __name__ == "__main__":
    asyncio.run(main())
