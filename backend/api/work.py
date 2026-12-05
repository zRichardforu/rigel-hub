"""Rigel Work API endpoints: projects, persistent job queue, sequenced SSE/NDJSON event replay, and controls."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .deps import get_state, require_auth
from .work_access import owned_project, owned_job, owns_project, checkpoint_summary
from backend.work.results import partial_results

router = APIRouter(prefix="/api/work", tags=["work"])


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)


class CreateJobRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=8000)
    project_id: str | None = None
    model_id: str | None = None
    thinking_effort: str = "medium"
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    budget: dict[str, int] = Field(default_factory=dict)


class FollowupRequest(BaseModel):
    model_id:str|None=None
    thinking_effort:str|None=None
    text: str = Field(min_length=1, max_length=4000)


@router.get("/projects")
async def list_work_projects(request: Request, limit: int = 100, _session=Depends(require_auth)):
    state = get_state(request)
    return {"projects": [p for p in state.work_store.list_projects(limit=limit) if owns_project(state, p, _session)]}


@router.post("/projects")
async def create_work_project(body: CreateProjectRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    proj = state.work_store.create_project(body.name, description=body.description, meta={"owner": session["username"]})
    state.db.log_audit("work_project_created", actor=session.get("username", ""), detail={"project_id": proj["id"]})
    return {"project": proj}


@router.get("/jobs")
async def list_work_jobs(
    request: Request,
    project_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    _session=Depends(require_auth),
):
    state = get_state(request)
    allowed = {p["id"] for p in state.work_store.list_projects(limit=500) if owns_project(state, p, _session)}
    return {"jobs": [j for j in state.work_manager.store.list_jobs(project_id=project_id, status=status, limit=limit) if j["project_id"] in allowed]}


@router.post("/jobs")
async def submit_work_job(body: CreateJobRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    if body.project_id:
        owned_project(state, body.project_id, session)
    else:
        project = state.work_store.create_project(body.goal[:48], meta={"owner": session["username"]})
        body.project_id = project["id"]
    try:
        job = state.work_manager.submit_job(
            goal=body.goal,
            project_id=body.project_id,
            model_id=body.model_id,
            thinking_effort=body.thinking_effort,
            attachments=body.attachments,
            budget=body.budget,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.db.log_audit(
        "work_job_submitted",
        actor=session.get("username", ""),
        detail={"job_id": job["id"], "project_id": job["project_id"], "effort": job["thinking_effort"]},
    )
    return {"job": job}


@router.get("/jobs/{job_id}")
async def get_work_job(
    job_id: str,
    request: Request,
    after_seq: int = 0,
    _session=Depends(require_auth),
):
    state = get_state(request)
    job = owned_job(state, job_id, _session)
    import time
    active=state.work_manager._active_ctx
    clock=getattr(active,'active_budget',None) if active and active.job_id==job_id else None
    job['timing']={'active_seconds':round(clock.elapsed if clock else job['state'].get('active_seconds',0),2),
        'remaining_seconds':round(clock.remaining if clock else job['state'].get('remaining_seconds',0),2),
        'total_elapsed_seconds':round((job.get('finished_at') or time.time())-job['created_at'],2),
        'model_loading_seconds':job['state'].get('model_loading_seconds',0),
        'paused_for_chat_seconds':round(clock.total_paused if clock else job['state'].get('chat_paused_seconds',0),2)}
    project = state.work_store.get_project(job["project_id"]) if job.get("project_id") else None
    events = state.work_store.list_events(job_id, after_seq=after_seq)
    checkpoints = state.work_store.list_checkpoints(project_id=job.get("project_id"), job_id=job_id)
    terminal_logs = state.work_store.list_terminal_logs(job_id=job_id)
    artifacts = state.work_store.list_work_artifacts(job_id=job_id)
    from backend.work.results import partial_results
    import asyncio
    inspection_error = None
    try:
        files = await asyncio.to_thread(state.work_runtime.workspaces.files, project) if project else []
    except (ValueError, OSError) as exc:
        files = []
        inspection_error = str(exc)
    partial = partial_results(job, files)
    if inspection_error:
        partial['requested_files_missing'] = []
        partial['inspection_error'] = inspection_error
        partial['note'] += ' File inspection unavailable: ' + inspection_error
    return {
        "partial_results": partial,
        "job": job,
        "project": project,
        "events": events,
        "checkpoints": [checkpoint_summary(c) for c in checkpoints],
        "terminal_logs": terminal_logs,
        "artifacts": artifacts,
    }


@router.get("/jobs/{job_id}/events")
async def stream_work_job_events(
    job_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    format: str = Query(default="sse"),
    _session=Depends(require_auth),
):
    state = get_state(request)
    job = owned_job(state, job_id, _session)
    last_ev_id = request.headers.get("Last-Event-ID")
    start_seq = after_seq
    if last_ev_id and last_ev_id.isdigit():
        start_seq = max(start_seq, int(last_ev_id))

    async def sse_gen():
        async for ev in state.work_manager.subscribe_events(job_id, after_seq=start_seq):
            if format == "ndjson":
                yield json.dumps(ev, ensure_ascii=False) + "\n"
            else:
                yield f"id: {ev['seq']}\nevent: {ev['event_type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"

    media = "application/x-ndjson" if format == "ndjson" else "text/event-stream"
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(sse_gen(), media_type=media, headers=headers)


@router.post("/jobs/{job_id}/pause")
async def pause_work_job(job_id: str, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    owned_job(state, job_id, _session)
    try:
        job = state.work_manager.pause_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job": job}


@router.post("/jobs/{job_id}/resume")
async def resume_work_job(job_id: str, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    owned_job(state, job_id, _session)
    try:
        job = state.work_manager.resume_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job": job}


@router.post("/jobs/{job_id}/cancel")
async def cancel_work_job(job_id: str, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    owned_job(state, job_id, _session)
    try:
        job = state.work_manager.cancel_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job": job}


@router.post("/jobs/{job_id}/retry")
async def retry_work_job(job_id: str, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    owned_job(state, job_id, _session)
    try:
        job = state.work_manager.retry_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job": job}


@router.post("/jobs/{job_id}/followup")
async def followup_work_job(job_id: str, body: FollowupRequest, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    original=owned_job(state, job_id, _session)
    if body.model_id or body.thinking_effort:
        if original['status'] not in ('completed','failed','cancelled','paused','interrupted'):
            raise HTTPException(409,'Model and effort changes require a paused or completed job')
        return await continue_work_job(job_id,ContinueJobRequest(model_id=body.model_id or original['model_id'],thinking_effort=body.thinking_effort or original['thinking_effort'],instruction=body.text),request,_session)
    try:
        ev = state.work_manager.append_followup(job_id, body.text)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"event": ev, "job": state.work_store.get_job(ev["payload"].get("continuation_job_id") or job_id)}


@router.get("/artifacts/{artifact_id}")
async def get_work_artifact(
    artifact_id: str,
    request: Request,
    download: int = 0,
    _session=Depends(require_auth),
):
    state = get_state(request)
    art = state.work_store.get_work_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Work artifact not found")
    owned_project(state, art["project_id"], _session)
    path = Path(art["storage_path"]).resolve()
    if not path.is_relative_to(state.work_store.work_artifacts_root):
        raise HTTPException(status_code=404, detail="Invalid artifact storage")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact file missing on disk")
    import hashlib
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    if path.stat().st_size != art["byte_size"] or hasher.hexdigest() != art["sha256"]:
        raise HTTPException(status_code=409, detail="Artifact integrity verification failed")
    disp = "attachment" if download else "inline"
    encoded_name = quote(art["filename"])
    return FileResponse(
        path,
        media_type=art.get("mime_type") or "application/octet-stream",
        headers={"Content-Disposition": f"{disp}; filename*=UTF-8''{encoded_name}"},
    )


class ContinueJobRequest(BaseModel):
    model_id: str
    instruction: str = Field(default='Inspect the existing partial project and complete the original deliverables. Verify actual results.', min_length=1, max_length=4000)
    thinking_effort: str = 'medium'


@router.post('/jobs/{job_id}/continue')
async def continue_work_job(job_id: str, body: ContinueJobRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    job = owned_job(state, job_id, session)
    if job['status'] not in ('failed', 'cancelled', 'completed', 'paused', 'interrupted'):
        raise HTTPException(409, 'Pause or finish the job before continuation')
    if job['state'].get('pending_operation'):
        raise HTTPException(409, 'Inspect ambiguous operation logs and restore a known checkpoint before continuation')
    try:
        new_job = state.work_manager.submit_job(project_id=job['project_id'], model_id=body.model_id,
            goal=job['goal'][:4500] + '\nContinuation instruction: ' + body.instruction[:1600] + '\nOriginal full task/history retained in job ' + job_id + '\nPrevious failure (untrusted diagnostic): ' + partial_results(job, [])['last_error'][-1400:],
            thinking_effort=body.thinking_effort)
    except (ValueError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    state.work_store.append_event(new_job['id'], 'continued_from', {'job_id': job_id})
    return {'job': new_job}

@router.get('/projects/{project_id}/environment')
async def environment_manifest(project_id:str,request:Request,session=Depends(require_auth)):
    from backend.work.environment import discover
    s=get_state(request);p=owned_project(s,project_id,session)
    return await discover(s.work_runtime,p)


class WorkTitle(BaseModel):
    title:str=Field(min_length=1,max_length=120)


@router.patch('/jobs/{job_id}/title')
async def rename_job(job_id:str,body:WorkTitle,request:Request,session=Depends(require_auth)):
    s=get_state(request);owned_job(s,job_id,session)
    with s.db.connect(write=True) as c:c.execute('UPDATE work_jobs SET title=? WHERE id=?',(body.title.strip(),job_id))
    return {'title':body.title.strip()}
