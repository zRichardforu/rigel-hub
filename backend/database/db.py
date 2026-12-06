"""SQLite3 persistence manager with WAL mode, FTS5 search, export, backup, and restore."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from backend.inference.reasoning import separate_reasoning_text
from .migrations import CURRENT_SCHEMA_VERSION, run_migrations


def _sanitize_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-zА-Яа-яЁё0-9_]+", query)
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"' for tok in tokens[:12])


class Database:
    """Thread-safe SQLite3 persistence layer."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        with self.connect() as conn:
            self.schema_version = run_migrations(conn)
        # Ensure interrupted streaming rows from any unclean shutdown never stay labelled 'streaming'
        with self.connect(write=True) as conn:
            conn.execute(
                "UPDATE messages SET status='cancelled' WHERE status='streaming'"
            )
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write:
            self._write_lock.acquire()
        conn = sqlite3.connect(self.db_path, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
            if write:
                conn.commit()
        except Exception:
            if write:
                conn.rollback()
            raise
        finally:
            conn.close()
            if write:
                self._write_lock.release()

    # ── Conversations & Messages ──────────────────────────────────────

    def list_conversations(self, search: str = "") -> list[dict[str, Any]]:
        with self.connect() as conn:
            if search.strip():
                like = f"%{search.strip()}%"
                rows = conn.execute(
                    """
                    SELECT DISTINCT c.*
                    FROM conversations c
                    LEFT JOIN messages m ON m.conversation_id = c.id
                    WHERE c.title LIKE ? OR m.content LIKE ?
                    ORDER BY c.updated_at DESC, c.id DESC
                    """,
                    (like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM conversations ORDER BY updated_at DESC, id DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def create_conversation(
        self,
        title: str = "New chat",
        system_prompt: str = "",
        auto_summarize: bool = True,
        model_id: str = "",
        reasoning_mode: str = "auto",
    ) -> dict[str, Any]:
        now = time.time()
        rmode = reasoning_mode if reasoning_mode in ("instant", "auto", "thinking", "deep_thinking") else "auto"
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO conversations(title, system_prompt, auto_summarize, model_id, reasoning_mode, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (title, system_prompt, int(auto_summarize), model_id, rmode, now, now),
            )
            row = conn.execute(
                "SELECT * FROM conversations WHERE id=?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def get_conversation(self, cid: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            return dict(row) if row else None

    def update_conversation(self, cid: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {"title", "system_prompt", "auto_summarize", "model_id", "reasoning_mode"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if "reasoning_mode" in updates and updates["reasoning_mode"] not in ("instant", "auto", "thinking", "deep_thinking"):
            del updates["reasoning_mode"]
        if not updates:
            return self.get_conversation(cid)
        if "auto_summarize" in updates:
            updates["auto_summarize"] = int(bool(updates["auto_summarize"]))
        updates["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in updates)
        vals = list(updates.values()) + [cid]
        with self.connect(write=True) as conn:
            conn.execute(f"UPDATE conversations SET {cols} WHERE id=?", vals)
            row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            return dict(row) if row else None

    def delete_conversation_with_files(self, cid: int) -> tuple[bool, list[str]]:
        """Delete a conversation and return stored artifact/attachment paths for disk cleanup."""
        with self.connect(write=True) as conn:
            paths = [
                str(r["storage_path"])
                for r in conn.execute(
                    "SELECT storage_path FROM artifacts WHERE conversation_id=?", (cid,)
                ).fetchall()
                if r["storage_path"]
            ]
            paths.extend(
                str(r["storage_path"])
                for r in conn.execute(
                    "SELECT storage_path FROM attachments WHERE conversation_id=?", (cid,)
                ).fetchall()
                if r["storage_path"]
            )
            cur = conn.execute("DELETE FROM conversations WHERE id=?", (cid,))
            return cur.rowcount > 0, paths

    def delete_conversation(self, cid: int) -> bool:
        deleted, _ = self.delete_conversation_with_files(cid)
        return deleted

    def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        *,
        reasoning_content: str = "",
        model_id: str = "",
        status: str = "completed",
        token_count: int = 0,
        parent_id: int | None = None,
    ) -> int:
        now = time.time()
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO messages(
                    conversation_id, parent_id, role, content, reasoning_content,
                    model_id, status, token_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    parent_id,
                    role,
                    content,
                    reasoning_content,
                    model_id,
                    status,
                    token_count,
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at=? WHERE id=?",
                (now, conversation_id),
            )
            return int(cur.lastrowid)

    def update_message(
        self,
        message_id: int,
        *,
        content: str | None = None,
        reasoning_content: str | None = None,
        status: str | None = None,
        token_count: int | None = None,
        reasoning_duration_ms: float | None = None,
        reasoning_tokens: int | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        ttft_ms: float | None = None,
        gen_tps: float | None = None,
        prompt_tps: float | None = None,
        orchestration_meta: dict[str, Any] | None = None,
    ) -> None:
        fields: dict[str, Any] = {}
        for k, v in (
            ("content", content),
            ("reasoning_content", reasoning_content),
            ("status", status),
            ("token_count", token_count),
            ("reasoning_duration_ms", reasoning_duration_ms),
            ("reasoning_tokens", reasoning_tokens),
            ("prompt_tokens", prompt_tokens),
            ("completion_tokens", completion_tokens),
            ("ttft_ms", ttft_ms),
            ("gen_tps", gen_tps),
            ("prompt_tps", prompt_tps),
            (
                "orchestration_meta_json",
                json.dumps(orchestration_meta, ensure_ascii=False)
                if orchestration_meta is not None
                else None,
            ),
        ):
            if v is not None:
                fields[k] = v
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [message_id]
        with self.connect(write=True) as conn:
            conn.execute(f"UPDATE messages SET {cols} WHERE id=?", vals)
            conn.execute(
                """
                UPDATE conversations SET updated_at=?
                WHERE id=(SELECT conversation_id FROM messages WHERE id=?)
                """,
                (time.time(), message_id),
            )

    def get_message(self, message_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
            return dict(row) if row else None

    def get_messages(self, conversation_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_messages_from(self, conversation_id: int, from_message_id: int) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM messages WHERE conversation_id=? AND id>=?",
                (conversation_id, from_message_id),
            )
            conn.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=? AND up_to_message_id>=?",
                (conversation_id, from_message_id),
            )
            return cur.rowcount

    def delete_messages_after(self, conversation_id: int, after_message_id: int) -> tuple[int, list[str]]:
        """Delete messages strictly after `after_message_id` and return orphaned disk paths."""
        with self.connect(write=True) as conn:
            paths = [
                str(r["storage_path"])
                for r in conn.execute(
                    "SELECT storage_path FROM artifacts WHERE conversation_id=? AND message_id>?",
                    (conversation_id, after_message_id),
                ).fetchall()
                if r["storage_path"]
            ]
            paths.extend(
                str(r["storage_path"])
                for r in conn.execute(
                    "SELECT storage_path FROM attachments WHERE conversation_id=? AND message_id>?",
                    (conversation_id, after_message_id),
                ).fetchall()
                if r["storage_path"]
            )
            cur = conn.execute(
                "DELETE FROM messages WHERE conversation_id=? AND id>?",
                (conversation_id, after_message_id),
            )
            conn.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=? AND up_to_message_id>=?",
                (conversation_id, after_message_id),
            )
            return cur.rowcount, paths

    def delete_messages_from_with_files(self, conversation_id: int, from_message_id: int) -> tuple[int, list[str]]:
        """Delete messages from `from_message_id` onwards and return orphaned disk paths."""
        with self.connect(write=True) as conn:
            paths = [
                str(r["storage_path"])
                for r in conn.execute(
                    "SELECT storage_path FROM artifacts WHERE conversation_id=? AND message_id>=?",
                    (conversation_id, from_message_id),
                ).fetchall()
                if r["storage_path"]
            ]
            paths.extend(
                str(r["storage_path"])
                for r in conn.execute(
                    "SELECT storage_path FROM attachments WHERE conversation_id=? AND message_id>=?",
                    (conversation_id, from_message_id),
                ).fetchall()
                if r["storage_path"]
            )
            cur = conn.execute(
                "DELETE FROM messages WHERE conversation_id=? AND id>=?",
                (conversation_id, from_message_id),
            )
            conn.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=? AND up_to_message_id>=?",
                (conversation_id, from_message_id),
            )
            return cur.rowcount, paths

    def get_conversation_artifacts(self, conversation_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, conversation_id, message_id, tool_call_id, kind, filename, mime_type, width, height, byte_size, sha256, storage_path, created_at
                FROM artifacts WHERE conversation_id=? ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()
            return [
                {
                    **dict(r),
                    "url": f"/api/artifacts/{r['id']}",
                    "download_url": f"/api/artifacts/{r['id']}?download=1",
                }
                for r in rows
            ]

    # ── Summaries & FTS5 Retrieval ────────────────────────────────────

    def get_latest_summary(self, conversation_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM conversation_summaries
                WHERE conversation_id=?
                ORDER BY id DESC LIMIT 1
                """,
                (conversation_id,),
            ).fetchone()
            return dict(row) if row else None

    def save_summary(
        self, conversation_id: int, up_to_message_id: int, summary_text: str, token_count: int
    ) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO conversation_summaries(
                    conversation_id, up_to_message_id, summary_text, token_count, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (conversation_id, up_to_message_id, summary_text, token_count, time.time()),
            )
            return int(cur.lastrowid)

    def clear_summaries(self, conversation_id: int) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=?",
                (conversation_id,),
            )

    def search_conversation_fts(
        self,
        conversation_id: int,
        query: str,
        *,
        exclude_ids: set[int] | None = None,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        fts_q = _sanitize_fts_query(query)
        if not fts_q or limit <= 0:
            return []
        exclude_ids = exclude_ids or set()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT m.id, m.role, m.content, m.created_at, bm25(messages_fts) AS rank
                FROM messages_fts
                JOIN messages m ON m.id = messages_fts.message_id
                WHERE messages_fts MATCH ? AND messages_fts.conversation_id = ?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_q, conversation_id, limit + len(exclude_ids)),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                if r["id"] in exclude_ids:
                    continue
                out.append(dict(r))
                if len(out) >= limit:
                    break
            return out

    # ── Attachments & Document RAG ────────────────────────────────────

    def add_attachment(
        self,
        *,
        conversation_id: int,
        message_id: int | None,
        kind: str,
        filename: str,
        mime_type: str,
        byte_size: int,
        sha256: str,
        storage_path: str,
        extracted_text: str = "",
        meta: dict[str, Any] | None = None,
    ) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO attachments(
                    conversation_id, message_id, kind, filename, mime_type,
                    byte_size, sha256, storage_path, extracted_text, meta_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    message_id,
                    kind,
                    filename,
                    mime_type,
                    byte_size,
                    sha256,
                    storage_path,
                    extracted_text,
                    json.dumps(meta or {}),
                    time.time(),
                ),
            )
            return int(cur.lastrowid)

    def link_attachments_to_message(self, attachment_ids: list[int], message_id: int) -> None:
        if not attachment_ids:
            return
        placeholders = ",".join("?" for _ in attachment_ids)
        with self.connect(write=True) as conn:
            conn.execute(
                f"UPDATE attachments SET message_id=? WHERE id IN ({placeholders})",
                [message_id, *attachment_ids],
            )

    def get_attachment(self, attachment_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
            return dict(row) if row else None

    def get_conversation_attachments(
        self, conversation_id: int, kind: str | None = None
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM attachments WHERE conversation_id=? AND kind=? ORDER BY id ASC",
                    (conversation_id, kind),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM attachments WHERE conversation_id=? ORDER BY id ASC",
                    (conversation_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    def add_document_chunks(
        self, attachment_id: int, conversation_id: int, chunks: list[tuple[str, int]]
    ) -> None:
        if not chunks:
            return
        with self.connect(write=True) as conn:
            for idx, (text, tok) in enumerate(chunks):
                conn.execute(
                    """
                    INSERT INTO document_chunks(attachment_id, conversation_id, chunk_index, content, token_count)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (attachment_id, conversation_id, idx, text, tok),
                )

    def search_document_chunks(
        self, conversation_id: int, query: str, limit: int = 4
    ) -> list[dict[str, Any]]:
        fts_q = _sanitize_fts_query(query)
        with self.connect() as conn:
            if fts_q:
                rows = conn.execute(
                    """
                    SELECT dc.id, dc.attachment_id, dc.chunk_index, dc.content, a.filename
                    FROM document_chunks_fts
                    JOIN document_chunks dc ON dc.id = document_chunks_fts.chunk_id
                    JOIN attachments a ON a.id = dc.attachment_id
                    WHERE document_chunks_fts MATCH ? AND document_chunks_fts.conversation_id = ?
                    ORDER BY bm25(document_chunks_fts) ASC
                    LIMIT ?
                    """,
                    (fts_q, conversation_id, limit),
                ).fetchall()
                if rows:
                    return [dict(r) for r in rows]
            rows = conn.execute(
                """
                SELECT dc.id, dc.attachment_id, dc.chunk_index, dc.content, a.filename
                FROM document_chunks dc
                JOIN attachments a ON a.id = dc.attachment_id
                WHERE dc.conversation_id = ?
                ORDER BY dc.id DESC LIMIT ?
                """,
                (conversation_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Search, Sources, Tools, Artifacts ─────────────────────────────

    def log_search_query(
        self,
        *,
        conversation_id: int | None,
        message_id: int | None,
        engine_scope: str,
        query: str,
        category: str,
        language: str,
        time_range: str,
        result_count: int,
        status: str,
        latency_ms: float | None,
    ) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO search_queries(
                    conversation_id, message_id, engine_scope, query, category,
                    language, time_range, result_count, status, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    message_id,
                    engine_scope,
                    query,
                    category,
                    language,
                    time_range,
                    result_count,
                    status,
                    latency_ms,
                    time.time(),
                ),
            )
            return int(cur.lastrowid)

    def add_source(
        self,
        *,
        search_query_id: int | None,
        conversation_id: int | None,
        message_id: int | None,
        url: str,
        title: str = "",
        snippet: str = "",
        published_at: str = "",
        extracted_text: str = "",
        content_type: str = "",
        status: str = "listed",
    ) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO sources(
                    search_query_id, conversation_id, message_id, url, title,
                    snippet, published_at, extracted_text, content_type, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    search_query_id,
                    conversation_id,
                    message_id,
                    url,
                    title,
                    snippet,
                    published_at,
                    extracted_text,
                    content_type,
                    status,
                    time.time(),
                ),
            )
            return int(cur.lastrowid)

    def record_tool_call(
        self,
        *,
        conversation_id: int,
        message_id: int | None,
        call_uid: str,
        tool_name: str,
        arguments: dict[str, Any],
        approval_status: str = "auto",
        status: str = "running",
    ) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO tool_calls(
                    conversation_id, message_id, call_uid, tool_name,
                    arguments_json, approval_status, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    message_id,
                    call_uid,
                    tool_name,
                    json.dumps(arguments),
                    approval_status,
                    status,
                    time.time(),
                ),
            )
            return int(cur.lastrowid)

    def complete_tool_call(
        self,
        *,
        tool_call_id: int,
        conversation_id: int,
        output_text: str,
        is_error: bool,
        duration_ms: float,
        status: str = "completed",
        meta: dict[str, Any] | None = None,
    ) -> int:
        with self.connect(write=True) as conn:
            conn.execute(
                "UPDATE tool_calls SET status=?, duration_ms=? WHERE id=?",
                (status, duration_ms, tool_call_id),
            )
            cur = conn.execute(
                """
                INSERT INTO tool_results(
                    tool_call_id, conversation_id, output_text, is_error, meta_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    tool_call_id,
                    conversation_id,
                    output_text,
                    int(is_error),
                    json.dumps(meta or {}),
                    time.time(),
                ),
            )
            return int(cur.lastrowid)

    def add_artifact(
        self,
        *,
        conversation_id: int,
        message_id: int | None,
        tool_call_id: int | None,
        kind: str,
        filename: str,
        mime_type: str,
        width: int | None,
        height: int | None,
        byte_size: int,
        sha256: str,
        storage_path: str,
    ) -> int:
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO artifacts(
                    conversation_id, message_id, tool_call_id, kind, filename,
                    mime_type, width, height, byte_size, sha256, storage_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    message_id,
                    tool_call_id,
                    kind,
                    filename,
                    mime_type,
                    width,
                    height,
                    byte_size,
                    sha256,
                    storage_path,
                    time.time(),
                ),
            )
            return int(cur.lastrowid)

    def get_artifact(self, artifact_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
            return dict(row) if row else None

    def link_artifact_tool_call(self, artifact_id: int, tool_call_id: int) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                "UPDATE artifacts SET tool_call_id=? WHERE id=?",
                (tool_call_id, artifact_id),
            )

    def get_conversation_details(self, conversation_id: int) -> dict[str, Any] | None:
        conv = self.get_conversation(conversation_id)
        if not conv:
            return None
        from backend.context.sanitizer import classify_legacy_message

        with self.connect() as conn:
            messages = []
            for r in conn.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall():
                d = dict(r)
                if d.get("role") == "assistant":
                    mal = classify_legacy_message(d)
                    d["is_malformed"] = mal["is_malformed"]
                    d["malformed_reason"] = mal["reason"]
                    # Lazily separate unsplit legacy reasoning tags without altering stored rows on disk
                    if not d.get("reasoning_content") and not mal["is_malformed"]:
                        sep_r, sep_c = separate_reasoning_text(str(d.get("content") or ""))
                        if sep_r:
                            d["reasoning_content"] = sep_r
                            d["content"] = sep_c
                else:
                    d["is_malformed"] = False
                    d["malformed_reason"] = ""
                messages.append(d)
            attachments = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, conversation_id, message_id, kind, filename, mime_type, byte_size, sha256, meta_json, created_at
                    FROM attachments WHERE conversation_id=? ORDER BY id ASC
                    """,
                    (conversation_id,),
                ).fetchall()
            ]
            artifacts = [
                {
                    **dict(r),
                    "url": f"/api/artifacts/{r['id']}",
                    "download_url": f"/api/artifacts/{r['id']}?download=1",
                }
                for r in conn.execute(
                    """
                    SELECT id, conversation_id, message_id, tool_call_id, kind, filename, mime_type, width, height, byte_size, sha256, created_at
                    FROM artifacts WHERE conversation_id=? ORDER BY id ASC
                    """,
                    (conversation_id,),
                ).fetchall()
            ]
            sources = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, search_query_id, message_id, url, title, snippet, published_at, content_type, status, created_at
                    FROM sources WHERE conversation_id=? ORDER BY id ASC
                    """,
                    (conversation_id,),
                ).fetchall()
            ]
            tools = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT tc.*, tr.output_text, tr.is_error, tr.meta_json
                    FROM tool_calls tc
                    LEFT JOIN tool_results tr ON tr.tool_call_id = tc.id
                    WHERE tc.conversation_id=? ORDER BY tc.id ASC
                    """,
                    (conversation_id,),
                ).fetchall()
            ]
            summary = self.get_latest_summary(conversation_id)
        return {
            "conversation": conv,
            "messages": messages,
            "attachments": attachments,
            "artifacts": artifacts,
            "sources": sources,
            "tool_calls": tools,
            "summary": summary,
        }

    # ── Profiles, Preferences, Sessions, Audit, Search History ────────

    def get_model_profiles(self) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT model_id, profile_json FROM model_profiles").fetchall()
            return {r["model_id"]: json.loads(r["profile_json"]) for r in rows}

    def save_model_profile(self, model_id: str, profile: dict[str, Any]) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO model_profiles(model_id, profile_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(model_id) DO UPDATE SET
                    profile_json=excluded.profile_json,
                    updated_at=excluded.updated_at
                """,
                (model_id, json.dumps(profile), time.time()),
            )

    def get_preferences(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM user_preferences").fetchall()
            return {r["key"]: json.loads(r["value_json"]) for r in rows}

    def set_preference(self, key: str, value: Any) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO user_preferences(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_at=excluded.updated_at
                """,
                (key, json.dumps(value), time.time()),
            )

    # ── Persistent User-Controlled Memories ───────────────────────────

    def list_memories(self, *, only_enabled: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            q = "SELECT * FROM persistent_memories"
            if only_enabled:
                q += " WHERE enabled=1"
            q += " ORDER BY updated_at DESC, id DESC"
            return [dict(r) for r in conn.execute(q).fetchall()]

    def add_memory(self, content: str, *, fact_key: str = "", category: str = "general", enabled: bool = True, owner: str = "", source_conversation: int | None = None) -> dict[str, Any]:
        now = time.time()
        with self.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO persistent_memories(fact_key, content, category, enabled, created_at, updated_at, owner, source_conversation)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (fact_key.strip()[:80], content.strip()[:2000], category.strip()[:40], int(enabled), now, now, owner, source_conversation),
            )
            row = conn.execute("SELECT * FROM persistent_memories WHERE id=?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_memory(
        self,
        memory_id: int,
        *,
        content: str | None = None,
        fact_key: str | None = None,
        category: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any] | None:
        fields: dict[str, Any] = {}
        if content is not None:
            fields["content"] = content.strip()[:2000]
        if fact_key is not None:
            fields["fact_key"] = fact_key.strip()[:80]
        if category is not None:
            fields["category"] = category.strip()[:40]
        if enabled is not None:
            fields["enabled"] = int(bool(enabled))
        if not fields:
            with self.connect() as conn:
                r = conn.execute("SELECT * FROM persistent_memories WHERE id=?", (memory_id,)).fetchone()
                return dict(r) if r else None
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.connect(write=True) as conn:
            conn.execute(f"UPDATE persistent_memories SET {cols} WHERE id=?", list(fields.values()) + [memory_id])
            row = conn.execute("SELECT * FROM persistent_memories WHERE id=?", (memory_id,)).fetchone()
            return dict(row) if row else None

    def delete_memory(self, memory_id: int) -> bool:
        with self.connect(write=True) as conn:
            cur = conn.execute("DELETE FROM persistent_memories WHERE id=?", (memory_id,))
            return cur.rowcount > 0

    def search_memories(self, query: str, *, limit: int = 3) -> list[dict[str, Any]]:
        fts_q = _sanitize_fts_query(query)
        if not fts_q or limit <= 0:
            return []
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT pm.*, bm25(memories_fts) AS rank
                FROM memories_fts
                JOIN persistent_memories pm ON pm.id = memories_fts.memory_id
                WHERE memories_fts MATCH ? AND pm.enabled = 1
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_q, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_personal_search(self, query: str, category: str, language: str, time_range: str) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO personal_search_history(query, category, language, time_range, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (query, category, language, time_range, time.time()),
            )

    def list_personal_search_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM personal_search_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def create_session(
        self, token_hash: str, username: str, csrf_token: str, expires_at: int, user_agent: str = ""
    ) -> None:
        now = time.time()
        with self.connect(write=True) as conn:
            conn.execute("DELETE FROM auth_sessions WHERE expires_at < ?", (now,))
            conn.execute(
                """
                INSERT INTO auth_sessions(token_hash, username, csrf_token, created_at, expires_at, last_seen_at, user_agent)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (token_hash, username, csrf_token, now, float(expires_at), now, user_agent[:256]),
            )

    def get_session(self, token_hash: str) -> dict[str, Any] | None:
        now = time.time()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM auth_sessions WHERE token_hash=? AND expires_at >= ?",
                (token_hash, now),
            ).fetchone()
            return dict(row) if row else None

    def delete_session(self, token_hash: str) -> None:
        with self.connect(write=True) as conn:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash=?", (token_hash,))

    def clear_all_sessions(self) -> None:
        with self.connect(write=True) as conn:
            conn.execute("DELETE FROM auth_sessions")

    def log_audit(self, event_type: str, actor: str = "", detail: dict[str, Any] | None = None) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                "INSERT INTO audit_logs(event_type, actor, detail_json, created_at) VALUES (?, ?, ?, ?)",
                (event_type, actor, json.dumps(detail or {}), time.time()),
            )

    def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Export, Backup, Restore ───────────────────────────────────────

    def export_conversation_json(self, conversation_id: int) -> str | None:
        details = self.get_conversation_details(conversation_id)
        if not details:
            return None
        return json.dumps(details, indent=2, ensure_ascii=False)

    def export_conversation_markdown(self, conversation_id: int) -> str | None:
        details = self.get_conversation_details(conversation_id)
        if not details:
            return None
        conv = details["conversation"]
        lines = [f"# {conv['title']}", ""]
        if conv.get("system_prompt"):
            lines.extend(["**System prompt:**", "", f"> {conv['system_prompt']}", ""])

        att_by_msg: dict[int | None, list[dict[str, Any]]] = {}
        for att in details.get("attachments") or []:
            att_by_msg.setdefault(att.get("message_id"), []).append(att)

        art_by_msg: dict[int | None, list[dict[str, Any]]] = {}
        for art in details.get("artifacts") or []:
            art_by_msg.setdefault(art.get("message_id"), []).append(art)

        tools_by_msg: dict[int | None, list[dict[str, Any]]] = {}
        for tc in details.get("tool_calls") or []:
            tools_by_msg.setdefault(tc.get("message_id"), []).append(tc)

        for msg in details["messages"]:
            mid = msg["id"]
            role = msg["role"].capitalize()
            meta_suffix = f" ({msg['status']})" if msg["status"] != "completed" else ""
            lines.append(f"## {role}{meta_suffix}")

            msg_atts = att_by_msg.get(mid, [])
            if msg_atts:
                lines.append("")
                lines.append("**Attachments:**")
                for a in msg_atts:
                    lines.append(
                        f"- `{a['filename']}` ({a.get('kind', 'file')}, `{a.get('mime_type', '')}`, {a.get('byte_size', 0)} bytes)"
                    )

            if msg.get("reasoning_content"):
                lines.extend(["", "<details><summary>Reasoning</summary>", "", msg["reasoning_content"], "", "</details>"])

            msg_tools = tools_by_msg.get(mid, [])
            if msg_tools:
                lines.append("")
                lines.append("**Tool Executions:**")
                for tc in msg_tools:
                    dur = f"{tc['duration_ms']:.1f} ms" if tc.get("duration_ms") is not None else "n/a"
                    args_str = str(tc.get("arguments_json") or "{}")
                    if len(args_str) > 200:
                        args_str = args_str[:197] + "..."
                    out_str = " ".join(str(tc.get("output_text") or "").split())
                    if len(out_str) > 200:
                        out_str = out_str[:197] + "..."
                    err_tag = " [error]" if tc.get("is_error") else ""
                    lines.append(
                        f"- `{tc['tool_name']}` ({tc.get('status', 'completed')}{err_tag}, {dur}) args=`{args_str}`"
                        + (f" -> `{out_str}`" if out_str else "")
                    )

            lines.extend(["", msg["content"], ""])

            msg_arts = art_by_msg.get(mid, [])
            if msg_arts:
                lines.append("**Artifacts:**")
                for a in msg_arts:
                    lines.append(
                        f"- [{a['filename']}]({a.get('download_url') or a.get('url')}) "
                        f"(`{a.get('mime_type', '')}`, {a.get('byte_size', 0)} bytes, id={a['id']})"
                    )
                lines.append("")

        unlinked_arts = art_by_msg.get(None, [])
        if unlinked_arts:
            lines.append("## Additional Artifacts")
            for a in unlinked_arts:
                lines.append(
                    f"- [{a['filename']}]({a.get('download_url') or a.get('url')}) "
                    f"(`{a.get('mime_type', '')}`, {a.get('byte_size', 0)} bytes, id={a['id']})"
                )
            lines.append("")

        if details["sources"]:
            lines.append("## Sources")
            for src in details["sources"]:
                lines.append(f"- [{src.get('title') or src['url']}]({src['url']})")
            lines.append("")
        return "\n".join(lines)

    def backup_to(self, destination: Path) -> Path:
        destination = destination.resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as src:
            dst = sqlite3.connect(destination)
            try:
                src.backup(dst)
            finally:
                dst.close()
        try:
            os.chmod(destination, 0o600)
        except OSError:
            pass
        return destination

    def restore_from(self, backup_file: Path) -> int:
        backup_file = backup_file.resolve()
        if not backup_file.is_file():
            raise FileNotFoundError(f"Backup file not found: {backup_file}")
        probe = sqlite3.connect(backup_file)
        try:
            chk = probe.execute("PRAGMA integrity_check;").fetchone()
            if not chk or chk[0] != "ok":
                raise ValueError("Backup SQLite integrity check failed")
            has_convs = probe.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversations'"
            ).fetchone()
            if not has_convs:
                raise ValueError("Backup file is missing Rigel Hub schema")
        finally:
            probe.close()

        with self._write_lock:
            dst = sqlite3.connect(self.db_path)
            src = sqlite3.connect(backup_file)
            try:
                src.backup(dst)
                self.schema_version = run_migrations(dst)
            finally:
                src.close()
                dst.close()
        return CURRENT_SCHEMA_VERSION
