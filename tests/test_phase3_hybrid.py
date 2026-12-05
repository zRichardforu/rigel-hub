"""Phase 3 regression tests: EN/RU routing, follow-ups, 3-tier orchestration, research, physics, self-correction, memory."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient

from backend.config.schema import AppConfig, ContextConfig, SearchConfig, ToolsConfig
from backend.context.manager import ContextManager
from backend.database.db import Database
from backend.main import create_app
from backend.models.gguf_meta import inspect_gguf
from backend.search.evidence import extract_relevant_passages, rank_search_hits, validate_citations
from backend.search.searxng_client import SearchHit, SearXNGClient
from backend.tools.intent import route_intent_and_tier
from backend.tools.math_tools import register_math_tools
from backend.tools.registry import ToolContext, ToolRegistry
from backend.tools.sandbox import SandboxExecutor
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def test_en_ru_intent_routing_and_contextual_followups():
    # Casual Tier A (English & Russian)
    r_en = route_intent_and_tier("Hello!", tools_enabled=True, search_enabled=True, supports_native=True)
    assert r_en.tier == "A" and r_en.recommended_tools == [] and "casual_conversation" in r_en.intents
    r_ru = route_intent_and_tier("Привет, как дела?", tools_enabled=True, search_enabled=True, supports_native=True)
    assert r_ru.tier == "A" and r_ru.recommended_tools == []

    # Physics & engineering EN/RU
    r_phys = route_intent_and_tier(
        "Convert 72 km/h to m/s and compute the kinetic energy of a 4 kg mass",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
    )
    assert "mathematical_computation" in r_phys.intents
    assert "physics_calculate" in r_phys.recommended_tools
    assert any(n == "physics_calculate" for n, _ in r_phys.deterministic_calls)

    # Contextual follow-up inheritance (EN & RU)
    history = [
        {"role": "user", "content": "Solve y = sin(x^2) derivative"},
        {"role": "assistant", "content": "The derivative is 2*x*cos(x^2)."},
    ]
    r_fu_en = route_intent_and_tier(
        "Now plot it.",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
        recent_messages=history,
    )
    assert "visualisation" in r_fu_en.intents
    assert any(n == "plot_function" for n, _ in r_fu_en.deterministic_calls)

    r_fu_ru = route_intent_and_tier(
        "А теперь построй график.",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
        recent_messages=history,
    )
    assert "visualisation" in r_fu_ru.intents

    r_check_ru = route_intent_and_tier(
        "Перепроверь вычисления",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
        recent_messages=[{"role": "user", "content": "Solve x^2 - 5x + 6 = 0"}],
    )
    assert r_check_ru.verification_required is True
    assert any(n == "solve_equation" for n, _ in r_check_ru.deterministic_calls)

    r_fresh_ru = route_intent_and_tier(
        "А что насчёт последней версии?",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
        recent_messages=[{"role": "user", "content": "Tell me about Ubuntu desktop"}],
    )
    assert r_fresh_ru.requires_fresh_information is True
    assert r_fresh_ru.research_budget >= 1


def test_evidence_ranking_passage_extraction_and_citation_audit():
    hits = [
        SearchHit(url="https://a.org/1", title="Unrelated blog", snippet="Cooking recipe with garlic and herbs.", published_at="2021-01-01"),
        SearchHit(url="https://docs.python.org/3/", title="Python 3 Docs", snippet="Python 3.14 documentation covers asyncio, unittest, and venv.", published_at="2026-02-01"),
        SearchHit(url="https://docs.python.org/3/dup", title="Python 3 Docs Mirror", snippet="Python 3.14 documentation covers asyncio, unittest, and venv.", published_at="2026-02-01"),
    ]
    ranked = rank_search_hits(hits, "Python 3.14 documentation asyncio", max_hits=5)
    assert ranked[0].url == "https://docs.python.org/3/"
    # Duplicate snippet dropped
    assert len(ranked) == 2

    long_text = (
        "Intro paragraph about unrelated navigation menus.\n\n"
        "Bubblewrap creates an unprivileged Linux mount and user namespace with --unshare-all.\n\n"
        "Footer copyright text."
    )
    passages = extract_relevant_passages(long_text, "Bubblewrap user namespace", max_passages=2)
    assert len(passages) >= 1 and "unshare-all" in passages[0]

    audit = validate_citations(
        "Confirmed via [Docs](https://docs.python.org/3/) [S1], ignoring [Fake](https://fabricated.invalid/404) [S99].",
        [{"url": "https://docs.python.org/3/", "source_ref": "S1"}],
    )
    assert audit.all_valid is False
    assert "https://fabricated.invalid/404" in audit.invalid_urls
    assert "S99" in audit.invalid_source_tags


@pytest.mark.asyncio
async def test_searxng_granular_health_diagnostics():
    def h_429(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        if req.url.path == "/search":
            return httpx.Response(429, text="Too many requests")
        return httpx.Response(200, text="OK")

    c1 = SearXNGClient(SearchConfig(), transport=httpx.MockTransport(h_429))
    diag1 = await c1.check_health(probe_json=True)
    assert diag1["agent"]["diagnosis"] == "rate_limited"
    assert diag1["agent"]["ok"] is False

    def h_captive(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/healthz":
            return httpx.Response(302, headers={"Location": "http://captive.portal/login"})
        return httpx.Response(200, text="OK")

    c2 = SearXNGClient(SearchConfig(), transport=httpx.MockTransport(h_captive))
    diag2 = await c2.check_health(probe_json=False)
    assert diag2["agent"]["diagnosis"] == "captive_portal"

    def h_unresp(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        if req.url.path == "/search":
            return httpx.Response(200, json={"results": [], "unresponsive_engines": [["ddg", "timeout"]]})
        return httpx.Response(200, text="OK")

    c3 = SearXNGClient(SearchConfig(), transport=httpx.MockTransport(h_unresp))
    diag3 = await c3.check_health(probe_json=True)
    assert diag3["agent"]["diagnosis"] == "upstream_engine_failure"


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bwrap required")
@pytest.mark.asyncio
async def test_physics_units_and_extraneous_root_verification(tmp_path: Path):
    db = Database(tmp_path / "p3_math.sqlite3")
    cid = db.create_conversation()["id"]
    reg = ToolRegistry()
    sb = SandboxExecutor(ToolsConfig(sandbox_backend="bwrap"), artifacts_dir=tmp_path / "arts", sessions_dir=tmp_path / "sess")
    register_math_tools(reg, sb)
    ctx = ToolContext(conversation_id=cid, message_id=None, db=db)

    # Unit conversion + kinetic energy check: 72 km/h = 20 m/s -> 0.5 * 4 * 20^2 = 800 J
    _, p_res = await reg.execute(
        "physics_calculate",
        {"formula": "kinetic_energy", "inputs": {"mass": "4 kg", "velocity": "72 km/h"}},
        ctx,
    )
    assert p_res.is_error is False, p_res.output
    pdata = json.loads(p_res.output)
    assert abs(pdata["computed_results"]["kinetic_energy_J"] - 800.0) < 1e-6
    assert pdata["verification"]["passed"] is True

    # Extraneous root exclusion: (x^2 - 1)/(x - 1) = 0 -> x = 1 causes 0 denominator!
    _, s_res = await reg.execute("solve_equation", {"equation": "(x^2 - 1)/(x - 1) = 0"}, ctx)
    assert s_res.is_error is False
    sdata = json.loads(s_res.output)
    assert sdata["solutions"] == [{"x": "-1"}]


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bwrap required")
def test_python_self_correction_and_adaptive_reasoning_and_memories(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<thought>{% endif %}{{ messages }}",
            "tokenizer.ggml.bos_token_id": 2,
            "tokenizer.ggml.eos_token_id": 1,
        },
    )
    meta_probe = inspect_gguf(mdir / "gemma4-e4b-Q4_K_M.gguf")
    assert meta_probe.bos_token_id == 2 and meta_probe.eos_token_id == 1

    (tmp_path / "config.toml").write_text(
        f'[auth]\nenabled = false\n[models]\ndirectories = ["{mdir}"]\n',
        encoding="utf-8",
    )

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    try:
        app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)
        with TestClient(app) as client:
            # Persistent Memory CRUD API
            r_m = client.post("/api/memories", json={"content": "User prefers metric SI units."})
            assert r_m.status_code == 200
            mid = r_m.json()["memory"]["id"]
            assert len(client.get("/api/memories").json()["memories"]) == 1
            client.patch(f"/api/memories/{mid}", json={"enabled": False})
            assert client.get("/api/memories").json()["memories"][0]["enabled"] == 0
            client.patch(f"/api/memories/{mid}", json={"enabled": True, "content": "User always prefers SI units."})

            cid = client.post("/api/conversations", json={"title": "SelfCorr"}).json()["conversation"]["id"]

            # Turn 1: Tier A casual greeting sets enable_thinking=False when template supports it, and omits tools
            mstate.next_chunks = [[{"content": "Hi there!"}]]
            r_hi = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": "gemma4-e4b-Q4_K_M.gguf", "text": "Hello!"},
            )
            assert r_hi.status_code == 200
            req_hi = mstate.requests_seen[-1]
            assert "tools" not in req_hi
            assert req_hi.get("chat_template_kwargs") == {"enable_thinking": False}

            # Turn 2: Python self-correction loop (failing script -> model fixes code -> succeeds!)
            mstate.next_chunks = [
                [
                    {
                        "tool_calls": [
                            {"index": 0, "id": "py1", "function": {"name": "python_execute", "arguments": '{"code": "print(undefined_var)"}'}}
                        ]
                    }
                ],
                [
                    {
                        "tool_calls": [
                            {"index": 0, "id": "py2", "function": {"name": "python_execute", "arguments": '{"code": "print(6 * 7)"}'}}
                        ]
                    }
                ],
                [{"content": "Corrected code output is 42."}],
            ]
            r_py = client.post(
                "/api/chat/stream",
                json={"conversation_id": cid, "model_id": "gemma4-e4b-Q4_K_M.gguf", "text": "Run a Python script to compute 6*7"},
            )
            evs = [json.loads(ln) for ln in r_py.text.splitlines() if ln.strip()]
            results_ev = [e for e in evs if e.get("type") == "tool_result"]
            assert len(results_ev) == 2
            assert results_ev[0]["is_error"] is True and results_ev[1]["is_error"] is False
            done_ev = next(e for e in evs if e.get("type") == "done")
            assert done_ev["orchestration"]["self_correction_attempts"] == 1
            assert "42" in client.get(f"/api/conversations/{cid}").json()["messages"][-1]["content"]

            client.delete(f"/api/memories/{mid}")
    finally:
        srv.shutdown()
