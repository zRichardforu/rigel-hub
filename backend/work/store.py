"""SQLite persistence layer for Rigel Work projects, jobs, sequenced events, checkpoints, logs, and artifacts."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from backend.database.db import Database


WORK_INFLIGHT_STATUSES = (
    "preparing_workspace",
    "planning",
    "executing_tool",
    "running_tests",
    "waiting_for_chat",
)
WORK_RESUMABLE_STATUSES = ("queued", "paused", "interrupted")
WORK_TERMINAL_STATUSES = ("completed", "failed", "cancelled")


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "project").lower()).strip("-")
    return slug[:60] or "project"


def _loads_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, type(default)):
                return parsed
        except Exception:
            pass
    return default


class WorkStore:
    """Thread-safe SQLite CRUD and monotonic sequenced event store for Rigel Work."""

    def __init__(self, db: Database, data_dir: Path) -> None:
        self.db = db
        self.data_dir = data_dir
        self.projects_root = (data_dir / "work_projects").resolve()
        self.blobs_root = (data_dir / "work_blobs").resolve()
        self.work_artifacts_root = (data_dir / "work_artifacts").resolve()
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.blobs_root.mkdir(parents=True, exist_ok=True)
        self.work_artifacts_root.mkdir(parents=True, exist_ok=True)

    # ── Projects ───────────────────────────────────────────────────────────────

    def _row_to_project(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        d["meta"] = _loads_json(d.pop("meta_json", "{}"), {})
        root = Path(d["root_path"])
        if root.is_dir():
            d["file_count"] = sum(1 for p in root.rglob("*") if p.is_file() and ".git/" not in p.as_posix())
        else:
            d["file_count"] = 0
        return d

    def create_project(
        self,
        name: str,
        *,
        description: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pid = f"proj_{uuid.uuid4().hex[:12]}"
        clean_name = (name or "").strip()[:120] or f"Workspace {time.strftime('%Y-%m-%d %H:%M')}"
        slug = _slugify(clean_name)
        root = (self.projects_root / pid).resolve()
        root.mkdir(parents=True, exist_ok=True)
        now = time.time()
        with self.db.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO work_projects(id, name, slug, root_path, description, created_at, updated_at, last_opened_at, meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, clean_name, slug, str(root), description[:1000], now, now, now, json.dumps(meta or {})),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM work_projects WHERE id = ?", (pid,)).fetchone()
        return self._row_to_project(row)

    def list_projects(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM work_projects ORDER BY updated_at DESC, created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self.db.connect(write=False) as conn:
            row = conn.execute("SELECT * FROM work_projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        active_job_id: str | None = None,
        touch_opened: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_project(project_id)
        if not existing:
            return None
        now = time.time()
        sets = ["updated_at = ?"]
        vals: list[Any] = [now]
        if name is not None:
            clean = name.strip()[:120] or existing["name"]
            sets.extend(["name = ?", "slug = ?"])
            vals.extend([clean, _slugify(clean)])
        if description is not None:
            sets.append("description = ?")
            vals.append(description[:1000])
        if active_job_id is not None:
            sets.append("active_job_id = ?")
            vals.append(active_job_id or None)
        if touch_opened:
            sets.append("last_opened_at = ?")
            vals.append(now)
        if meta is not None:
            sets.append("meta_json = ?")
            vals.append(json.dumps(meta))
        vals.append(project_id)
        with self.db.connect(write=True) as conn:
            conn.execute(f"UPDATE work_projects SET {', '.join(sets)} WHERE id = ?", vals)
            conn.commit()
            row = conn.execute("SELECT * FROM work_projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def delete_project(self, project_id: str) -> bool:
        with self.db.connect(write=True) as conn:
            cur = conn.execute("DELETE FROM work_projects WHERE id = ?", (project_id,))
            conn.commit()
            return cur.rowcount > 0

    # ── Jobs & Sequenced Events ────────────────────────────────────────────────

    def _row_to_job(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        d["budget"] = _loads_json(d.pop("budget_json", "{}"), {})
        d["attachments"] = _loads_json(d.pop("attachments_json", "[]"), [])
        d["state"] = _loads_json(d.pop("state_json", "{}"), {})
        return d

    def create_job(
        self,
        *,
        project_id: str | None,
        goal: str,
        model_id: str,
        thinking_effort: str = "medium",
        budget: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        jid = f"job_{uuid.uuid4().hex[:12]}"
        now = time.time()
        with self.db.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO work_jobs(
                    id, project_id, goal, status, model_id, thinking_effort,
                    budget_json, attachments_json, state_json, last_seq, created_at, updated_at
                )
                VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    jid,
                    project_id,
                    goal.strip(),
                    model_id,
                    thinking_effort,
                    json.dumps(budget or {}),
                    json.dumps(attachments or []),
                    json.dumps(initial_state or {}),
                    now,
                    now,
                ),
            )
            if project_id:
                conn.execute(
                    "UPDATE work_projects SET active_job_id = ?, updated_at = ? WHERE id = ?",
                    (jid, now, project_id),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM work_jobs WHERE id = ?", (jid,)).fetchone()
        return self._row_to_job(row)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.db.connect(write=False) as conn:
            row = conn.execute("SELECT * FROM work_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(self, *, project_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            args.append(project_id)
        if status:
            clauses.append("status = ?")
            args.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(limit, 500)))
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM work_jobs {where} ORDER BY created_at DESC LIMIT ?",
                args,
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def list_queued_job_ids(self) -> list[str]:
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                "SELECT id FROM work_jobs WHERE status = 'queued' ORDER BY created_at ASC"
            ).fetchall()
        return [str(r["id"]) for r in rows]

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        state: dict[str, Any] | None = None,
        result_summary: str | None = None,
        error_text: str | None = None,
        model_id: str | None = None,
        started_at: float | None = None,
        finished_at: float | None = None,
        clear_finished: bool = False,
    ) -> dict[str, Any] | None:
        now = time.time()
        sets = ["updated_at = ?"]
        vals: list[Any] = [now]
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if state is not None:
            sets.append("state_json = ?")
            vals.append(json.dumps(state))
        if result_summary is not None:
            sets.append("result_summary = ?")
            vals.append(result_summary)
        if error_text is not None:
            sets.append("error_text = ?")
            vals.append(error_text)
        if model_id is not None:
            sets.append("model_id = ?")
            vals.append(model_id)
        if started_at is not None:
            sets.append("started_at = COALESCE(started_at, ?)")
            vals.append(started_at)
        if finished_at is not None:
            sets.append("finished_at = ?")
            vals.append(finished_at)
        elif clear_finished:
            sets.append("finished_at = NULL")
        vals.append(job_id)
        with self.db.connect(write=True) as conn:
            conn.execute(f"UPDATE work_jobs SET {', '.join(sets)} WHERE id = ?", vals)
            conn.commit()
            row = conn.execute("SELECT * FROM work_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def mark_inflight_jobs_interrupted(self) -> list[dict[str, Any]]:
        """On Hub startup, safely transition stale mid-execution jobs to `interrupted` with recovery notice."""
        placeholders = ",".join("?" for _ in WORK_INFLIGHT_STATUSES)
        now = time.time()
        interrupted: list[dict[str, Any]] = []
        with self.db.connect(write=True) as conn:
            rows = conn.execute(
                f"SELECT * FROM work_jobs WHERE status IN ({placeholders}) ORDER BY created_at ASC",
                WORK_INFLIGHT_STATUSES,
            ).fetchall()
            for row in rows:
                jid = str(row["id"])
                prev_status = str(row["status"])
                st = _loads_json(row["state_json"], {})
                st["interrupted_from_status"] = prev_status
                st["interrupted_at"] = now
                next_seq = int(row["last_seq"] or 0) + 1
                payload = {
                    "status": "interrupted",
                    "previous_status": prev_status,
                    "detail": (
                        f"Hub restarted while job was in '{prev_status}'. "
                        "Non-idempotent in-flight execution stopped safely; resume or retry from durable state."
                    ),
                }
                conn.execute(
                    """
                    UPDATE work_jobs
                    SET status = 'interrupted', state_json = ?, last_seq = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(st), next_seq, now, jid),
                )
                conn.execute(
                    """
                    INSERT INTO work_job_events(job_id, seq, event_type, payload_json, created_at)
                    VALUES (?, ?, 'status', ?, ?)
                    """,
                    (jid, next_seq, json.dumps(payload), now),
                )
                interrupted.append({"id": jid, "previous_status": prev_status, "seq": next_seq})
            conn.commit()
        return interrupted

    def append_event(self, job_id: str, event_type: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Atomically allocate the next monotonic seq for job_id and persist the event."""
        now = time.time()
        p_dict = dict(payload or {})
        with self.db.connect(write=True) as conn:
            row = conn.execute("SELECT last_seq FROM work_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown work job: {job_id}")
            seq = int(row["last_seq"] or 0) + 1
            conn.execute(
                "UPDATE work_jobs SET last_seq = ?, updated_at = ? WHERE id = ?",
                (seq, now, job_id),
            )
            cur = conn.execute(
                """
                INSERT INTO work_job_events(job_id, seq, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (job_id, seq, event_type, json.dumps(p_dict, ensure_ascii=False), now),
            )
            conn.commit()
            ev_id = int(cur.lastrowid)
        return {
            "id": ev_id,
            "job_id": job_id,
            "seq": seq,
            "event_type": event_type,
            "payload": p_dict,
            "created_at": now,
        }

    def list_events(self, job_id: str, *, after_seq: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT * FROM work_job_events
                WHERE job_id = ? AND seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (job_id, int(after_seq), max(1, min(limit, 5000))),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": int(r["id"]),
                    "job_id": str(r["job_id"]),
                    "seq": int(r["seq"]),
                    "event_type": str(r["event_type"]),
                    "payload": _loads_json(r["payload_json"], {}),
                    "created_at": float(r["created_at"]),
                }
            )
        return out

    # ── Checkpoints, Terminal Logs & Artifacts ────────────────────────────────

    def add_checkpoint_record(
        self,
        *,
        checkpoint_id: str,
        project_id: str,
        job_id: str | None,
        label: str,
        trigger_kind: str,
        manifest: dict[str, Any],
        job_state: dict[str, Any] | None,
        file_count: int,
        total_bytes: int,
    ) -> dict[str, Any]:
        now = time.time()
        with self.db.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO work_checkpoints(
                    id, project_id, job_id, label, trigger_kind,
                    manifest_json, job_state_json, file_count, total_bytes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkpoint_id,
                    project_id,
                    job_id,
                    label[:200],
                    trigger_kind[:40],
                    json.dumps(manifest),
                    json.dumps(job_state or {}),
                    int(file_count),
                    int(total_bytes),
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM work_checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
        return self._row_to_checkpoint(row)

    def _row_to_checkpoint(self, row: Any) -> dict[str, Any]:
        d = dict(row)
        d["manifest"] = _loads_json(d.pop("manifest_json", "{}"), {})
        d["job_state"] = _loads_json(d.pop("job_state_json", "{}"), {})
        return d

    def list_checkpoints(self, *, project_id: str | None = None, job_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            args.append(project_id)
        if job_id:
            clauses.append("job_id = ?")
            args.append(job_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(limit, 500)))
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM work_checkpoints {where} ORDER BY created_at DESC LIMIT ?",
                args,
            ).fetchall()
        return [self._row_to_checkpoint(r) for r in rows]

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        with self.db.connect(write=False) as conn:
            row = conn.execute("SELECT * FROM work_checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
        return self._row_to_checkpoint(row) if row else None

    def add_terminal_log(
        self,
        *,
        project_id: str | None,
        job_id: str | None,
        actor: str,
        command: str,
        cwd: str = "/workspace",
        exit_code: int | None = None,
        timed_out: bool = False,
        stdout: str = "",
        stderr: str = "",
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self.db.connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO work_terminal_logs(
                    project_id, job_id, actor, command, cwd,
                    exit_code, timed_out, stdout, stderr, duration_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    job_id,
                    actor,
                    command[:4000],
                    cwd[:500],
                    exit_code,
                    1 if timed_out else 0,
                    stdout[:120_000],
                    stderr[:120_000],
                    duration_ms,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM work_terminal_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
        d = dict(row)
        d["timed_out"] = bool(d["timed_out"])
        return d

    def list_terminal_logs(self, *, project_id: str | None = None, job_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            args.append(project_id)
        if job_id:
            clauses.append("job_id = ?")
            args.append(job_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(limit, 500)))
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM work_terminal_logs {where} ORDER BY id DESC LIMIT ?",
                args,
            ).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d["timed_out"] = bool(d["timed_out"])
            out.append(d)
        return out

    def add_work_artifact(
        self,
        *,
        project_id: str | None,
        job_id: str | None,
        filename: str,
        rel_path: str,
        storage_path: str,
        mime_type: str,
        byte_size: int,
        sha256: str,
    ) -> dict[str, Any]:
        aid = f"wart_{uuid.uuid4().hex[:12]}"
        now = time.time()
        with self.db.connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO work_artifacts(
                    id, project_id, job_id, filename, rel_path,
                    storage_path, mime_type, byte_size, sha256, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (aid, project_id, job_id, filename, rel_path, storage_path, mime_type, int(byte_size), sha256, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM work_artifacts WHERE id = ?", (aid,)).fetchone()
        d = dict(row)
        d["url"] = f"/api/work/artifacts/{aid}"
        d["download_url"] = f"/api/work/artifacts/{aid}?download=1"
        return d

    def list_work_artifacts(self, *, project_id: str | None = None, job_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            args.append(project_id)
        if job_id:
            clauses.append("job_id = ?")
            args.append(job_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(limit, 500)))
        with self.db.connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM work_artifacts {where} ORDER BY created_at ASC LIMIT ?",
                args,
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["url"] = f"/api/work/artifacts/{d['id']}"
            d["download_url"] = f"/api/work/artifacts/{d['id']}?download=1"
            out.append(d)
        return out

    def get_work_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with self.db.connect(write=False) as conn:
            row = conn.execute("SELECT * FROM work_artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["url"] = f"/api/work/artifacts/{d['id']}"
        d["download_url"] = f"/api/work/artifacts/{d['id']}?download=1"
        return d
