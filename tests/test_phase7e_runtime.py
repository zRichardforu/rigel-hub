"""Phase 7E regression tests: Context-aware runtime orchestration, completion validation, edit & export."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.database.db import Database
from backend.main import create_app
from backend.models.catalog import CatalogEntry
from backend.runtime import (
    CompletionValidator,
    ExecutionDiagnostics,
    ExecutionState,
    PendingTaskState,
    build_deliverable_expectation,
    get_model_capability_profile,
    readable_status_for_state,
    resolve_context_and_intent,
)
from backend.runtime.state import derive_pending_task_state
from backend.tools.intent import route_intent_and_tier
from backend.tools.registry import ToolExecutionResult
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def _parse_ndjson(resp_text: str) -> list[dict]:
    events = []
    for line in resp_text.splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def test_intent_fixes_calc_plural_plots_not_code_and_explanation_guard():
    # 1. "Calc 169**2 using python"
    d_calc = route_intent_and_tier(
        "Calc 169**2 using python",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
    )
    assert "mathematical_computation" in d_calc.intents
    assert d_calc.explicit_python_requested is True
    assert d_calc.deterministic_calls
    assert d_calc.deterministic_calls[0][0] == "python_execute"
    assert "169**2" in d_calc.deterministic_calls[0][1]["code"]

    # 2. Separate plural plots must extract 2 plot_function deterministic calls and not drop into programming-only
    d_plots = route_intent_and_tier(
        "Create two separate plots of y = x^2 and y = x^3",
        tools_enabled=True,
        search_enabled=False,
        supports_native=True,
    )
    assert "visualisation" in d_plots.intents
    assert d_plots.recommended_tools
    assert "plot_function" in d_plots.recommended_tools
    plot_calls = [c for c in d_plots.deterministic_calls if c[0] == "plot_function"]
    assert len(plot_calls) == 2
    assert plot_calls[0][1]["expression"].replace("**", "^") == "x^2"
    assert plot_calls[1][1]["expression"].replace("**", "^") == "x^3"

    # 3. Negated code phrase must not wipe tools or trigger programming mode
    d_neg = route_intent_and_tier(
        "Use your tool and give me visualisation. Not code",
        tools_enabled=True,
        search_enabled=False,
        supports_native=True,
    )
    assert "programming" not in d_neg.intents
    assert d_neg.explicit_tool_requested is True
    assert d_neg.recommended_tools

    # 4. Negative control: explanation only must not mandate execution
    d_explain = route_intent_and_tier(
        "Explain how Matplotlib works.",
        tools_enabled=True,
        search_enabled=False,
        supports_native=True,
    )
    exp = build_deliverable_expectation("Explain how Matplotlib works.", d_explain)
    assert exp.requires_execution is False
    assert exp.expected_plot_count == 0


def test_context_resolver_conv8_followup_en_and_ru_and_older_task_isolation():
    # Exact Conv 8 scenario: older python arithmetic succeeded, then plot turn failed by returning code only
    recent = [
        {"id": 49, "role": "user", "content": "Calc 169**2 using python", "orchestration_meta_json": "{}"},
        {
            "id": 50,
            "role": "assistant",
            "content": "28561",
            "orchestration_meta_json": json.dumps({"tools_used": ["python_execute"]}),
        },
        {
            "id": 52,
            "role": "user",
            "content": "Create two separate plots: y = x^2 and y = x^3",
            "orchestration_meta_json": "{}",
        },
        {
            "id": 53,
            "role": "assistant",
            "content": "```python\nimport matplotlib.pyplot as plt\n```\nI generated plot_quadratic.png and plot_cubic.png.",
            "orchestration_meta_json": json.dumps({"tools_used": []}),
        },
    ]
    d, pending, eff = resolve_context_and_intent(
        "Use your tool and give me visualisation. Not code",
        tools_enabled=True,
        search_enabled=True,
        supports_native=True,
        recent_messages=recent,
        artifacts=[],
    )
    assert pending.task_kind == "plot"
    assert pending.separate_figures is True
    assert len(pending.requested_functions) == 2
    assert "169**2" not in eff
    assert "visualisation" in d.intents
    plot_calls = [c for c in d.deterministic_calls if c[0] == "plot_function"]
    assert len(plot_calls) == 2

    # Russian follow-ups: "Не код, а сам график" / "Сделай два отдельных изображения"
    ru_recent = [
        {"id": 1, "role": "user", "content": "Построй два графика y = sin(x) и y = cos(x)", "orchestration_meta_json": "{}"},
        {"id": 2, "role": "assistant", "content": "```python\nplt.plot(...)\n```", "orchestration_meta_json": json.dumps({"tools_used": []})},
    ]
    d_ru, pending_ru, _ = resolve_context_and_intent(
        "Не код, а сам график. Сделай два отдельных изображения.",
        tools_enabled=True,
        search_enabled=False,
        supports_native=True,
        recent_messages=ru_recent,
        artifacts=[],
    )
    assert pending_ru.task_kind == "plot"
    assert len([c for c in d_ru.deterministic_calls if c[0] == "plot_function"]) == 2

    # "Do the same for cos(x)" after completed plot turn
    done_recent = [
        {"id": 10, "role": "user", "content": "Plot y = x^2", "orchestration_meta_json": "{}"},
        {
            "id": 11,
            "role": "assistant",
            "content": "Here is the plot.",
            "orchestration_meta_json": json.dumps({"tools_used": ["plot_function"]}),
        },
    ]
    d_same, _, eff_same = resolve_context_and_intent(
        "Do the same for cos(x)",
        tools_enabled=True,
        search_enabled=False,
        supports_native=True,
        recent_messages=done_recent,
        artifacts=[{"id": 1, "message_id": 11, "filename": "plot.png", "kind": "plot_png"}],
    )
    assert "cos(x)" in eff_same.lower()
    assert any(c[0] == "plot_function" and "cos(x)" in c[1]["expression"] for c in d_same.deterministic_calls)

    # Completed unrelated chat turn must NOT resurrect an older resolved/unfinished task from turn 1
    isolated_recent = [
        {"id": 1, "role": "user", "content": "Plot y = x^2", "orchestration_meta_json": "{}"},
        {"id": 2, "role": "assistant", "content": "```python\nplt.plot()\n```", "orchestration_meta_json": json.dumps({"tools_used": []})},
        {"id": 3, "role": "user", "content": "What is the capital of France?", "orchestration_meta_json": "{}"},
        {"id": 4, "role": "assistant", "content": "Paris.", "orchestration_meta_json": json.dumps({"tools_used": []})},
    ]
    pt_iso = derive_pending_task_state(isolated_recent, artifacts=[])
    assert pt_iso.task_kind == "none"


def test_completion_validator_fake_prose_and_diagnostics_redaction(tmp_path: Path):
    routing = route_intent_and_tier(
        "Create two separate plots of y = x^2 and y = x^3",
        tools_enabled=True,
        search_enabled=False,
        supports_native=True,
    )
    exp = build_deliverable_expectation("Create two separate plots of y = x^2 and y = x^3", routing)

    # False prose + zero tools -> fail
    out_fake = CompletionValidator.validate(
        expectation=exp,
        response_text='Calling tool: create_file(content="...")\nI have executed the code and generated two separate image files: plot_quadratic.png and plot_cubic.png.',
        tool_exec_records=[],
        artifacts=[],
    )
    assert out_fake.passed is False
    assert out_fake.fake_prose_detected is True
    assert "Calling tool" in " ".join(out_fake.missing) or "without any verified" in " ".join(out_fake.missing)

    # Only 1 valid PNG on disk -> still fail (expected 2)
    img1 = tmp_path / "p1.png"
    img1.write_bytes(b"\x89PNG\r\n\x1a\n12345")
    out_one = CompletionValidator.validate(
        expectation=exp,
        response_text="Generated plot.",
        tool_exec_records=[("plot_function", ToolExecutionResult(tool_name="plot_function", output="ok", artifacts=[{"id": 1}]))],
        artifacts=[{"id": 1, "filename": "p1.png", "kind": "plot_png", "mime_type": "image/png", "storage_path": str(img1)}],
    )
    assert out_one.passed is False
    assert "found 1" in " ".join(out_one.missing)

    # 2 valid PNGs on disk -> pass
    img2 = tmp_path / "p2.png"
    img2.write_bytes(b"\x89PNG\r\n\x1a\n67890")
    out_two = CompletionValidator.validate(
        expectation=exp,
        response_text="Both plots generated.",
        tool_exec_records=[("plot_function", ToolExecutionResult(tool_name="plot_function", output="ok"))],
        artifacts=[
            {"id": 1, "filename": "p1.png", "kind": "plot_png", "mime_type": "image/png", "storage_path": str(img1)},
            {"id": 2, "filename": "p2.png", "kind": "plot_png", "mime_type": "image/png", "storage_path": str(img2)},
        ],
    )
    assert out_two.passed is True

    # Diagnostics secret redaction and status readability
    diag = ExecutionDiagnostics(request_id="req1", conversation_id=1, selected_model="test")
    diag.record_execution(
        call_uid="c1",
        source="native",
        tool_name="web_search",
        arguments={"query": "rigel", "api_key": "super-secret-value", "payload": "x" * 250},
        started_wall=100.0,
        duration_ms=12.5,
        is_error=False,
        exit_code=0,
        artifact_ids=[],
    )
    djson = diag.to_dict()
    assert djson["tool_executions"][0]["validated_arguments"]["api_key"] == "<redacted>"
    assert djson["tool_executions"][0]["validated_arguments"]["payload"] == "<str:250 chars>"
    assert readable_status_for_state(ExecutionState.EXECUTING_TOOL, tool_name="plot_function") == "Creating visualization"
    assert readable_status_for_state(ExecutionState.EXECUTING_TOOL, tool_name="python_execute", arguments={"code": "print(169**2)"}) == "Running Python"

    # Model capability profile sanity check
    e_1b = CatalogEntry(
        id="llama32-1b.gguf",
        path=tmp_path / "llama32-1b.gguf",
        filename="llama32-1b.gguf",
        label="Instant",
        purpose="Quick tasks",
        profile_key="llama32_1b",
        architecture="llama",
        architecture_supported=True,
        quantization="Q4_K_M",
        size_label="0.8 GB",
        total_bytes=800_000_000,
        split_files=[],
        projector_path=None,
        projector_name=None,
        vision_supported=False,
        has_chat_template=False,
    )
    prof_1b = get_model_capability_profile(e_1b)
    assert prof_1b.prefer_deterministic is True
    assert prof_1b.max_tool_schema_tokens == 0


def test_end_to_end_stream_edit_recovery_and_markdown_export(tmp_path: Path):
    mdir = tmp_path / "models"
    mdir.mkdir()
    write_synthetic_gguf(
        mdir / "gemma-4-E4B-it-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "gemma4-e4b",
            "gemma4.block_count": 24,
            "gemma4.embedding_length": 2048,
            "gemma4.attention.head_count_kv": 4,
            "gemma4.attention.key_length": 128,
            "tokenizer.chat_template": "{{ messages[0]['content'] }}",
        },
        tensor_count=4,
    )
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)
        client = TestClient(app)
        csrf = _setup_and_login(client)
        headers = {"X-CSRF-Token": csrf}

        cid = client.post("/api/conversations", json={"title": "Phase7E"}, headers=headers).json()["conversation"]["id"]

        # 1) "Calc 169**2 using python" -> deterministic calculate executes and is exported in Markdown!
        mstate.next_chunks = [[{"content": "169 squared equals 28561 (verified)."}]]
        r1 = client.post(
            "/api/chat/stream",
            json={"conversation_id": cid, "model_id": "gemma-4-E4B-it-Q4_K_M.gguf", "text": "Calc 169**2 using python"},
            headers=headers,
        )
        assert r1.status_code == 200
        ev1 = _parse_ndjson(r1.text)
        done1 = next(e for e in ev1 if e["type"] == "done")
        assert "python_execute" in done1["orchestration"]["tools_used"]
        assert any("28561" in json.dumps(e) for e in ev1)

        # 2) Ask for hello.cpp, simulate model emitting fake `Calling tool: create_file(...)` prose on first attempt,
        # then succeeding via valid tool call on completion recovery!
        mstate.next_chunks = [
            [{"content": 'Calling tool: create_file(filename="hello.cpp", content="int main(){return 0;}")'}],
            [
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_cpp_1",
                            "type": "function",
                            "function": {
                                "name": "create_file",
                                "arguments": json.dumps(
                                    {
                                        "filename": "hello.cpp",
                                        "content": "#include <iostream>\nint main(){ std::cout << \"Hi\"; return 0; }\n",
                                    }
                                ),
                            },
                        }
                    ]
                }
            ],
            [{"content": "Created hello.cpp successfully."}],
        ]
        r2 = client.post(
            "/api/chat/stream",
            json={"conversation_id": cid, "model_id": "gemma-4-E4B-it-Q4_K_M.gguf", "text": "Create hello.cpp using your tool"},
            headers=headers,
        )
        assert r2.status_code == 200
        ev2 = _parse_ndjson(r2.text)
        done2 = next(e for e in ev2 if e["type"] == "done")
        assert "create_file" in done2["orchestration"]["tools_used"]
        assert any(a["filename"] == "hello.cpp" for a in done2["artifacts"])
        # Ensure raw fake "Calling tool:" prose was replaced after recovery
        conv_data = client.get(f"/api/conversations/{cid}").json()
        msgs = conv_data["messages"]
        assert "Calling tool:" not in msgs[-1]["content"]

        # 3) Test edit-message: edit the hello.cpp user message in-place (preserving user message ID!) and re-stream with skip_user_insert=True
        hello_user_msg = next(m for m in msgs if m["role"] == "user" and "hello.cpp" in m["content"])
        er = client.post(
            f"/api/conversations/{cid}/edit-message",
            json={"message_id": hello_user_msg["id"], "content": "Create two separate plots: y = x^2 and y = x^3"},
            headers=headers,
        )
        assert er.status_code == 200
        assert er.json()["removed_after"] >= 1

        mstate.requests_seen.clear()
        mstate.next_chunks = [[{"content": "Generated two separate plots for y=x^2 and y=x^3."}]]
        r3 = client.post(
            "/api/chat/stream",
            json={
                "conversation_id": cid,
                "model_id": "gemma-4-E4B-it-Q4_K_M.gguf",
                "text": "Create two separate plots: y = x^2 and y = x^3",
                "skip_user_insert": True,
            },
            headers=headers,
        )
        assert r3.status_code == 200
        ev3 = _parse_ndjson(r3.text)
        done3 = next(e for e in ev3 if e["type"] == "done")
        assert len([a for a in done3["artifacts"] if a["kind"] == "plot_png"]) == 2

        # Verify model request did NOT duplicate the edited user turn
        assert mstate.requests_seen
        last_sent_msgs = mstate.requests_seen[-1]["messages"]
        user_texts = [m["content"] for m in last_sent_msgs if m.get("role") == "user"]
        assert sum(1 for t in user_texts if "y = x^2 and y = x^3" in str(t)) == 1

        # Verify DB messages alternate User -> Assistant cleanly (no missing user prompt!)
        after_msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
        assert [m["role"] for m in after_msgs] == ["user", "assistant", "user", "assistant"]
        assert "y = x^2 and y = x^3" in after_msgs[2]["content"]

        # Verify Markdown export includes executed tools, artifacts, and messages in order
        exp_res = client.get(f"/api/conversations/{cid}/export?format=markdown")
        assert exp_res.status_code == 200
        md = exp_res.text
        assert "## User" in md
        assert "**Tool Executions:**" in md
        assert "`python_execute`" in md
        assert "`plot_function`" in md
        assert "/api/artifacts/" in md
        assert md.index("Calc 169**2 using python") < md.index("Create two separate plots")
    finally:
        srv.shutdown()
