"""Phase 8A regression tests: Chat file artifacts, RU/EN follow-ups, Fontconfig sandbox, SearXNG diagnostics."""

from __future__ import annotations

import json
import pytest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.config.schema import SearchConfig, ToolsConfig
from backend.files.formats import match_fenced_source_files
from backend.main import create_app
from backend.runtime import PendingTaskState, build_deliverable_expectation, resolve_context_and_intent
from backend.runtime.state import derive_pending_task_state
from backend.search.searxng_client import SearXNGClient
from backend.tools.intent import route_intent_and_tier
from backend.tools.sandbox import SandboxExecutor
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def _parse_ndjson(raw: str) -> list[dict]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def test_source_file_routing_download_followups_and_conv9_10_recovery():
    # Conv 10 msg 70: uppercase extension + "Give me ... as downloadable file"
    dec = route_intent_and_tier(
        "Give me calculator.CPP and calculator.hpp as downloadable file",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert "create_file" in dec.recommended_tools
    assert "create_files" in dec.recommended_tools
    assert "python_execute" not in dec.recommended_tools
    exp = build_deliverable_expectation("Give me calculator.CPP and calculator.hpp as downloadable file", dec)
    assert exp.requires_execution is True
    assert exp.expected_filenames == ["calculator.CPP", "calculator.hpp"]

    # Conv 9 msg 62-67 chain: failed python_execute + corrupted/failed followup chain
    recent = [
        {"id": 60, "role": "user", "content": "Plot y = x^2", "orchestration_meta_json": "{}"},
        {
            "id": 61,
            "role": "assistant",
            "content": "Plotted.",
            "orchestration_meta_json": json.dumps({"tools_used": ["plot_function"], "pending_task": {"task_kind": "plot", "resolved": True}}),
        },
        {"id": 62, "role": "user", "content": "Create calculator.cpp and calculator.hpp as separate downloadable files", "orchestration_meta_json": "{}"},
        {
            "id": 63,
            "role": "assistant",
            "content": "```cpp\n// calculator.hpp\n#pragma once\nclass Calc {};\n```\n```cpp\n// calculator.cpp\n#include \"calculator.hpp\"\n```",
            "orchestration_meta_json": json.dumps(
                {
                    "tools_used": ["python_execute"],
                    "pending_task": {"task_kind": "plot", "requested_filenames": ["calculator.cpp", "calculator.hpp"], "resolved": False},
                }
            ),
        },
        {"id": 64, "role": "user", "content": "Лай мне сам файл", "orchestration_meta_json": "{}"},
        {"id": 65, "role": "assistant", "content": "Слово 'лай'...", "orchestration_meta_json": json.dumps({"tools_used": []})},
    ]
    arts = [{"id": 1, "message_id": 61, "filename": "plot.png", "kind": "plot_png"}]

    pt = derive_pending_task_state(recent, artifacts=arts)
    assert pt.task_kind == "file"
    assert pt.resolved is False
    assert pt.requested_filenames == ["calculator.cpp", "calculator.hpp"]

    for followup in (
        "Дай мне файлы скачать",
        "Дай мне сами файлы.",
        "Нет. Дай мне as a downloadable file",
        "Give me the files.",
    ):
        r_dec, r_pt, eff = resolve_context_and_intent(
            followup,
            tools_enabled=True,
            search_enabled=True,
            supports_native=False,
            recent_messages=recent,
            artifacts=arts,
        )
        assert r_pt.task_kind == "file"
        assert "create_file" in r_dec.recommended_tools
        assert "calculator.cpp" in eff and "calculator.hpp" in eff
        r_exp = build_deliverable_expectation(eff, r_dec, pending_task=r_pt)
        assert r_exp.requires_execution is True
        assert set(r_exp.expected_filenames) == {"calculator.cpp", "calculator.hpp"}


def test_match_fenced_source_files_strict_vs_ambiguous():
    text = (
        "### `calculator.hpp`\n```cpp\n#pragma once\nint add(int a, int b);\n```\n\n"
        "### `calculator.cpp`\n```cpp\n#include \"calculator.hpp\"\nint add(int a, int b) { return a + b; }\n```\n"
    )
    matched = match_fenced_source_files(text, ["calculator.cpp", "calculator.hpp", "report.xlsx"])
    assert dict(matched) == {
        "calculator.cpp": '#include "calculator.hpp"\nint add(int a, int b) { return a + b; }\n',
        "calculator.hpp": "#pragma once\nint add(int a, int b);\n",
    }
    # Ambiguous two python blocks without names for 2 python files must NOT guess arbitrarily
    ambig = "```python\nx = 1\n```\n```python\ny = 2\n```\n"
    assert match_fenced_source_files(ambig, ["a.py", "b.py"]) == []


@pytest.mark.asyncio
async def test_bwrap_matplotlib_has_no_fontconfig_warning(tmp_path: Path):
    sb = SandboxExecutor(
        ToolsConfig(sandbox_backend="bwrap", sandbox_timeout_s=15),
        artifacts_dir=tmp_path / "arts",
        sessions_dir=tmp_path / "sess",
    )
    if sb.detect_backend() != "bwrap":
        pytest.skip("bwrap unavailable")
    res = await sb.execute(
        "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\nplt.plot([1,2],[3,4])\nplt.savefig('ok.png')\nprint('PLOT_OK')",
        conversation_id=1,
    )
    assert res.ok is True, res
    assert "PLOT_OK" in res.stdout
    assert "Fontconfig error" not in (res.stderr or "")


def test_chat_stream_recovers_source_blocks_into_verified_artifacts_and_batch_create_files(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
        {
            "general.architecture": "qwen2",
            "general.name": "Qwen2.5 Coder 7B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{{ messages[0]['content'] }}",
        },
    )
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    try:
        with TestClient(app) as client:
            csrf = _setup_and_login(client)
            models = client.get("/api/models").json()["models"]
            coder_id = models[0]["id"]
            cid = client.post("/api/conversations", json={"title": "Files"}, headers={"X-CSRF-Token": csrf}).json()["conversation"]["id"]

            # Simulate non-native coder outputting fenced C++ blocks without tool call; recovery should prompt create_file,
            # and even if retry emits empty/plain text, strict fenced code-block recovery creates verified artifacts!
            code_reply = (
                "**calculator.hpp**\n```cpp\n#pragma once\nstruct Calc { int add(int a, int b); };\n```\n\n"
                "**calculator.cpp**\n```cpp\n#include \"calculator.hpp\"\nint Calc::add(int a, int b) { return a + b; }\n```\n"
            )
            mstate.next_chunks = [
                [{"content": code_reply}],
                [{"content": ""}],
            ]
            r = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": coder_id, "text": "Create calculator.cpp and calculator.hpp as separate downloadable files"},
                headers={"X-CSRF-Token": csrf},
            )
            assert r.status_code == 200
            evs = _parse_ndjson(r.text)
            done = next(e for e in evs if e["type"] == "done")
            names = sorted(a["filename"] for a in done["artifacts"])
            assert names == ["calculator.cpp", "calculator.hpp"]
            assert done["orchestration"]["completion_validation"]["passed"] is True
            assert done["orchestration"]["pending_task"]["task_kind"] == "file"
            assert done["orchestration"]["pending_task"]["resolved"] is True
            # Verify downloaded file bytes match recovered source content
            for art in done["artifacts"]:
                dl = client.get(f"/api/artifacts/{art['id']}?download=1")
                assert dl.status_code == 200
                if art["filename"] == "calculator.hpp":
                    assert "#pragma once" in dl.text
                else:
                    assert "Calc::add" in dl.text

            # Verify create_file recovery hint wasn't hardcoded python_execute and system prompt enforces same-language reply
            assert len(mstate.requests_seen) >= 2
            sys_msg = str((mstate.requests_seen[0].get("messages") or [{}])[0].get("content") or "")
            assert "same language" in sys_msg.lower()
            last_req_msgs = mstate.requests_seen[-1].get("messages") or []
            assert any("create_file" in str(m.get("content") or "") for m in last_req_msgs if m.get("role") == "user")
            assert not any('{"name": "python_execute"' in str(m.get("content") or "") for m in last_req_msgs if m.get("role") == "user")

            # Also verify fallback tag invocation of batch create_files tool
            mstate.next_chunks = [
                [
                    {
                        "content": '<rigel_tool>{"name":"create_files","arguments":{"files":[{"filename":"a.py","content":"x=1\\n"},{"filename":"b.py","content":"y=2\\n"}]}}</rigel_tool>'
                    }
                ],
                [{"content": "Created a.py and b.py."}],
            ]
            r2 = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": coder_id, "text": "Give me a.py and b.py as downloadable files"},
                headers={"X-CSRF-Token": csrf},
            )
            assert r2.status_code == 200
            done2 = next(e for e in _parse_ndjson(r2.text) if e["type"] == "done")
            assert sorted(a["filename"] for a in done2["artifacts"]) == ["a.py", "b.py"]
            assert done2["orchestration"]["completion_validation"]["passed"] is True
    finally:
        srv.shutdown()


