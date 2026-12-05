"""Phase 8B tests: Global Resource Manager, leases, OpenAI-compatible/exclusive classes, Work->Chat safe interruption."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.inference.lifecycle import ModelState
from backend.inference.resource_manager import (
    WORK_INTERRUPTION_NOTICE,
    ConsumerKind,
    WorkYieldHook,
)
from backend.main import create_app
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def _parse_ndjson(raw: str) -> list[dict]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


@pytest.mark.asyncio
async def test_resource_manager_work_interruption_grace_and_resume_lifecycle(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "llama3.2-1b-uncensored.gguf",
        {
            "general.architecture": "llama",
            "general.name": "Llama 3.2 1B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{{ messages[0]['content'] }}",
        },
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}",
        },
    )
    (tmp_path / "config.toml").write_text(
        f'[models]\ndirectories = ["{mdir}"]\n[resources]\ngrace_period_s = 0.2\nwork_yield_timeout_s = 5.0\n',
        encoding="utf-8",
    )

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    try:
        rm = app.state.hub.resource_manager
        catalog = app.state.hub.catalog
        gemma = next(m for m in catalog.entries if m.profile_key == "gemma4_e4b")
        llama = next(m for m in catalog.entries if m.profile_key == "llama32_1b")

        events: list[str] = []
        resumed_payloads: list[dict] = []

        async def on_yield(reason: str):
            events.append(f"yield:{reason}")
            return {"job_id": "job_test_1", "completed_step": 2, "next_step": 3}

        async def on_resume(snapshot: dict):
            events.append(f"resume:{snapshot.get('next_step')}")
            resumed_payloads.append(snapshot)

        hook = WorkYieldHook(job_id="job_test_1", on_request_yield=on_yield, on_resume=on_resume)
        rm.attach_work_hook("job_test_1", gemma, hook)
        work_lease = await rm.acquire_lease(ConsumerKind.WORK, gemma, owner_id="job_test_1")
        assert rm.is_work_active() is True
        assert rm.active_lease.consumer == ConsumerKind.WORK
        assert app.state.hub.inference.active_model.id == gemma.id

        # Chat turn via policy while Work runs selects Instant (llama3.2-1b)
        chosen, notice, reason = rm.select_chat_model_under_policy(gemma)
        assert chosen.id == llama.id
        assert notice == WORK_INTERRUPTION_NOTICE
        assert reason == "work_active_instant_policy"

        # Acquire Chat lease -> preempts Work cleanly, unloads Gemma, verifies release, loads Llama
        chat_lease1 = await rm.acquire_lease(ConsumerKind.CHAT, chosen, owner_id="conv_1", notice=notice)
        assert "yield:chat" in events
        assert rm.suspended_work_lease is not None
        assert rm.suspended_work_lease.lease_id == work_lease.lease_id
        assert app.state.hub.inference.active_model.id == llama.id
        assert chat_lease1.notice == WORK_INTERRUPTION_NOTICE

        await rm.release_lease(chat_lease1.lease_id, allow_grace=True)
        # During 0.2s grace period, a 2nd rapid Chat message reuses loaded llama3.2-1b without reloading Work!
        await asyncio.sleep(0.05)
        assert rm.suspended_work_lease is not None
        assert app.state.hub.inference.active_model.id == llama.id
        chat_lease2 = await rm.acquire_lease(ConsumerKind.CHAT, llama, owner_id="conv_1", notice=notice)
        assert len(resumed_payloads) == 0
        await rm.release_lease(chat_lease2.lease_id, allow_grace=True)

        # Wait past grace_period_s -> auto-resumes suspended Work, reloads Gemma, reports kv_cache_restored=False
        for _ in range(40):
            if rm.suspended_work_lease is None and resumed_payloads:
                break
            await asyncio.sleep(0.05)
        assert rm.suspended_work_lease is None
        assert rm.active_lease is not None and rm.active_lease.consumer == ConsumerKind.WORK
        assert rm.active_lease.kv_cache_restored is False
        assert rm.active_lease.resumed_from_checkpoint is True
        assert app.state.hub.inference.active_model.id == gemma.id
        assert resumed_payloads == [{"job_id": "job_test_1", "completed_step": 2, "next_step": 3}]

        # Verify transition telemetry recorded memory verification & resume accurately
        ev_names = [t["event"] for t in rm.get_status()["recent_transitions"]]
        assert "memory_release_verified" in ev_names
        assert "work_resumed_from_checkpoint" in ev_names

        # Verify exclusive image generation resource class forces unload & blocks concurrent LLM while held
        rm.detach_work_hook("job_test_1")
        img_lease = await rm.acquire_lease(ConsumerKind.IMAGE_GENERATION, None, owner_id="img_job_1", backend_id="image_gen_exclusive")
        assert app.state.hub.inference.state == ModelState.UNLOADED
        with pytest.raises(RuntimeError, match="Exclusive image-generation"):
            await rm.acquire_lease(ConsumerKind.CHAT, llama, owner_id="conv_blocked")
        await rm.release_lease(img_lease.lease_id, allow_grace=False)
    finally:
        srv.shutdown()


def test_chat_stream_and_resource_api_during_active_work(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "llama3.2-1b-uncensored.gguf",
        {
            "general.architecture": "llama",
            "general.name": "Llama 3.2 1B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{{ messages[0]['content'] }}",
        },
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}",
        },
    )
    (tmp_path / "config.toml").write_text(
        f'[models]\ndirectories = ["{mdir}"]\n[resources]\ngrace_period_s = 10.0\n',
        encoding="utf-8",
    )

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    try:
        with TestClient(app) as client:
            csrf = _setup_and_login(client)
            rm = app.state.hub.resource_manager
            gemma = next(m for m in app.state.hub.catalog.entries if m.profile_key == "gemma4_e4b")

            resumed = []

            async def _y(reason: str):
                return {"step": 5}

            async def _r(snap: dict):
                resumed.append(snap)

            hook = WorkYieldHook(job_id="job_api_1", on_request_yield=_y, on_resume=_r)
            rm.attach_work_hook("job_api_1", gemma, hook)
            assert client.portal is not None

            async def _acquire_work():
                return await rm.acquire_lease(ConsumerKind.WORK, gemma, owner_id="job_api_1")

            client.portal.call(_acquire_work)

            client.post("/api/resources/backends", json={
                "backend_id": "remote_vllm",
                "label": "Remote OpenAI Endpoint",
                "endpoint_url": "https://api.example.org/v1",
                "model_name": "qwen-remote",
            }, headers={"X-CSRF-Token": csrf})
            b_list = client.get("/api/resources/backends").json()["backends"]
            bids = {b["backend_id"] for b in b_list}
            assert {"rigel_cpp", "image_gen_exclusive", "remote_vllm"} <= bids

            # SSRF check rejects private IP unless explicit allow_private_lan
            bad = client.post("/api/resources/backends", json={
                "backend_id": "bad_local",
                "label": "Bad Local",
                "endpoint_url": "http://127.0.0.1:9999/v1",
            }, headers={"X-CSRF-Token": csrf})
            assert bad.status_code == 400

            # Active Work preempts cleanly -> runs Chat on Instant model with exact notice
            cid = client.post("/api/conversations", json={"title": "Resource Test"}, headers={"X-CSRF-Token": csrf}).json()["conversation"]["id"]
            mstate.next_chunks = [[{"content": "Quick response from Instant."}]]
            r = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": gemma.id, "text": "What is 2+2?"},
                headers={"X-CSRF-Token": csrf},
            )
            assert r.status_code == 200
            evs = _parse_ndjson(r.text)
            notice_ev = next((e for e in evs if e.get("type") == "resource_notice"), None)
            assert notice_ev is not None
            assert notice_ev["notice"] == WORK_INTERRUPTION_NOTICE
            done = next(e for e in evs if e.get("type") == "done")
            assert done["orchestration"]["resource_notice"] == WORK_INTERRUPTION_NOTICE
            assert "llama3.2-1b" in done["orchestration"]["resource_lease"]["model_id"]

            # Manual resume triggers Work reload immediately during grace period
            res_resume = client.post("/api/resources/resume-work", headers={"X-CSRF-Token": csrf})
            assert res_resume.status_code == 200
            assert res_resume.json()["resumed"] is True
            assert resumed == [{"step": 5}]
            rm.detach_work_hook("job_api_1")
    finally:
        srv.shutdown()
