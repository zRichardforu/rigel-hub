"""Tests for SQLite migrations, WAL mode, FTS5 triggers, export, backup, and restore."""

from __future__ import annotations

from pathlib import Path
import pytest

from backend.config.schema import ContextConfig
from backend.context.documents import chunk_text
from backend.context.manager import ContextManager
from backend.database.db import Database
from backend.database.migrations import CURRENT_SCHEMA_VERSION


def test_database_wal_migrations_export_backup_restore(tmp_path: Path):
    db_path = tmp_path / "hub.sqlite3"
    db = Database(db_path)
    assert db.schema_version == CURRENT_SCHEMA_VERSION

    with db.connect() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert fk == 1

    conv = db.create_conversation(title="Test Chat", system_prompt="Be concise")
    cid = conv["id"]
    m1 = db.add_message(cid, "user", "Explain Fourier transforms")
    db.add_message(cid, "assistant", "A Fourier transform decomposes signals into frequencies.", reasoning_content="Recall L2 integral.")
    db.add_message(cid, "user", "Cancelled turn", status="cancelled")

    md = db.export_conversation_markdown(cid)
    js = db.export_conversation_json(cid)
    assert md is not None and "Fourier transform" in md and "(cancelled)" in md
    assert js is not None and "Test Chat" in js

    # FTS5 search on messages
    hits = db.search_conversation_fts(cid, "frequencies", exclude_ids={m1})
    assert len(hits) == 1

    # Online backup + restore
    bkp = tmp_path / "backup.sqlite3"
    db.backup_to(bkp)
    db.delete_conversation(cid)
    assert db.get_conversation(cid) is None

    ver = db.restore_from(bkp)
    assert ver == CURRENT_SCHEMA_VERSION
    assert db.get_conversation(cid) is not None


@pytest.mark.asyncio
async def test_context_budgeting_summary_and_doc_rag(tmp_path: Path):
    db = Database(tmp_path / "ctx.sqlite3")
    conv = db.create_conversation(title="Long Chat", auto_summarize=True)
    cid = conv["id"]

    # Insert attachment + FTS5 chunks
    att_id = db.add_attachment(
        conversation_id=cid,
        message_id=None,
        kind="document",
        filename="notes.md",
        mime_type="text/markdown",
        byte_size=120,
        sha256="abc",
        storage_path=str(tmp_path / "notes.md"),
    )
    db.add_document_chunks(att_id, cid, chunk_text("Rigel memory policy enforces strict 4GB VRAM budgets."))

    # Add many older messages so budget triggers rolling summarization while keeping all DB rows
    for i in range(14):
        db.add_message(cid, "user", f"Historical question {i} about Vulkan and matrix ops " + ("x" * 180))
        db.add_message(cid, "assistant", f"Historical answer {i} noting keyword alpha_{i} " + ("y" * 180))

    cm = ContextManager(
        ContextConfig(
            reserve_output_tokens=256,
            recent_messages_keep=4,
            enable_auto_summary=True,
            summary_trigger_ratio=0.4,
            fts_retrieval_limit=3,
        ),
        db,
    )
    res = await cm.build_prompt_messages(
        conversation_id=cid,
        base_system_prompt="System base.",
        user_text="What was alpha_2 and what does the VRAM budget say?",
        context_limit=1200,
        max_output_tokens=256,
        vision_supported=False,
    )
    assert res.summary_used is True
    assert res.rag_chunks_used >= 1
    assert res.dropped_message_count > 0
    # Complete history remains in SQLite
    assert len(db.get_messages(cid)) == 28
    assert db.get_latest_summary(cid) is not None
