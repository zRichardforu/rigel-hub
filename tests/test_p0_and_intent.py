"""Tests for P0 inference fixes, curated 7-profile selection, and autonomous intent routing."""

from __future__ import annotations

from pathlib import Path
import pytest

from backend.api.chat_stream import ThinkTagSplitter
from backend.config.schema import AppConfig, ContextConfig
from backend.context.manager import ContextManager
from backend.database.db import Database
from backend.models.catalog import ModelCatalog
from backend.tools.intent import plan_tools_for_turn
from tests.conftest import write_synthetic_gguf


def test_think_tag_splitter_separates_reasoning_cleanly():
    sp = ThinkTagSplitter()
    r1, c1 = sp.feed("<thi")
    assert r1 == "" and c1 == ""
    r2, c2 = sp.feed("nk>Step 1: 2+2=4</th")
    assert "Step 1" in r2 and c2 == ""
    r3, c3 = sp.feed("ink>\n4")
    r4, c4 = sp.flush()
    assert (r1 + r2 + r3 + r4).strip() == "Step 1: 2+2=4"
    assert (c1 + c2 + c3 + c4).strip() == "4"


def test_think_tag_splitter_preserves_normal_text_without_tags():
    sp = ThinkTagSplitter()
    r1, c1 = sp.feed("Hello there!")
    r2, c2 = sp.flush()
    assert (r1 + r2) == ""
    assert (c1 + c2) == "Hello there!"


@pytest.mark.asyncio
async def test_failed_and_orphaned_streaming_messages_do_not_poison_context(tmp_path: Path):
    db_path = tmp_path / "p0.sqlite3"
    db = Database(db_path)
    cid = db.create_conversation(title="Recovery")["id"]
    db.add_message(cid, "user", "First valid question")
    db.add_message(cid, "assistant", "First valid answer")
    db.add_message(cid, "assistant", "Corrupt crash text", status="error")
    orphan_id = db.add_message(cid, "assistant", "Partial unfinished", status="streaming")

    # Re-opening DB sweeps orphaned 'streaming' rows to 'cancelled'
    db2 = Database(db_path)
    orphan = db2.get_message(orphan_id)
    assert orphan is not None and orphan["status"] == "cancelled"

    cm = ContextManager(ContextConfig(), db2)
    res = await cm.build_prompt_messages(
        conversation_id=cid,
        base_system_prompt="Be concise.",
        user_text="Follow up",
        context_limit=4096,
        max_output_tokens=512,
        vision_supported=False,
    )
    joined = "\n".join(str(m["content"]) for m in res.messages)
    assert "Corrupt crash text" not in joined
    assert "First valid answer" in joined


def test_curated_models_no_duplicates_and_llama32_template_override(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {"general.architecture": "gemma4", "general.name": "Gemma E4B", "general.file_type": 15},
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-mmproj-f16.gguf",
        {"general.architecture": "clip", "general.type": "mmproj", "general.name": "Gemma E4B", "general.file_type": 1},
    )
    write_synthetic_gguf(
        mdir / "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
        {"general.architecture": "qwen2", "general.name": "Qwen2.5 Coder 7B", "general.size_label": "7B", "general.file_type": 15, "tokenizer.chat_template": "{{ messages }}"},
    )
    write_synthetic_gguf(
        mdir / "WhiteRabbitNeo-2.5-Qwen-2.5-Coder-7B-Q4_K_M.gguf",
        {"general.architecture": "qwen2", "general.name": "Qwen2.5 Coder 7B", "general.size_label": "7B", "general.file_type": 15, "tokenizer.chat_template": "{{ messages }}"},
    )
    write_synthetic_gguf(
        mdir / "llama3.2-1b-uncensored.gguf",
        {
            "general.architecture": "llama",
            "general.name": "Llama 3.2 1B",
            "general.size_label": "1B",
            "general.file_type": 7,
            "tokenizer.ggml.eos_token_id": 128001,
        },
    )

    cfg = AppConfig()
    cfg.models.directories = [str(mdir)]
    cat = ModelCatalog(cfg)
    cat.scan()

    curated = cat.curated_entries
    assert len(curated) == 3  # Everyday, Coding (deduped), Instant
    assert [c.label for c in curated] == ["Everyday", "Coding", "Instant"]
    cur_dict = curated[0].to_curated_dict()
    assert "quantization" not in cur_dict
    assert "size_gb" not in cur_dict

    instant = next(c for c in curated if c.label == "Instant")
    assert instant.has_chat_template is False
    assert "chat_template" in instant.effective_profile
    assert "<|im_end|>" in instant.effective_profile["stop_sequences"]

    # Models with embedded templates must NOT be overwritten
    coding = next(c for c in curated if c.label == "Coding")
    assert coding.has_chat_template is True
    assert "chat_template" not in coding.effective_profile


def test_autonomous_intent_plan_for_greetings_math_plot_and_web():
    p_hi = plan_tools_for_turn("Hello!", tools_enabled=True, search_enabled=True, supports_native=False)
    assert p_hi.tool_names == set() and p_hi.deterministic_calls == []

    p_det = plan_tools_for_turn(
        "Calculate the determinant of [[2, 1], [1, 3]]",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
    )
    assert any(name == "matrix_operation" and args["operation"] == "det" for name, args in p_det.deterministic_calls)

    p_plot = plan_tools_for_turn(
        "Plot the derivative of sin(x)",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
    )
    assert any(name == "python_execute" for name, _ in p_plot.deterministic_calls)

    p_web = plan_tools_for_turn(
        "What is the current version of Ubuntu?",
        tools_enabled=True,
        search_enabled=True,
        supports_native=False,
    )
    assert any(name == "web_search" for name, _ in p_web.deterministic_calls)