@pytest.mark.asyncio
async def test_searxng_granular_engine_timeout_and_dns_diagnostics():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        if request.url.path == "/search":
            return httpx.Response(
                200,
                json={
                    "results": [],
                    "unresponsive_engines": [["brave", "timeout"], ["duckduckgo", "timeout"]],
                },
            )
        return httpx.Response(200, text="<html></html>")

    client = SearXNGClient(
        SearchConfig(agent_url="http://127.0.0.1:8082", personal_url="http://127.0.0.1:8081"),
        transport=httpx.MockTransport(handler),
    )

    async def fake_dns_fail(hostname: str = "wikipedia.org", timeout_s: float = 1.5):
        return False, "Temporary failure in name resolution"

    with patch("backend.search.searxng_client._check_dns_resolution", fake_dns_fail):
        res = await client.check_health(probe_json=True)
    ag = res["agent"]
    assert ag["container_reachable"] is True
    assert ag["api_json_ok"] is True
    assert ag["diagnosis"] == "upstream_engine_failure"
    assert ag["upstream_connectivity"] == "dns_failure"
    assert ag["dns_ok"] is False
    assert ag["unresponsive_engine_details"] == [
        {"engine": "brave", "reason": "timeout"},
        {"engine": "duckduckgo", "reason": "timeout"},
    ]


