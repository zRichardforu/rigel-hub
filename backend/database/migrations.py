"""Versioned SQLite schema migrations including FTS5 indexes."""

from __future__ import annotations

import sqlite3
from typing import Callable


def _migrate_v1(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT 'New chat',
            system_prompt TEXT NOT NULL DEFAULT '',
            auto_summarize INTEGER NOT NULL DEFAULT 1,
            model_id TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (unixepoch('now')),
            updated_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            parent_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
            role TEXT NOT NULL CHECK(role IN ('system', 'user', 'assistant', 'tool')),
            content TEXT NOT NULL DEFAULT '',
            reasoning_content TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'completed' CHECK(status IN ('completed', 'streaming', 'cancelled', 'error')),
            token_count INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            ttft_ms REAL,
            gen_tps REAL,
            prompt_tps REAL,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_messages_conv_id ON messages(conversation_id, id);

        CREATE TABLE IF NOT EXISTS conversation_summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            up_to_message_id INTEGER NOT NULL,
            summary_text TEXT NOT NULL,
            token_count INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_summaries_conv ON conversation_summaries(conversation_id, id DESC);

        CREATE TABLE IF NOT EXISTS attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('image', 'document')),
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            extracted_text TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_attachments_conv ON attachments(conversation_id, message_id);

        CREATE TABLE IF NOT EXISTS document_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attachment_id INTEGER NOT NULL REFERENCES attachments(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            token_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_doc_chunks_conv ON document_chunks(conversation_id, attachment_id);

        CREATE TABLE IF NOT EXISTS search_queries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
            message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            engine_scope TEXT NOT NULL DEFAULT 'agent' CHECK(engine_scope IN ('agent', 'personal')),
            query TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            language TEXT NOT NULL DEFAULT 'all',
            time_range TEXT NOT NULL DEFAULT '',
            result_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'ok',
            latency_ms REAL,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_search_queries_conv ON search_queries(conversation_id, message_id);

        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            search_query_id INTEGER REFERENCES search_queries(id) ON DELETE CASCADE,
            conversation_id INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
            message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            snippet TEXT NOT NULL DEFAULT '',
            published_at TEXT NOT NULL DEFAULT '',
            extracted_text TEXT NOT NULL DEFAULT '',
            content_type TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'listed',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_sources_conv ON sources(conversation_id, message_id);

        CREATE TABLE IF NOT EXISTS tool_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            call_uid TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            arguments_json TEXT NOT NULL DEFAULT '{}',
            approval_status TEXT NOT NULL DEFAULT 'auto' CHECK(approval_status IN ('auto', 'approved', 'rejected', 'pending')),
            status TEXT NOT NULL DEFAULT 'completed' CHECK(status IN ('pending', 'running', 'completed', 'error', 'cancelled')),
            duration_ms REAL,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_tool_calls_conv ON tool_calls(conversation_id, message_id);

        CREATE TABLE IF NOT EXISTS tool_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tool_call_id INTEGER NOT NULL REFERENCES tool_calls(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            output_text TEXT NOT NULL DEFAULT '',
            is_error INTEGER NOT NULL DEFAULT 0,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_tool_results_call ON tool_results(tool_call_id);

        CREATE TABLE IF NOT EXISTS artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            tool_call_id INTEGER REFERENCES tool_calls(id) ON DELETE SET NULL,
            kind TEXT NOT NULL DEFAULT 'plot_png' CHECK(kind IN ('plot_png', 'file')),
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            width INTEGER,
            height INTEGER,
            byte_size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_artifacts_conv ON artifacts(conversation_id, message_id);

        CREATE TABLE IF NOT EXISTS model_profiles (
            model_id TEXT PRIMARY KEY,
            profile_json TEXT NOT NULL DEFAULT '{}',
            updated_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );

        CREATE TABLE IF NOT EXISTS user_preferences (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );

        CREATE TABLE IF NOT EXISTS personal_search_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            query TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            language TEXT NOT NULL DEFAULT 'all',
            time_range TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );

        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            csrf_token TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            last_seen_at REAL NOT NULL,
            user_agent TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT '',
            detail_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
        """
    )


def _migrate_v2(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            conversation_id UNINDEXED,
            message_id UNINDEXED,
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS trg_messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content, conversation_id, message_id)
            VALUES (new.id, new.content, new.conversation_id, new.id);
        END;

        CREATE TRIGGER IF NOT EXISTS trg_messages_ad AFTER DELETE ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_messages_au AFTER UPDATE OF content ON messages BEGIN
            DELETE FROM messages_fts WHERE rowid = old.id;
            INSERT INTO messages_fts(rowid, content, conversation_id, message_id)
            VALUES (new.id, new.content, new.conversation_id, new.id);
        END;

        CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks_fts USING fts5(
            content,
            conversation_id UNINDEXED,
            attachment_id UNINDEXED,
            chunk_id UNINDEXED,
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS trg_doc_chunks_ai AFTER INSERT ON document_chunks BEGIN
            INSERT INTO document_chunks_fts(rowid, content, conversation_id, attachment_id, chunk_id)
            VALUES (new.id, new.content, new.conversation_id, new.attachment_id, new.id);
        END;

        CREATE TRIGGER IF NOT EXISTS trg_doc_chunks_ad AFTER DELETE ON document_chunks BEGIN
            DELETE FROM document_chunks_fts WHERE rowid = old.id;
        END;
        """
    )


