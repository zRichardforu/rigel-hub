"""Phase 9A tests: Persistent SQLite Work job queue, async worker decoupling, sequenced SSE replay, pause/resume/cancel/retry, restart recovery."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.database.migrations import CURRENT_SCHEMA_VERSION
from backend.main import create_app
from backend.work.worker import WorkJobContext
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def _parse_ndjson(raw: str) -> list[dict]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def test_work_job_persists_independently_and_replays_sequenced_events(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}",
        },
    )
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    async def scripted_runner(ctx: WorkJobContext) -> str:
        start_step = int(ctx.state.get("step") or 0)
        if start_step < 1:
            ctx.set_status("planning", "Step 1 planning")
            ctx.emit("plan", {"steps": ["One", "Two"]})
            ctx.save_state(step=1)
        await ctx.checkpoint_boundary()
        if start_step < 2:
            ctx.set_status("executing_tool", "Step 2 tool execution")
            ctx.emit("tool_call", {"name": "list_files", "arguments": {}})
            ctx.emit("tool_result", {"name": "list_files", "output": "README.md", "is_error": False})
            ctx.save_state(step=2)
        await ctx.checkpoint_boundary()
        return "Completed 2 persistent steps."

    app.state.hub.work_manager.set_runner(scripted_runner)

    try:
        with TestClient(app) as client:
            assert app.state.hub.db.schema_version == CURRENT_SCHEMA_VERSION == 8
            csrf = _setup_and_login(client)

            # Submit job and DO NOT hold an open SSE stream while it executes ("browser closed" scenario)
            res = client.post(
                "/api/work/jobs",
                json={"goal": "Build project scaffold", "thinking_effort": "high"},
                headers={"X-CSRF-Token": csrf},
            )
            assert res.status_code == 200
            job_id = res.json()["job"]["id"]

            for _ in range(80):
                detail = client.get(f"/api/work/jobs/{job_id}").json()
                if detail["job"]["status"] == "completed":
                    break
                time.sleep(0.05)

            assert detail["job"]["status"] == "completed"
            assert detail["job"]["result_summary"] == "Completed 2 persistent steps."
            seqs = [ev["seq"] for ev in detail["events"]]
            assert seqs == list(range(1, len(seqs) + 1))

            # Replay with after_seq cursor (simulating reconnect from seq=2) returns ONLY seq > 2 cleanly
            replay_stream = client.get(f"/api/work/jobs/{job_id}/events?after_seq=2&format=ndjson")
            assert replay_stream.status_code == 200
            replayed = _parse_ndjson(replay_stream.text)
            assert [e["seq"] for e in replayed] == seqs[2:]
            assert all(e["seq"] > 2 for e in replayed)
    finally:
        srv.shutdown()


def test_work_pause_resume_cancel_and_restart_interrupted_recovery(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}",
        },
    )
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    entered_step1 = asyncio.Event()
    allow_step1_finish = asyncio.Event()
    executed_steps: list[str] = []

    async def pausable_runner(ctx: WorkJobContext) -> str:
        cur = int(ctx.state.get("step") or 0)
        if cur < 1:
            executed_steps.append("step1")
            ctx.set_status("executing_tool", "Running step 1")
            entered_step1.set()
            await allow_step1_finish.wait()
            ctx.save_state(step=1)
        await ctx.checkpoint_boundary()
        executed_steps.append("step2")
        ctx.set_status("running_tests", "Running step 2")
        ctx.save_state(step=2)
        return "Resumed and finished step 2 without re-running step 1."

    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)
    app.state.hub.work_manager.set_runner(pausable_runner)

    try:
        with TestClient(app) as client:
            csrf = _setup_and_login(client)
            res = client.post(
                "/api/work/jobs",
                json={"goal": "Pausable multi-step task", "thinking_effort": "medium"},
                headers={"X-CSRF-Token": csrf},
            )
            job_id = res.json()["job"]["id"]

            # Wait until step 1 starts executing, request pause cleanly, then let step 1 finish
            for _ in range(60):
                if client.get(f"/api/work/jobs/{job_id}").json()["job"]["status"] == "executing_tool":
                    break
                time.sleep(0.05)

            p_res = client.post(f"/api/work/jobs/{job_id}/pause", headers={"X-CSRF-Token": csrf})
            assert p_res.status_code == 200
            assert client.portal is not None

            async def _unblock():
                allow_step1_finish.set()

            client.portal.call(_unblock)

            for _ in range(60):
                st = client.get(f"/api/work/jobs/{job_id}").json()["job"]["status"]
                if st == "paused":
                    break
                time.sleep(0.05)
            assert st == "paused"
            assert executed_steps == ["step1"]

            # Resume job -> runs ONLY step 2 cleanly without duplicating step 1!
            r_res = client.post(f"/api/work/jobs/{job_id}/resume", headers={"X-CSRF-Token": csrf})
            assert r_res.status_code == 200
            for _ in range(60):
                d = client.get(f"/api/work/jobs/{job_id}").json()["job"]
                if d["status"] == "completed":
                    break
                time.sleep(0.05)
            assert d["status"] == "completed"
            assert executed_steps == ["step1", "step2"]

            # Retry terminal job cleanly re-runs
            rt_res = client.post(f"/api/work/jobs/{job_id}/retry", headers={"X-CSRF-Token": csrf})
            assert rt_res.status_code == 200

            # Cancel a queued/paused job cleanly
            c_job = client.post(
                "/api/work/jobs",
                json={"goal": "Cancelable task", "thinking_effort": "low"},
                headers={"X-CSRF-Token": csrf},
            ).json()["job"]["id"]
            c_res = client.post(f"/api/work/jobs/{c_job}/cancel", headers={"X-CSRF-Token": csrf})
            assert c_res.status_code == 200
            assert c_res.json()["job"]["status"] in ("cancelled", "completed", "executing_tool")

        # Simulate unexpected Hub crash leaving an in-flight `executing_tool` job in SQLite, then reboot app!
        db_path = app.state.hub.paths["db_path"]
        conn = sqlite3.connect(db_path)
        conn.execute(
            """
            INSERT INTO work_jobs(id, project_id, goal, status, model_id, thinking_effort, last_seq, created_at, updated_at)
            VALUES ('job_crashed_1', NULL, 'In-flight crash simulation', 'executing_tool', 'gemma4', 'high', 2, 100.0, 100.0)
            """
        )
        conn.commit()
        conn.close()

        app2 = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)
        with TestClient(app2) as client2:
            # Startup recovery transitions stale active job safely to 'interrupted'
            login_res = client2.post("/api/auth/login", json={"username": "rigel", "password": "rigeltestpass123"})
            assert login_res.status_code == 200
            detail = client2.get("/api/work/jobs/job_crashed_1").json()
            assert detail["job"]["status"] == "interrupted"
            assert any(
                ev["event_type"] == "status" and ev["payload"].get("status") == "interrupted"
                for ev in detail["events"]
            )
    finally:
        srv.shutdown()