def test_favicon_asset_versioning_and_work_ui_mode_switch_responsive(tmp_path: Path):
    import os
    import threading
    import time
    import uvicorn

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
    srv_inf, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    try:
        with TestClient(app) as client:
            idx = client.get("/")
            assert idx.status_code == 200
            assert "{{ASSET_V}}" not in idx.text
            assert "X-Rigel-Asset-Version" in idx.headers
            ver = idx.headers["X-Rigel-Asset-Version"]
            assert f"/static/css/app.css?v={ver}" in idx.text
            assert f"/static/js/app.js?v={ver}" in idx.text
            assert client.get("/favicon.ico").status_code == 200
            assert client.get("/favicon.svg").status_code == 200
            module = client.get("/static/js/work-editor.js")
            assert module.headers["cache-control"] == "no-cache"
            cached = client.get("/static/js/work-editor.js", headers={"If-None-Match": module.headers["etag"]})
            assert cached.status_code == 304
            assert cached.headers["cache-control"] == "no-cache"

        if os.environ.get("RIGEL_SKIP_BROWSER") == "1":
            return

        from playwright.sync_api import sync_playwright

        uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
        uv_srv = uvicorn.Server(uv_cfg)
        threading.Thread(target=uv_srv.run, daemon=True).start()
        while not uv_srv.started:
            time.sleep(0.05)
        port = uv_srv.servers[0].sockets[0].getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        js_errors: list[str] = []

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 820})
                page.on("pageerror", lambda err: js_errors.append(str(err)))

                page.goto(base_url, wait_until="networkidle")
                page.fill("#auth-pass", "rigeltestpass123")
                page.click("#auth-submit")
                page.locator(".empty-hero").wait_for(state="visible")

                # Mode switch to Work and back across desktop & mobile viewports
                page.click("#mode-work-btn")
                page.locator("#work-stage").wait_for(state="visible")
                page.locator("#work-prompt-input").wait_for(state="visible")
                assert page.locator("#work-effort-select").input_value() == "medium"

                for vw, vh in [(360, 780), (390, 844), (412, 915), (768, 1024), (1280, 820)]:
                    page.set_viewport_size({"width": vw, "height": vh})
                    page.wait_for_timeout(80)
                    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    assert overflow <= 1, f"Work launcher overflow {overflow}px at {vw}x{vh}"

                # Switch to active Work workspace & check mobile tabs vs desktop inspector
                page.click("#work-files-shortcut-btn")
                page.locator("#work-active-view").wait_for(state="visible")
                page.set_viewport_size({"width": 390, "height": 844})
                page.locator("#work-mobile-tabs").wait_for(state="visible")
                page.locator("#work-mobile-tabs button[data-work-tab='terminal']").click()
                page.locator("#work-panel-terminal").wait_for(state="visible")
                page.locator("#work-mobile-tabs button[data-work-tab='results']").click()
                page.locator("#work-panel-results").wait_for(state="visible")

                # Back to Chat preserves normal Chat workflow cleanly
                page.set_viewport_size({"width": 1280, "height": 820})
                page.click("#mode-chat-btn")
                page.locator("#stage").wait_for(state="visible")
                page.locator("#model-trigger-label").wait_for(state="visible")
                browser.close()
        finally:
            uv_srv.should_exit = True
        assert js_errors == [], f"JS errors: {js_errors}"
    finally:
        srv_inf.shutdown()
