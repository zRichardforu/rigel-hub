"""Persistent asynchronous Work job worker, pub/sub replay bus, and recovery manager."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import json
import time
from typing import Any, AsyncIterator, Awaitable, Callable

from backend.inference.resource_manager import ConsumerKind, GlobalResourceManager, WorkYieldHook
from backend.models.catalog import CatalogEntry, ModelCatalog
from .store import WORK_TERMINAL_STATUSES, WorkStore

logger = logging.getLogger("rigel.work.worker")


class WorkPauseSignal(Exception):
    """Raised cleanly at atomic boundary when user explicitly paused a job."""


class WorkCancelSignal(Exception):
    """Raised cleanly at atomic boundary when a job was cancelled."""


@dataclass
class WorkJobContext:
    """Execution handle passed to a Work runner for persistent events, state, pause/cancel/yield."""

    job_id: str
    project: dict[str, Any]
    job: dict[str, Any]
    store: WorkStore
    manager: WorkJobManager
    cancel_ev: asyncio.Event = field(default_factory=asyncio.Event)
    pause_ev: asyncio.Event = field(default_factory=asyncio.Event)
    yield_requested_ev: asyncio.Event = field(default_factory=asyncio.Event)
    yield_ready_ev: asyncio.Event = field(default_factory=asyncio.Event)
    resume_ev: asyncio.Event = field(default_factory=asyncio.Event)
    on_checkpoint_cb: Callable[[str], Awaitable[dict[str, Any] | None]] | None = None
    _state: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._state = dict(self.job.get("state") or {})
        self.resume_ev.set()

    @property
    def state(self) -> dict[str, Any]:
        return self._state

    def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.manager.publish_event(self.job_id, event_type, payload or {})

    def set_status(self, status: str, detail: str = "") -> dict[str, Any]:
        self.save_state()
        self.store.update_job(self.job_id, status=status)
        return self.emit("status", {"status": status, "detail": detail})

    def save_state(self, **updates: Any) -> None:
        budget = getattr(self, 'active_budget', None)
        if budget:
            updates.setdefault('active_seconds', budget.elapsed)
            updates.setdefault('chat_paused_seconds',budget.total_paused)
            updates.setdefault('remaining_seconds', budget.remaining)
        with self.store.db.connect(write=True) as conn:
            row=conn.execute('SELECT state_json FROM work_jobs WHERE id=?',(self.job_id,)).fetchone()
            if row and 'pending_followups' not in updates:
                self._state['pending_followups']=json.loads(row[0]).get('pending_followups',[])
            self._state.update(updates)
            conn.execute('UPDATE work_jobs SET state_json=?,updated_at=? WHERE id=?',(json.dumps(self._state),time.time(),self.job_id))

    def drain_followups(self) -> list[str]:
        # Queue consumption and its durable conversation history are one transaction.
        with self.store.db.connect(write=True) as conn:
            row=conn.execute('SELECT state_json FROM work_jobs WHERE id=?',(self.job_id,)).fetchone()
            if not row:return []
            st=json.loads(row[0]);queued=list(st.get('pending_followups') or [])
            if queued:
                st['pending_followups']=[]
                st['delivered_followups']=list(st.get('delivered_followups') or []) + [{'text':str(x),'delivered_at':time.time()} for x in queued]
                self._state.update(st)
                conn.execute('UPDATE work_jobs SET state_json=?,updated_at=? WHERE id=?',(json.dumps(st),time.time(),self.job_id))
        return [str(x) for x in queued if x]

    async def checkpoint_boundary(self) -> None:
        """Honors cancel, pause, and GPU yield safely between atomic tool steps."""
        if self.cancel_ev.is_set():
            raise WorkCancelSignal("Cancelled at atomic boundary")
        if self.pause_ev.is_set():
            raise WorkPauseSignal("Paused at atomic boundary")
        if self.yield_requested_ev.is_set():
            snap = dict(self._state)
            if self.on_checkpoint_cb is not None:
                try:
                    ck = await self.on_checkpoint_cb("interruption")
                    if ck:
                        snap["checkpoint_id"] = ck.get("id")
                        self.save_state(last_checkpoint_id=ck.get("id"))
                except Exception as exc:
                    raise RuntimeError("Cannot interrupt Work: durable checkpoint failed") from exc
            self.store.update_job(self.job_id, status="waiting_for_chat", state=self._state)
            self.emit("status", {"status": "waiting_for_chat", "detail": "Paused cleanly while Chat handles request."})
            self.resume_ev.clear()
            self.yield_requested_ev.clear()
            self.yield_ready_ev.set()
            budget = getattr(self, 'active_budget', None)
            timeout = getattr(self, 'execution_timeout', None)
            wait_started = time.monotonic()
            if budget:budget.pause_started=wait_started
            if timeout:
                timeout.reschedule(None)
            try:
                await self.resume_ev.wait()
            finally:
                if budget:
                    budget.paused += time.monotonic() - wait_started
                    budget.pause_started=None
                    self.save_state(active_seconds=budget.elapsed)
                    if timeout:
                        timeout.reschedule(time.monotonic() + budget.remaining)
            if self.cancel_ev.is_set():
                raise WorkCancelSignal("Cancelled while waiting for Chat")
            if self.pause_ev.is_set():
                raise WorkPauseSignal("Paused while waiting for Chat")
            self.store.update_job(self.job_id, status="executing_tool", state=self._state)
            self.emit("status", {"status": "executing_tool", "detail": "Resumed from durable checkpoint."})


WorkRunnerFn = Callable[[WorkJobContext], Awaitable[str]]


async def _placeholder_runner(ctx: WorkJobContext) -> str:
    """Fallback minimal runner if no agent runner is bound."""
    raise RuntimeError("Autonomous Work runner is not configured; task has not been executed.")


class WorkJobManager:
    """Async background Work queue coordinator decoupled from client HTTP connections."""

    def __init__(
        self,
        store: WorkStore,
        catalog: ModelCatalog,
        resource_manager: GlobalResourceManager,
        *,
        runner_fn: WorkRunnerFn | None = None,
    ) -> None:
        self.store = store
        self.catalog = catalog
        self.resource_manager = resource_manager
        self._runner_fn: WorkRunnerFn = runner_fn or _placeholder_runner
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._active_ctx: WorkJobContext | None = None
        self._pause_flags: dict[str, asyncio.Event] = {}
        self._cancel_flags: dict[str, asyncio.Event] = {}
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}
        self._started = False

    def set_runner(self, runner_fn: WorkRunnerFn) -> None:
        self._runner_fn = runner_fn

    def publish_event(self, job_id: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        ev = self.store.append_event(job_id, event_type, payload)
        for q in list(self._subscribers.get(job_id, [])):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass
        return ev

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        interrupted = self.store.mark_inflight_jobs_interrupted()
        if interrupted:
            logger.warning("Marked %d stale in-flight Work job(s) as interrupted on startup", len(interrupted))
        for jid in self.store.list_queued_job_ids():
            await self._queue.put(jid)
        self._worker_task = asyncio.create_task(self._worker_loop(), name="rigel-work-worker")

    async def stop(self) -> None:
        self._started = False
        if self._active_ctx is not None:
            self._active_ctx.pause_ev.set()
            self._active_ctx.resume_ev.set()
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    def _resolve_model(self, model_id: str | None) -> CatalogEntry | None:
        if model_id:
            found = self.catalog.get(model_id)
            if found:
                return found
            raise ValueError(f"Unknown Work model: {model_id}")
        for pref in ("gemma4_e4b", "qwen25_coder_7b", "llama31_8b", "gemma4_26b_moe", "qwen36_35b_moe", "llama32_1b"):
            for e in self.catalog.curated_entries:
                if e.profile_key == pref and e.available:
                    return e
        avail = [e for e in self.catalog.entries if e.available]
        return avail[0] if avail else (self.catalog.entries[0] if self.catalog.entries else None)

    def submit_job(
        self,
        *,
        goal: str,
        project_id: str | None = None,
        model_id: str | None = None,
        thinking_effort: str = "medium",
        budget: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_goal = (goal or "").strip()
        if not clean_goal:
            raise ValueError("Work task goal is required")
        effort = thinking_effort.lower().strip()
        if effort not in ("off", "low", "medium", "high", "xhigh"):
            effort = "medium"

        if project_id:
            proj = self.store.get_project(project_id)
            if not proj:
                raise KeyError(f"Unknown project: {project_id}")
        else:
            proj = self.store.create_project(clean_goal[:48])

        chosen_model = self._resolve_model(model_id)
        eff_model_id = chosen_model.id if chosen_model else (model_id or "")

        job = self.store.create_job(
            project_id=proj["id"],
            goal=clean_goal,
            model_id=eff_model_id,
            thinking_effort=effort,
            budget=budget,
            attachments=attachments,
            initial_state={"step": 0, "completed_tool_ids": [], "pending_followups": []},
        )
        self.publish_event(
            job["id"],
            "status",
            {"status": "queued", "detail": f"Queued for {proj['name']} ({effort} effort)"},
        )
        self._queue.put_nowait(job["id"])
        return self.store.get_job(job["id"]) or job

    def pause_job(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Unknown job: {job_id}")
        if job["status"] in WORK_TERMINAL_STATUSES:
            return job
        ev = self._pause_flags.setdefault(job_id, asyncio.Event())
        ev.set()
        if self._active_ctx and self._active_ctx.job_id == job_id:
            self._active_ctx.pause_ev.set()
            self._active_ctx.resume_ev.set()
            return self.store.get_job(job_id) or job
        if job["status"] == "queued":
            updated = self.store.update_job(job_id, status="paused")
            self.publish_event(job_id, "status", {"status": "paused", "detail": "Paused in queue."})
            return updated or job
        return job

    def resume_job(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Unknown job: {job_id}")
        if job["state"].get("pending_operation"):
            raise ValueError("An operation has an unknown outcome; inspect files and restore a verified checkpoint before resuming")
        if job["status"] in ("paused", "interrupted"):
            if job_id in self._pause_flags:
                self._pause_flags[job_id].clear()
            if job_id in self._cancel_flags:
                self._cancel_flags[job_id].clear()
            updated = self.store.update_job(job_id, status="queued", error_text="", clear_finished=True)
            self.publish_event(job_id, "status", {"status": "queued", "detail": f"Resumed from {job['status']} state."})
            self._queue.put_nowait(job_id)
            return updated or job
        return job

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Unknown job: {job_id}")
        if job["status"] in WORK_TERMINAL_STATUSES:
            return job
        ev = self._cancel_flags.setdefault(job_id, asyncio.Event())
        ev.set()
        if self._active_ctx and self._active_ctx.job_id == job_id:
            self._active_ctx.cancel_ev.set()
            self._active_ctx.resume_ev.set()
            return self.store.get_job(job_id) or job
        updated = self.store.update_job(job_id, status="cancelled", finished_at=time.time())
        self.publish_event(job_id, "status", {"status": "cancelled", "detail": "Cancelled before execution."})
        return updated or job

    def retry_job(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Unknown job: {job_id}")
        if job_id in self._pause_flags:
            self._pause_flags[job_id].clear()
        if job_id in self._cancel_flags:
            self._cancel_flags[job_id].clear()
        if job["status"] not in ("failed", "cancelled", "completed", "paused", "interrupted"):
            raise ValueError("Pause or finish the job before retrying")
        st = dict(job.get("state") or {})
        st["retry_count"] = int(st.get("retry_count") or 0) + 1
        updated = self.store.update_job(
            job_id,
            status="queued",
            state=st,
            error_text="",
            clear_finished=True,
        )
        self.publish_event(job_id, "status", {"status": "queued", "detail": f"Re-queued retry #{st['retry_count']}."})
        self._queue.put_nowait(job_id)
        return updated or job

    def append_followup(self, job_id: str, text: str) -> dict[str, Any]:
        clean = (text or "").strip()
        if not clean:
            raise ValueError("Follow-up instruction cannot be empty")
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Unknown job: {job_id}")
        if job['status'] in ('completed','failed','cancelled'):
            if job['state'].get('pending_operation'):
                raise ValueError('Inspect ambiguous operation and restore a known checkpoint before continuation')
            continuation=self.submit_job(project_id=job['project_id'],model_id=job['model_id'],thinking_effort=job['thinking_effort'],
                goal=job['goal'][:4500]+'\nFollow-up instruction: '+clean+'\nOriginal history retained in '+job_id,
                attachments=job.get('attachments') or [])
            self.publish_event(continuation['id'],'continued_from',{'job_id':job_id})
            return self.publish_event(job_id,'user_followup',{'text':clean,'delivery':'continuation_queued','continuation_job_id':continuation['id']})
        if job['status']=='interrupted' and job['state'].get('pending_operation'):
            raise ValueError('Inspect ambiguous operation before resuming interrupted execution')
        with self.store.db.connect(write=True) as conn:
            row=conn.execute('SELECT state_json FROM work_jobs WHERE id=?',(job_id,)).fetchone()
            st=json.loads(row[0])
            pending=list(st.get('pending_followups') or [])
            pending.append(clean);st['pending_followups']=pending
            conn.execute('UPDATE work_jobs SET state_json=?,updated_at=? WHERE id=?',(json.dumps(st),time.time(),job_id))
        ev = self.publish_event(job_id, "user_followup", {"text": clean, "delivery": "queued_for_safe_operation"})
        if job["status"] in ("interrupted",):
            st["step"] = int(st.get("step") or 0)
            self.store.update_job(job_id, status="queued", state=st, clear_finished=True)
            self.publish_event(job_id, "status", {"status": "queued", "detail": "Follow-up queued for execution."})
            self._queue.put_nowait(job_id)
        return ev

    async def subscribe_events(self, job_id: str, *, after_seq: int = 0) -> AsyncIterator[dict[str, Any]]:
        """Use durable events as source of truth; bounded notifications only wake readers."""
        q = asyncio.Queue(maxsize=1)
        self._subscribers.setdefault(job_id, []).append(q)
        last_sent = max(0, int(after_seq))
        try:
            while True:
                rows = self.store.list_events(job_id, after_seq=last_sent, limit=500)
                for event in rows:
                    last_sent = event['seq']
                    yield event
                if len(rows) == 500:
                    continue
                job = self.store.get_job(job_id)
                if not job or job['status'] in WORK_TERMINAL_STATUSES:
                    return
                try:
                    await asyncio.wait_for(q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._subscribers[job_id].remove(q)

    async def _worker_loop(self) -> None:
        while self._started:
            try:
                job_id = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                return
            try:
                await self._execute_single_job(job_id)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.exception("Unhandled Work worker failure for job %s: %s", job_id, exc)
            finally:
                self._queue.task_done()

    async def _execute_single_job(self, job_id: str) -> None:
        job = self.store.get_job(job_id)
        if not job or job["status"] != "queued":
            return
        if self._cancel_flags.get(job_id, asyncio.Event()).is_set():
            self.store.update_job(job_id, status="cancelled", finished_at=time.time())
            self.publish_event(job_id, "status", {"status": "cancelled", "detail": "Cancelled before start."})
            return
        if self._pause_flags.get(job_id, asyncio.Event()).is_set():
            self.store.update_job(job_id, status="paused")
            self.publish_event(job_id, "status", {"status": "paused", "detail": "Paused before start."})
            return

        project = self.store.get_project(job["project_id"]) if job.get("project_id") else None
        if not project:
            project = self.store.create_project(job["goal"][:48])
            with self.store.db.connect(write=True) as conn:
                conn.execute("UPDATE work_jobs SET project_id = ? WHERE id = ?", (project["id"], job_id))
                conn.commit()
        entry = self._resolve_model(job.get("model_id"))

        ctx = WorkJobContext(
            job_id=job_id,
            project=project,
            job=job,
            store=self.store,
            manager=self,
            cancel_ev=self._cancel_flags.setdefault(job_id, asyncio.Event()),
            pause_ev=self._pause_flags.setdefault(job_id, asyncio.Event()),
        )
        self._active_ctx = ctx
        self.store.update_job(job_id, status="preparing_workspace", started_at=time.time())
        self.publish_event(job_id, "status", {"status": "preparing_workspace", "detail": f"Project: {project['name']}"})

        lease = None
        async def _on_yield(reason: str) -> dict[str, Any]:
            ctx.yield_ready_ev.clear()
            ctx.yield_requested_ev.set()
            # If waiting outside inference/tools, release immediately on next checkpoint boundary
            await ctx.yield_ready_ev.wait()
            return dict(ctx.state)

        async def _on_resume(_snap: dict[str, Any]) -> None:
            ctx.resume_ev.set()

        async def _on_cancel_yield() -> None:
            ctx.yield_requested_ev.clear()
            ctx.resume_ev.set()


        try:
            load_started=time.monotonic()
            if entry is not None:
                hook = WorkYieldHook(job_id=job_id, on_request_yield=_on_yield, on_resume=_on_resume, on_cancel_yield=_on_cancel_yield)
                self.resource_manager.attach_work_hook(job_id, entry, hook)
                lease = await self.resource_manager.acquire_lease(
                    ConsumerKind.WORK,
                    entry,
                    owner_id=job_id,
                )

            ctx.save_state(model_loading_seconds=time.monotonic()-load_started)
            async def persist_active_clock():
                while True:
                    await asyncio.sleep(2)
                    fresh=self.store.get_job(job_id)
                    if getattr(ctx,'active_budget',None) and fresh and fresh['status']!='waiting_for_chat':
                        ctx.save_state()
            heartbeat=asyncio.create_task(persist_active_clock())
            try:
                summary = await self._runner_fn(ctx)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat,return_exceptions=True)
            self.store.update_job(
                job_id,
                status="completed",
                state=ctx.state,
                result_summary=summary,
                finished_at=time.time(),
            )
            self.publish_event(job_id, "done", {"status": "completed", "summary": summary})
        except WorkPauseSignal:
            self.store.update_job(job_id, status="paused", state=ctx.state)
            self.publish_event(job_id, "status", {"status": "paused", "detail": "Paused cleanly by user."})
        except WorkCancelSignal:
            self.store.update_job(job_id, status="cancelled", state=ctx.state, finished_at=time.time())
            self.publish_event(job_id, "status", {"status": "cancelled", "detail": "Cancelled safely."})
        except asyncio.CancelledError:
            self.store.update_job(job_id, status="interrupted", state=ctx.state)
            self.publish_event(job_id, "status", {"status": "interrupted", "detail": "Worker stopped during shutdown."})
            raise
        except Exception as exc:
            error = str(exc) or ("Work timed out before verified completion; inspect the configured time budget and last operation." if isinstance(exc, TimeoutError) else type(exc).__name__)
            logger.exception("Work job %s failed: %s", job_id, error)
            self.store.update_job(
                job_id,
                status="failed",
                state=ctx.state,
                error_text=error,
                finished_at=time.time(),
            )
            self.publish_event(job_id, "error", {"status": "failed", "error": error})
        finally:
            self._active_ctx = None
            ctx.yield_ready_ev.set()
            if entry is not None:
                self.resource_manager.detach_work_hook(job_id)
            if lease is not None:
                try:
                    await self.resource_manager.release_lease(lease.lease_id, allow_grace=False)
                except Exception:
                    pass
