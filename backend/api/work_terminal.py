"""Authenticated Work container terminal REST and interactive PTY WebSocket endpoints."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import pty
import struct
import termios
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from fastapi.responses import StreamingResponse

from backend.security.auth import AuthManager
from backend.work.container import scrub_terminal_text
from .deps import get_state, require_auth
from .work_access import owned_project, owns_project

router = APIRouter(prefix="/api/work", tags=["work_terminal"])


class TerminalExecRequest(BaseModel):
    command: str = Field(min_length=1, max_length=4000)
    cwd: str = "/workspace"
    timeout_s: float | None = Field(default=None, ge=1.0, le=300.0)


@router.get("/models/profiles")
async def measured_work_models(request: Request, _session=Depends(require_auth)):
    from backend.work.profiles import work_profiles
    return {"models": work_profiles(get_state(request).catalog)}


@router.get("/runtime/policies")
async def work_effort_policies(_session=Depends(require_auth)):
    from dataclasses import asdict
    from backend.work.agent import EFFORTS
    return {"policies": {key: asdict(value) for key, value in EFFORTS.items()}}


@router.get("/runtime/status")
async def work_runtime_status(request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    return state.work_runtime.get_status()


@router.get("/projects/{project_id}/terminal/logs")
async def get_terminal_logs(
    project_id: str,
    request: Request,
    limit: int = 100,
    _session=Depends(require_auth),
):
    state = get_state(request)
    owned_project(state, project_id, _session)
    return {"logs": state.work_store.list_terminal_logs(project_id=project_id, limit=limit)}


@router.post("/projects/{project_id}/terminal/exec")
async def exec_user_terminal(
    project_id: str,
    body: TerminalExecRequest,
    request: Request,
    _session=Depends(require_auth),
):
    state = get_state(request)
    project = owned_project(state, project_id, _session)
    try:
        res = await state.work_runtime.run_command(
            project,
            body.command,
            cwd=body.cwd,
            timeout_s=body.timeout_s,
            actor="user",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"result": res}


@router.post("/projects/{project_id}/terminal/stop")
async def cancel_project_terminal(project_id: str, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    owned_project(state, project_id, _session)
    await state.work_runtime.stop_project_container(project_id)
    return {"stopped": True}


@router.post("/projects/{project_id}/terminal/stream")
async def stream_user_terminal(project_id: str, body: TerminalExecRequest, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    project = owned_project(state, project_id, _session)
    try:
        state.work_runtime.sanitize_workdir(body.cwd)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def events():
        queue = asyncio.Queue(maxsize=32)
        cancel = asyncio.Event()

        async def chunk(kind, text):
            await queue.put({"type": kind, "data": text})

        async def run():
            try:
                result = await state.work_runtime.run_command(
                    project, body.command, cwd=body.cwd, timeout_s=body.timeout_s,
                    actor="user", cancel_ev=cancel, on_chunk=chunk,
                )
                await queue.put({"type": "result", "result": result})
            except Exception as exc:
                await queue.put({"type": "error", "error": str(exc)})

        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                yield json.dumps(event) + "\n"
                if event["type"] in ("result", "error"):
                    break
        finally:
            cancel.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@router.get("/projects/{project_id}/processes")
async def list_project_processes(project_id: str, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    project = owned_project(state, project_id, _session)
    try:
        procs = await state.work_runtime.inspect_processes(project)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"processes": procs}


@router.post("/projects/{project_id}/processes/{pid}/stop")
async def stop_project_process(project_id: str, pid: int, request: Request, _session=Depends(require_auth)):
    state = get_state(request)
    project = owned_project(state, project_id, _session)
    try:
        res = await state.work_runtime.stop_process(project, pid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"result": res}


@router.websocket("/projects/{project_id}/terminal/ws")
async def project_pty_terminal_ws(websocket: WebSocket, project_id: str):
    """Authenticated interactive PTY terminal streaming into the isolated project Podman container."""
    state = websocket.app.state.hub
    token = websocket.cookies.get(AuthManager.COOKIE_NAME, "")
    valid, token_hash = state.auth.verify_token_signature(token) if token else (False, "")
    session = state.db.get_session(token_hash) if valid else None
    if not session:
        await websocket.close(code=4401)
        return

    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    if origin and host:
        from urllib.parse import urlparse

        if (urlparse(origin).netloc or "").lower() != host.lower():
            await websocket.close(code=4403)
            return

    project = state.work_store.get_project(project_id)
    if not project or not owns_project(state, project, session):
        await websocket.close(code=4404)
        return

    await websocket.accept()
    try:
        cname, _ = await state.work_runtime.ensure_container(project)
    except Exception as exc:
        await websocket.send_json({"type": "error", "error": str(exc)})
        await websocket.close(code=1011)
        return

    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 90, 0, 0))
    proc = await asyncio.create_subprocess_exec(
        "podman",
        "exec",
        "-it",
        "-w",
        "/workspace",
        cname,
        "bash",
        "-il",
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
    )
    os.close(slave_fd)

    loop = asyncio.get_running_loop()
    read_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=32)

    def _on_pty_readable():
        try:
            data = os.read(master_fd, 4096)
            if not read_q.full():
                read_q.put_nowait(data if data else None)
        except OSError:
            if not read_q.full():
                read_q.put_nowait(None)

    loop.add_reader(master_fd, _on_pty_readable)

    saved_output = []
    saved_bytes = 0

    async def _forward_output():
        nonlocal saved_bytes
        while True:
            chunk = await read_q.get()
            if chunk is None:
                break
            text = scrub_terminal_text(chunk.decode("utf-8", errors="replace"))
            if saved_bytes < state.cfg.work.max_output_bytes:
                saved_output.append(text[:state.cfg.work.max_output_bytes - saved_bytes])
                saved_bytes += len(text.encode())
            await websocket.send_json({"type": "output", "data": text})

    out_task = asyncio.create_task(_forward_output())
    cmd_buf = []
    deadline = loop.time() + state.cfg.work.command_timeout_s
    try:
        while True:
            if loop.time() >= deadline or await asyncio.to_thread(state.work_runtime.storage_limit_exceeded, project):
                break
            try:
                raw_msg = await asyncio.wait_for(websocket.receive_text(), min(0.5, max(0.01, deadline - loop.time())))
            except asyncio.TimeoutError:
                continue
            if len(raw_msg) > 16384:
                break
            msg = json.loads(raw_msg)
            mtype = msg.get("type")
            if mtype == "input":
                data = str(msg.get("data") or "")
                os.write(master_fd, data.encode("utf-8", errors="replace"))
                for ch in data:
                    if ch in ("\r", "\n"):
                        cmd = "".join(cmd_buf).strip()
                        cmd_buf.clear()
                        if cmd:
                            state.work_store.add_terminal_log(
                                project_id=project_id,
                                job_id=None,
                                actor="user_pty",
                                command=cmd,
                                cwd="/workspace",
                            )
                    elif ch == "\x7f" and cmd_buf:
                        cmd_buf.pop()
                    elif ch >= " ":
                        cmd_buf.append(ch)
            elif mtype == "resize":
                rows = max(4, min(200, int(msg.get("rows") or 24)))
                cols = max(10, min(400, int(msg.get("cols") or 90)))
                fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except (WebSocketDisconnect, asyncio.TimeoutError, ValueError):
        pass
    finally:
        state.work_store.add_terminal_log(
            project_id=project_id, job_id=None, actor="user_pty",
            command="[interactive session]", cwd="/workspace", stdout="".join(saved_output),
        )
        await state.work_runtime.stop_project_container(project_id)
        loop.remove_reader(master_fd)
        out_task.cancel()
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                proc.kill()