def _migrate_v3(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if "orchestration_meta_json" not in cols:
        conn.execute(
            "ALTER TABLE messages ADD COLUMN orchestration_meta_json TEXT NOT NULL DEFAULT '{}'"
        )
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS persistent_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fact_key TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL DEFAULT (unixepoch('now')),
            updated_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            content,
            memory_id UNINDEXED,
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS trg_memories_ai AFTER INSERT ON persistent_memories BEGIN
            INSERT INTO memories_fts(rowid, content, memory_id)
            VALUES (new.id, new.content, new.id);
        END;

        CREATE TRIGGER IF NOT EXISTS trg_memories_ad AFTER DELETE ON persistent_memories BEGIN
            DELETE FROM memories_fts WHERE rowid = old.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_memories_au AFTER UPDATE OF content ON persistent_memories BEGIN
            DELETE FROM memories_fts WHERE rowid = old.id;
            INSERT INTO memories_fts(rowid, content, memory_id)
            VALUES (new.id, new.content, new.id);
        END;
        """
    )


def _rebuild_attachments_table(conn: sqlite3.Connection, allowed_kinds_sql: str) -> None:
    """Rebuild attachments table with updated CHECK constraint while preserving rows and IDs."""
    fk_prev = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.executescript(
        f"""
        CREATE TABLE attachments_rebuild (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ({allowed_kinds_sql})),
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            extracted_text TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{{}}',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        INSERT INTO attachments_rebuild(
            id, conversation_id, message_id, kind, filename, mime_type,
            byte_size, sha256, storage_path, extracted_text, meta_json, created_at
        )
        SELECT
            id, conversation_id, message_id, kind, filename, mime_type,
            byte_size, sha256, storage_path, extracted_text, meta_json, created_at
        FROM attachments;
        DROP TABLE attachments;
        ALTER TABLE attachments_rebuild RENAME TO attachments;
        CREATE INDEX IF NOT EXISTS idx_attachments_conv ON attachments(conversation_id, message_id);
        """
    )
    conn.execute(f"PRAGMA foreign_keys={1 if fk_prev else 0}")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    conv_cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
    if "reasoning_mode" not in conv_cols:
        conn.execute(
            "ALTER TABLE conversations ADD COLUMN reasoning_mode TEXT NOT NULL DEFAULT 'auto'"
        )
    msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if "reasoning_duration_ms" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN reasoning_duration_ms REAL")
    if "reasoning_tokens" not in msg_cols:
        conn.execute(
            "ALTER TABLE messages ADD COLUMN reasoning_tokens INTEGER NOT NULL DEFAULT 0"
        )

    # Rebuild attachments table cleanly to permit kind='audio' while preserving all existing rows & IDs.
    tbl_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='attachments'"
    ).fetchone()
    tbl_sql = str(tbl_sql_row[0]) if tbl_sql_row and tbl_sql_row[0] else ""
    if "'audio'" not in tbl_sql:
        _rebuild_attachments_table(conn, "'image', 'document', 'audio'")


def _migrate_v5(conn: sqlite3.Connection) -> None:
    tbl_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='attachments'"
    ).fetchone()
    tbl_sql = str(tbl_sql_row[0]) if tbl_sql_row and tbl_sql_row[0] else ""
    if "'archive'" not in tbl_sql or "'video'" not in tbl_sql:
        _rebuild_attachments_table(conn, "'image', 'document', 'audio', 'archive', 'video'")


def _migrate_v6(conn: sqlite3.Connection) -> None:
    """Create persistent Rigel Work tables for projects, jobs, sequenced events, checkpoints, logs, and artifacts."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS work_projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT NOT NULL,
            root_path TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (unixepoch('now')),
            updated_at REAL NOT NULL DEFAULT (unixepoch('now')),
            last_opened_at REAL,
            active_job_id TEXT,
            meta_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_work_projects_updated ON work_projects(updated_at DESC);

        CREATE TABLE IF NOT EXISTS work_jobs (
            id TEXT PRIMARY KEY,
            project_id TEXT REFERENCES work_projects(id) ON DELETE SET NULL,
            goal TEXT NOT NULL,
            status TEXT NOT NULL,
            model_id TEXT NOT NULL,
            thinking_effort TEXT NOT NULL DEFAULT 'medium',
            budget_json TEXT NOT NULL DEFAULT '{}',
            attachments_json TEXT NOT NULL DEFAULT '[]',
            state_json TEXT NOT NULL DEFAULT '{}',
            result_summary TEXT NOT NULL DEFAULT '',
            error_text TEXT NOT NULL DEFAULT '',
            last_seq INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL DEFAULT (unixepoch('now')),
            updated_at REAL NOT NULL DEFAULT (unixepoch('now')),
            started_at REAL,
            finished_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_work_jobs_status ON work_jobs(status, created_at ASC);
        CREATE INDEX IF NOT EXISTS idx_work_jobs_project ON work_jobs(project_id, created_at DESC);

        CREATE TABLE IF NOT EXISTS work_job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL REFERENCES work_jobs(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL DEFAULT (unixepoch('now')),
            UNIQUE(job_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_work_job_events_job_seq ON work_job_events(job_id, seq ASC);

        CREATE TABLE IF NOT EXISTS work_checkpoints (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES work_projects(id) ON DELETE CASCADE,
            job_id TEXT REFERENCES work_jobs(id) ON DELETE SET NULL,
            label TEXT NOT NULL,
            trigger_kind TEXT NOT NULL,
            manifest_json TEXT NOT NULL DEFAULT '{}',
            job_state_json TEXT NOT NULL DEFAULT '{}',
            file_count INTEGER NOT NULL DEFAULT 0,
            total_bytes INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_work_checkpoints_project ON work_checkpoints(project_id, created_at DESC);

        CREATE TABLE IF NOT EXISTS work_terminal_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT REFERENCES work_projects(id) ON DELETE CASCADE,
            job_id TEXT REFERENCES work_jobs(id) ON DELETE SET NULL,
            actor TEXT NOT NULL DEFAULT 'agent',
            command TEXT NOT NULL,
            cwd TEXT NOT NULL DEFAULT '/workspace',
            exit_code INTEGER,
            timed_out INTEGER NOT NULL DEFAULT 0,
            stdout TEXT NOT NULL DEFAULT '',
            stderr TEXT NOT NULL DEFAULT '',
            duration_ms REAL,
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_work_term_logs_project ON work_terminal_logs(project_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_work_term_logs_job ON work_terminal_logs(job_id, id ASC);

        CREATE TABLE IF NOT EXISTS work_artifacts (
            id TEXT PRIMARY KEY,
            project_id TEXT REFERENCES work_projects(id) ON DELETE CASCADE,
            job_id TEXT REFERENCES work_jobs(id) ON DELETE SET NULL,
            filename TEXT NOT NULL,
            rel_path TEXT NOT NULL DEFAULT '',
            storage_path TEXT NOT NULL,
            mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
            byte_size INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (unixepoch('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_work_artifacts_job ON work_artifacts(job_id, created_at ASC);
        """
    )


from backend.library.schema import migrate as _migrate_v7


def _migrate_v8(conn):
    from backend.rag.schema import migrate
    migrate(conn)


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "initial_core_schema", _migrate_v1),
    (2, "fts5_messages_and_documents", _migrate_v2),
    (3, "persistent_memories_and_orchestration_meta", _migrate_v3),
    (4, "reasoning_controls_and_audio_attachments", _migrate_v4),
    (5, "archive_and_video_attachments", _migrate_v5),
    (6, "work_projects_jobs_events_checkpoints_and_logs", _migrate_v6),
    (7, "unified_library", _migrate_v7),
    (8, "notebook_retrieval_memory", _migrate_v8),
]

CURRENT_SCHEMA_VERSION = MIGRATIONS[-1][0]


def run_migrations(conn: sqlite3.Connection) -> int:
    """Apply all pending schema migrations in order and return the active version."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at REAL NOT NULL DEFAULT (unixepoch('now'))
        )
        """
    )
    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
    current = int(row[0]) if row else 0
    for version, name, fn in MIGRATIONS:
        if version > current:
            try:
                if version >= 7:
                    conn.commit()
                    conn.execute("BEGIN IMMEDIATE")
                fn(conn)
                conn.execute(
                    "INSERT INTO schema_migrations(version, name) VALUES (?, ?)",
                    (version, name),
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            current = version
    return current
