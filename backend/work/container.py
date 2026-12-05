"""Isolated rootless Podman Work computer and streaming terminal execution runtime."""

from __future__ import annotations

import asyncio
import logging
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, Awaitable, Callable

from backend.config.schema import AppConfig
from .store import WorkStore

logger = logging.getLogger("rigel.work.container")

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def scrub_terminal_text(text: str) -> str:
    """Remove terminal escape sequences and control bytes before saving plain log entries."""
    cleaned = _ANSI_ESCAPE_RE.sub("", text or "")
    return _CTRL_CHAR_RE.sub("", cleaned)


class PodmanWorkRuntime:
    """Manages hardened rootless Podman per-project containers and command execution."""

    def __init__(self, cfg: AppConfig, store: WorkStore) -> None:
        self.cfg = cfg
        self.store = store
        from .workspaces import WorkspaceService
        self.workspaces = WorkspaceService(store, cfg)
        self.scratch_root = (store.data_dir / "work_scratch").resolve()
        self.scratch_root.mkdir(parents=True, exist_ok=True)
        self._tracked_projects: dict[str, dict[str, Any]] = {}
        self._watchdog_task: asyncio.Task | None = None
        self._rootless_verified = False
        self._verified_image: str | None = None
        self.instance_id = hashlib.sha256(str(store.data_dir.resolve()).encode()).hexdigest()[:16]
        self._operation_locks: dict[str, asyncio.Lock] = {}
        self._container_locks: dict[str, asyncio.Lock] = {}

    def podman_binary(self) -> str | None:
        return shutil.which("podman")

    def image_exists(self, image: str | None = None) -> bool:
        bin_path = self.podman_binary()
        if not bin_path:
            return False
        target = image or self.cfg.work.container_image
        import subprocess

        cp = subprocess.run(
            [bin_path, "image", "exists", target],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return cp.returncode == 0

    def _container_name(self, project_id: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", project_id).strip("-")
        return f"rigel-work-{safe}"

    def _scratch_dir(self, project_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", project_id).strip("-")
        d = (self.scratch_root / safe).resolve()
        if d.parent != self.scratch_root:
            raise ValueError("Invalid project identifier")
        (d / "home").mkdir(parents=True, exist_ok=True)
        return d

    def resolve_network_args(self) -> tuple[list[str], str]:
        """Enforce offline isolation by default and gate vpn_egress strictly on verified tunnel status."""
        if os.environ.get("RIGEL_OFFLINE_MODE") == "1":
            return ["--network=none"], "none (offline_mode)"
        mode = self.cfg.work.network_mode
        if mode != "vpn_egress":
            return ["--network=none"], "none"
        # Tunnel presence does not enforce rootless egress or prevent route changes.
        return ["--network=none"], "none (vpn_egress_unverified_fail_closed)"

    def build_run_args(self, project: dict[str, Any], *, image: str | None = None) -> tuple[list[str], str]:
        """Construct rootless hardened `podman run` arguments with strict filesystem and privilege boundaries."""
        pid = str(project["id"])
        ws_dir = Path(project["root_path"]).resolve()
        if ws_dir != self.store.projects_root / pid or ws_dir.is_symlink():
            raise ValueError("Project mount must be its managed workspace")
        ws_dir.mkdir(parents=True, exist_ok=True)
        scratch_dir = self._scratch_dir(pid)
        net_args, net_label = self.resolve_network_args()
        cname = self._container_name(pid)
        from .development import image_for
        img = image or image_for(self.cfg,project)

        cmd = [
            "podman",
            "run",
            "-d",
            "--replace",
            "--name",
            cname,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--userns=keep-id:uid=1000,gid=1000",
            "--http-proxy=false",
            "--user=1000:1000",
            "--ulimit",
            f"fsize={self.cfg.work.max_file_mb * 1024 * 1024}:{self.cfg.work.max_file_mb * 1024 * 1024}",
            f"--pids-limit={int(self.cfg.work.pids_limit)}",
            f"--memory={int(self.cfg.work.memory_mb)}m",
            f"--memory-swap={int(self.cfg.work.memory_mb)}m",
            f"--cpus={float(self.cfg.work.cpus)}",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=512m",
            "--tmpfs",
            "/var/tmp:rw,nosuid,nodev,size=128m",
            "--tmpfs",
            "/run:rw,nosuid,nodev,size=64m",
            "--mount",
            f"type=bind,src={ws_dir},dst=/workspace",
            "--mount",
            f"type=bind,src={scratch_dir},dst=/scratch",
            "-w",
            "/workspace",
            "--env",
            "HOME=/scratch/home",
            "--env",
            "PATH=/opt/work-venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "TERM=xterm-256color",
            "--label",
            "app=rigel-work",
            "--label",
            f"rigel.instance={self.instance_id}",
            "--label",
            f"rigel.project={pid}",
            *net_args,
            img,
            "sleep",
            "infinity",
        ]
        return cmd, net_label

    async def ensure_container(self, project: dict[str, Any]) -> tuple[str, str]:
        """Ensure project's hardened Podman container is running cleanly."""
        if not self.podman_binary():
            raise RuntimeError("Rootless Podman CLI is unavailable on host; cannot launch Work container.")
        if not self._rootless_verified:
            check = await asyncio.create_subprocess_exec(
                "podman", "info", "--format", "{{.Host.Security.Rootless}}",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            rootless, _ = await asyncio.wait_for(check.communicate(), 10)
            if check.returncode or rootless.strip() != b"true":
                raise RuntimeError("Work requires rootless Podman")
            self._rootless_verified = True
        from .development import image_for
        img = image_for(self.cfg,project)
        if self._verified_image != img:
            if not await asyncio.to_thread(self.image_exists, img):
                raise RuntimeError(
                    f"Work container image {img!r} is not built yet. Build it from infrastructure/work/Containerfile."
                )
            self._verified_image = img
        pid = str(project["id"])
        cname = self._container_name(pid)
        lock = self._container_locks.setdefault(pid, asyncio.Lock())
        async with lock:
            proc_chk = await asyncio.create_subprocess_exec(
                "podman",
                "inspect",
                "--format",
                "{{json .}}",
                cname,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, _ = await proc_chk.communicate()
            if proc_chk.returncode == 0:
                info = json.loads(out_b)
                labels = info.get("Config", {}).get("Labels", {})
                if labels.get("rigel.instance") != self.instance_id:
                    raise RuntimeError("Container belongs to another Hub instance")
                if info.get("State", {}).get("Running"):
                    if info.get("HostConfig", {}).get("NetworkMode") != "none":
                        await self.stop_project_container(pid)
                    else:
                        _, net_label = self.resolve_network_args()
                        self._track_project(project)
                        return cname, net_label

            run_cmd, net_label = self.build_run_args(project, image=img)
            proc = await asyncio.create_subprocess_exec(
                *run_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err_b = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"Failed starting Work container: {err_b.decode(errors='replace').strip()}")
            self._track_project(project)
            return cname, net_label

    def _track_project(self, project):
        self._tracked_projects[project["id"]] = project
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._storage_watchdog(), name="rigel-work-storage-watchdog")

    async def _storage_watchdog(self):
        try:
            while self._tracked_projects:
                await asyncio.sleep(1)
                for project in list(self._tracked_projects.values()):
                    if await asyncio.to_thread(self.storage_limit_exceeded, project):
                        logger.warning("Stopping Work project %s after storage budget exceeded", project["id"])
                        await self.stop_project_container(project["id"])
        except asyncio.CancelledError:
            pass

    async def stop_project_container(self, project_id: str) -> None:
        self._tracked_projects.pop(project_id, None)
        if not self.podman_binary():
            return
        cname = self._container_name(project_id)
        try:
            proc = await asyncio.create_subprocess_exec(
                "podman",
                "rm",
                "-f",
                "-t",
                "1",
                cname,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=8.0)
        except Exception:
            pass

    async def stop_all_containers(self) -> None:
        self._tracked_projects.clear()
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            await asyncio.gather(self._watchdog_task, return_exceptions=True)
            self._watchdog_task = None
        if not self.podman_binary():
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                "podman",
                "ps",
                "-q",
                "--filter",
                f"label=rigel.instance={self.instance_id}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            cids = [ln.strip() for ln in out_b.decode(errors="replace").splitlines() if ln.strip()]
            if cids:
                rm = await asyncio.create_subprocess_exec(
                    "podman",
                    "rm",
                    "-f",
                    "-t",
                    "1",
                    *cids,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(rm.wait(), timeout=10.0)
        except Exception:
            pass

    @staticmethod
    def sanitize_workdir(cwd: str | None) -> str:
        raw = (cwd or "/workspace").strip()
        if not raw.startswith("/"):
            raw = "/workspace/" + raw
        parts = [p for p in raw.split("/") if p and p != "."]
        if ".." in parts:
            raise ValueError("Directory traversal '..' is not allowed")
        norm = "/" + "/".join(parts)
        if norm not in ("/workspace", "/scratch") and not (
            norm.startswith("/workspace/") or norm.startswith("/scratch/")
        ):
            raise ValueError("Working directory must stay inside /workspace or /scratch")
        return norm

    def operation_lock(self, project_id):
        return self._operation_locks.setdefault(project_id, asyncio.Lock())

    async def run_command(self, project, command, **kwargs):
        async with self.operation_lock(project["id"]):
            return await self._run_command(project, command, **kwargs)

    async def _run_command(
        self,
        project: dict[str, Any],
        command: str,
        *,
        cwd: str = "/workspace",
        timeout_s: float | None = None,
        actor: str = "agent",
        job_id: str | None = None,
        cancel_ev: asyncio.Event | None = None,
        on_chunk: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Run a bash command inside the project's isolated Podman container and persist logs."""
        clean_cwd = self.sanitize_workdir(cwd)
        cname, net_label = await self.ensure_container(project)
        eff_timeout = float(timeout_s or self.cfg.work.command_timeout_s)
        max_bytes = int(self.cfg.work.max_output_bytes)

        t0 = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            "podman",
            "exec",
            "-w",
            clean_cwd,
            cname,
            "bash",
            "-lc",
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []
        total_out = 0
        timed_out = False
        cancelled = False
        disk_exceeded = False
        next_disk_check = t0

        async def _pump(stream: asyncio.StreamReader | None, bucket: list[str], kind: str) -> None:
            nonlocal total_out
            if stream is None:
                return
            while True:
                data = await stream.read(4096)
                if not data:
                    break
                text = scrub_terminal_text(data.decode("utf-8", errors="replace"))
                remaining = max(0, max_bytes - total_out)
                take = text.encode("utf-8")[:remaining].decode("utf-8", errors="ignore")
                if take:
                    bucket.append(take)
                    total_out += len(take.encode("utf-8"))
                    if on_chunk:
                        await on_chunk(kind, take)


        pump_tasks = [
            asyncio.create_task(_pump(proc.stdout, stdout_chunks, "stdout")),
            asyncio.create_task(_pump(proc.stderr, stderr_chunks, "stderr")),
        ]

        deadline = t0 + eff_timeout
        try:
            while proc.returncode is None:
                if cancel_ev and cancel_ev.is_set():
                    cancelled = True
                    await self.stop_project_container(str(project["id"]))
                    if proc.returncode is None:
                        proc.kill()
                    break
                if time.monotonic() >= next_disk_check:
                    disk_exceeded = await asyncio.to_thread(self.storage_limit_exceeded, project)
                    next_disk_check = time.monotonic() + 0.5
                    if disk_exceeded:
                        await self.stop_project_container(str(project["id"]))
                        if proc.returncode is None:
                            proc.kill()
                        break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    timed_out = True
                    await self.stop_project_container(str(project["id"]))
                    if proc.returncode is None:
                        proc.kill()
                    break
                try:
                    await asyncio.wait_for(proc.wait(), timeout=min(0.25, rem))
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            await self.stop_project_container(str(project["id"]))
            if proc.returncode is None:
                proc.kill()
            raise
        finally:
            await asyncio.gather(*pump_tasks, return_exceptions=True)
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass

        duration_ms = round((time.monotonic() - t0) * 1000.0, 1)
        stdout_str = "".join(stdout_chunks)
        stderr_str = "".join(stderr_chunks)
        exit_code = -9 if (timed_out or cancelled or disk_exceeded) else int(proc.returncode if proc.returncode is not None else -1)

        log_row = self.store.add_terminal_log(
            project_id=str(project["id"]),
            job_id=job_id,
            actor=actor,
            command=command,
            cwd=clean_cwd,
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout_str,
            stderr=stderr_str,
            duration_ms=duration_ms,
        )
        return {
            "ok": (exit_code == 0 and not timed_out and not cancelled and not disk_exceeded),
            "exit_code": exit_code,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "disk_limit_exceeded": disk_exceeded,
            "stdout": stdout_str,
            "stderr": stderr_str,
            "cwd": clean_cwd,
            "duration_ms": duration_ms,
            "container": cname,
            "network_policy": net_label,
            "log_id": log_row["id"],
        }

    def storage_limit_exceeded(self, project: dict[str, Any]) -> bool:
        total = count = 0
        for root in (Path(project["root_path"]), self._scratch_dir(str(project["id"]))):
            for current, dirs, files in os.walk(root, followlinks=False):
                count += len(dirs) + len(files)
                if count > self.cfg.work.max_files:
                    return True
                for name in files:
                    try:
                        total += (Path(current) / name).lstat().st_size
                    except FileNotFoundError:
                        continue
                    if total > self.cfg.work.max_project_mb * 1024 * 1024:
                        return True
        return False

    async def inspect_processes(self, project: dict[str, Any]) -> list[dict[str, Any]]:
        res = await self.run_command(
            project,
            "ps -eo pid=,ppid=,stat=,comm=,args= --sort=pid",
            timeout_s=10.0,
            actor="agent",
        )
        procs: list[dict[str, Any]] = []
        for ln in (res.get("stdout") or "").splitlines():
            parts = ln.strip().split(None, 4)
            if len(parts) >= 4 and parts[0].isdigit():
                procs.append(
                    {
                        "pid": int(parts[0]),
                        "ppid": int(parts[1]) if parts[1].isdigit() else 0,
                        "stat": parts[2],
                        "comm": parts[3],
                        "args": parts[4] if len(parts) > 4 else parts[3],
                    }
                )
        return procs

    async def stop_process(self, project: dict[str, Any], pid: int) -> dict[str, Any]:
        if int(pid) <= 1:
            raise ValueError("Refusing to terminate PID <= 1 inside Work container")
        return await self.run_command(
            project,
            f"kill -TERM {int(pid)} 2>/dev/null || true; sleep 0.2; kill -0 {int(pid)} 2>/dev/null && kill -KILL {int(pid)} || true",
            timeout_s=10.0,
            actor="agent",
        )

    def get_status(self) -> dict[str, Any]:
        bin_ok = bool(self.podman_binary())
        img = self.cfg.work.container_image
        img_ok = self.image_exists(img) if bin_ok else False
        _, net_label = self.resolve_network_args()
        return {
            "podman_available": bin_ok,
            "container_image": img,
            "image_ready": img_ok,
            "network_policy": net_label,
            "cpus": self.cfg.work.cpus,
            "memory_mb": self.cfg.work.memory_mb,
            "pids_limit": self.cfg.work.pids_limit,
        }
