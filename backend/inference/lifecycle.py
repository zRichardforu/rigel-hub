"""Model lifecycle state machine, process management, queue, and crash recovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shlex
import signal
import subprocess
import time
from enum import Enum
from pathlib import Path
from typing import Any

from backend.config.loader import discover_inspect_binary, discover_server_binary
from backend.config.schema import AppConfig
from backend.models.catalog import CatalogEntry
from backend.models.memory import probe_system_memory
from .capabilities import BackendCapabilities, probe_backend_capabilities
from .client import InferenceClient
from .metrics import read_process_rss_mib
from .speculation import REFERENCE_SHA256, speculation_settings, validate_speculation_profile
from .rigel import RigelCppBackend, vulkan_budget_key


class ModelState(str, Enum):
    UNLOADED = "UNLOADED"
    LOADING = "LOADING"
    READY = "READY"
    GENERATING = "GENERATING"
    UNLOADING = "UNLOADING"
    FAILED = "FAILED"


def process_identity(pid: int) -> dict[str, Any] | None:
    """Record Linux PID reuse and process-group ownership evidence without logging it."""
    try:
        root = Path(f"/proc/{pid}")
        if root.stat().st_uid != os.getuid() or os.getpgid(pid) != pid:
            return None
        stat = (root / "stat").read_text()
        return {"pid": pid, "start_ticks": stat[stat.rfind(")") + 2:].split()[19],
                "executable": str((root / "exe").resolve(strict=True)),
                "argv": (root / "cmdline").read_bytes().decode("utf-8", errors="replace").split("\0"),
                "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}
    except (OSError, ValueError, IndexError):
        return None


def build_llama_server_args(
    binary_path: Path,
    entry: CatalogEntry,
    cfg: AppConfig,
    capabilities: BackendCapabilities | None = None,
) -> list[str]:
    """Build validated CLI flags for Rigel.cpp llama-server."""
    prof = entry.effective_profile
    caps = capabilities
    spec = speculation_settings(prof)
    validate_speculation_profile(entry, caps)
    ctx = int(prof.get("context") or cfg.inference.default_context)
    threads = int(prof.get("threads") or cfg.inference.default_threads)
    ngl = int(
        prof["gpu_layers"]
        if prof.get("gpu_layers") is not None
        else cfg.inference.default_gpu_layers
    )
    batch = int(prof.get("batch_size") or cfg.inference.default_batch_size)
    ubatch = int(prof.get("ubatch_size") or cfg.inference.default_ubatch_size)
    fa = str(prof.get("flash_attention") or cfg.inference.default_flash_attn)
    ctk = str(prof.get("kv_cache_type_k") or cfg.inference.default_cache_type_k)
    ctv = str(prof.get("kv_cache_type_v") or cfg.inference.default_cache_type_v)

    args = [
        str(binary_path),
        "-m",
        str(entry.path),
        "--host",
        cfg.inference.host,
        "--port",
        str(cfg.inference.port),
    ]
    if prof.get("device") and prof["device"] != "auto" and ngl > 0 and (caps is None or caps.supports_device_select):
        args.extend(["--device", str(prof["device"])])
    if prof.get("split_mode") and (caps is None or "--split-mode" in caps.cli_flags):
        args.extend(["--split-mode", str(prof["split_mode"])])
    if prof.get("fit") and (caps is None or caps.supports_fit_flag):
        args.extend(["--fit", str(prof["fit"])])
    if prof.get("no_repack") and (caps is None or caps.supports_no_repack):
        args.append("--no-repack")
    if prof.get("load_mode") and (caps is None or "-lm" in caps.cli_flags or "--load-mode" in caps.cli_flags):
        args.extend(["-lm", str(prof["load_mode"])])
    if prof.get("no_warmup") and (caps is None or "--no-warmup" in caps.cli_flags):
        args.append("--no-warmup")
    if prof.get("parallel") is not None and (caps is None or "--parallel" in caps.cli_flags):
        args.extend(["--parallel", str(int(prof["parallel"]))])

    args.extend([
        "-c",
        str(ctx),
        "-t",
        str(threads),
        "-ngl",
        str(ngl),
        "-b",
        str(batch),
        "-ub",
        str(ubatch),
        "-fa",
        fa,
        "-ctk",
        ctk,
        "-ctv",
        ctv,
        "--metrics",
        "--props",
    ])
    if entry.projector_path and entry.projector_path.is_file():
        args.extend(["--mmproj", str(entry.projector_path)])
    if prof.get("chat_template"):
        args.extend(["--chat-template", str(prof["chat_template"])])
    if prof.get("reasoning"):
        args.extend(["--reasoning", str(prof["reasoning"])])
    if prof.get("reasoning_format"):
        args.extend(["--reasoning-format", str(prof["reasoning_format"])])
    if prof.get("reasoning_budget") is not None:
        args.extend(["--reasoning-budget", str(int(prof["reasoning_budget"]))])
    if prof.get("cpu_moe"):
        args.append("--cpu-moe")
    if prof.get("n_cpu_moe") is not None:
        args.extend(["--n-cpu-moe", str(int(prof["n_cpu_moe"]))])
    if prof.get("moe_cache_mib") is not None:
        args.extend(["--moe-cache-mib", str(int(prof["moe_cache_mib"]))])
    if prof.get("moe_cache_cpu_share") is not None:
        args.extend(["--moe-cache-cpu-share", str(float(prof["moe_cache_cpu_share"]))])
    extra = prof.get("extra_args") or []
    if isinstance(extra, str):
        args.extend(shlex.split(extra))
    elif isinstance(extra, list):
        args.extend(str(x) for x in extra if str(x).strip())
    if spec.mode != "off":
        args.extend(["--spec-type", "draft-mtp", "--spec-draft-n-max", str(spec.max_draft_length),
                     "--spec-draft-n-min", str(spec.min_draft_length), "--spec-draft-p-min", str(spec.confidence_threshold),
                     "--spec-draft-sampling", spec.draft_sampling])
    elif caps and "--spec-type" in caps.cli_flags:
        args.extend(["--spec-type", "none"])
    return args


def build_llama_server_env(
    entry: CatalogEntry,
    cfg: AppConfig,
    *,
    model_sha256: str = "",
) -> dict[str, str]:
    """Build subprocess environment including Rigel.cpp out-of-core & memory ledger controls."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("GGML_RIGEL_", "GGML_VK_RIGEL_", "LLAMA_ARG_", "LLAMA_RIGEL_", "LLAMA_MOE_CACHE_")
    ) and k not in ("LLAMA_TRACE", "RIGEL_TELEGRAM_BOT_TOKEN")}
    local_bypass = [
        "localhost",
        "127.0.0.1",
        "::1",
        cfg.inference.host,
        cfg.server.host,
        "10.77.0.1",
        "10.77.0.0/24",
        "rigel.local",
    ]
    existing_np = [x.strip() for x in env.get("NO_PROXY", env.get("no_proxy", "")).split(",") if x.strip()]
    merged = list(dict.fromkeys(existing_np + local_bypass))
    joined = ",".join(merged)
    env["NO_PROXY"] = joined
    env["no_proxy"] = joined

    prof = entry.effective_profile
    spec = speculation_settings(prof)
    if spec.mode != "off":
        env["GGML_RIGEL_ADAPTIVE_MTP"] = "1" if spec.mode == "adaptive" else "0"
        env["GGML_RIGEL_EXPERT_MTP_CACHE_MIB"] = str(spec.mtp_cache_mib)
        env["LLAMA_RIGEL_CACHE_METRICS"] = "1"
    exp_src = str(prof.get("expert_source") or "").strip().lower()
    if exp_src and exp_src != "off":
        env["GGML_RIGEL_EXPERT_SOURCE"] = exp_src
        if exp_src == "read":
            env["GGML_VK_RIGEL_SCALED_MATMUL"] = "0"
    if model_sha256:
        env["GGML_RIGEL_EXPERT_MODEL_SHA256"] = model_sha256
    if prof.get("expert_hybrid") is not None:
        env["GGML_RIGEL_EXPERT_HYBRID"] = "1" if prof["expert_hybrid"] else "0"
    if prof.get("expert_cache_mib") is not None:
        env["GGML_RIGEL_EXPERT_CACHE_MIB"] = str(int(prof["expert_cache_mib"]))
    if prof.get("expert_workers") is not None:
        env["GGML_RIGEL_EXPERT_WORKERS"] = str(int(prof["expert_workers"]))
    if prof.get("expert_queue") is not None:
        env["GGML_RIGEL_EXPERT_QUEUE"] = str(int(prof["expert_queue"]))
    if prof.get("expert_inflight_mib") is not None:
        env["GGML_RIGEL_EXPERT_INFLIGHT_MIB"] = str(int(prof["expert_inflight_mib"]))
    if prof.get("expert_streaming") is not None:
        env["GGML_RIGEL_EXPERT_STREAMING"] = "1" if prof["expert_streaming"] else "0"
    if prof.get("expert_direct") is not None:
        env["GGML_RIGEL_EXPERT_DIRECT"] = "1" if prof["expert_direct"] else "0"
    if prof.get("expert_cache_reuse") is not None:
        env["GGML_RIGEL_EXPERT_CACHE_REUSE"] = "1" if prof["expert_cache_reuse"] else "0"
    if prof.get("expert_cache_index") is not None:
        env["GGML_RIGEL_EXPERT_CACHE_INDEX"] = "1" if prof["expert_cache_index"] else "0"
    if prof.get("mmap_prefetch") is not None:
        env["GGML_RIGEL_MMAP_PREFETCH"] = "1" if prof["mmap_prefetch"] else "0"
    if prof.get("rigel_memory_mode"):
        env["GGML_RIGEL_MEMORY_MODE"] = str(prof["rigel_memory_mode"])
    if prof.get("rigel_host_mib") is not None:
        env["GGML_RIGEL_HOST_MIB"] = str(int(prof["rigel_host_mib"]))
    if prof.get("rigel_vram_mib") is not None:
        if int(prof.get("gpu_layers", cfg.inference.default_gpu_layers)) > 0:
            env[vulkan_budget_key(str(prof.get("device") or ""))] = str(int(prof["rigel_vram_mib"]))
    return env


def startup_profile_key(entry: CatalogEntry) -> str:
    request_keys = {"temperature", "top_p", "top_k", "min_p", "repetition_penalty", "max_tokens", "stop_sequences"}
    return json.dumps({"path": str(entry.path), "projector": str(entry.projector_path),
                       "profile": {k: v for k, v in entry.effective_profile.items() if k not in request_keys}}, sort_keys=True)


class InferenceManager:
    """Manages a single primary llama-server process and its lifecycle states."""

    def __init__(
        self,
        cfg: AppConfig,
        *,
        data_dir: Path,
        logs_dir: Path,
        external_base_url: str | None = None,
    ) -> None:
        self.cfg = cfg
        self.backend = RigelCppBackend(cfg)
        self.data_dir = data_dir
        self.logs_dir = logs_dir
        self.pid_file = data_dir / "inference.pid"
        self.log_file = logs_dir / "inference.log"
        self.external_base_url = external_base_url

        self.state = ModelState.UNLOADED
        self.active_model: CatalogEntry | None = None
        self.active_props: dict[str, Any] = {}
        self.last_error: str = ""
        self.last_load_ms: float | None = None
        self.last_metrics: dict[str, Any] = {}
        self.last_activity_ts: float = time.monotonic()
        self.queue_depth: int = 0
        self.load_phase: str = ""
        self.loading_model_id: str = ""
        self.load_started_ts: float = 0.0

        self._lock = asyncio.Lock()
        self._active_startup_key = ""
        self.mtp_runtime_status = "off"
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_handle: Any = None
        self._active_cancel: asyncio.Event | None = None
        self._cancel_load_event: asyncio.Event | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._has_active_lease: Callable[[], bool] | None = None
        self._hashes_file = data_dir / "model_hashes.json"

        self.base_url = (
            external_base_url.rstrip("/")
            if external_base_url
            else f"http://{cfg.inference.host}:{cfg.inference.port}"
        )
        self.client = InferenceClient(self.base_url, timeout_s=cfg.inference.request_timeout_s)
        self._cleanup_stale_pid()

    def _cleanup_stale_pid(self) -> None:
        """Reap an orphan only when its saved process identity still matches."""
        if self.external_base_url or not self.pid_file.is_file():
            return
        try:
            saved = json.loads(self.pid_file.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                return  # Legacy numeric PID files contain insufficient ownership evidence.
            pid = saved.get("pid")
            if not isinstance(pid, int) or pid <= 1:
                return
            current = process_identity(pid)
            binary = self.backend.binary
            if current == saved and binary and current["executable"] == str(binary.resolve()):
                os.killpg(pid, signal.SIGTERM)
                time.sleep(0.1)
                if process_identity(pid) == saved:
                    os.killpg(pid, signal.SIGKILL)
        except Exception:
            pass
        finally:
            self.pid_file.unlink(missing_ok=True)

    def start_background_tasks(self) -> None:
        if self._idle_task is None and self.cfg.inference.idle_unload_s > 0:
            self._idle_task = asyncio.create_task(self._idle_watchdog())

    async def stop_background_tasks(self) -> None:
        if self._idle_task is not None:
            self._idle_task.cancel()
            try:
                await self._idle_task
            except asyncio.CancelledError:
                pass
            self._idle_task = None

    async def _idle_watchdog(self) -> None:
        while True:
            await asyncio.sleep(15)
            idle_s = self.cfg.inference.idle_unload_s
            if (
                idle_s > 0
                and self.state == ModelState.READY
                and (time.monotonic() - self.last_activity_ts) >= idle_s
                and not self._lock.locked()
                and not (self._has_active_lease and self._has_active_lease())
            ):
                await self.unload()

    def _is_proc_alive(self) -> bool:
        if self.external_base_url:
            return self.active_model is not None and self.state in (ModelState.READY, ModelState.GENERATING)
        return self._proc is not None and self._proc.poll() is None

    def _tail_log(self, lines: int = 25) -> str:
        if not self.log_file.is_file():
            return ""
        try:
            content = self.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(content[-lines:])
        except Exception:
            return ""

    def _resolve_model_sha256_sync(self, path: Path, cancel_ev: asyncio.Event | None) -> str:
        st = path.stat()
        key = str(path.resolve())
        cache: dict[str, Any] = {}
        if self._hashes_file.is_file():
            try:
                loaded = json.loads(self._hashes_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cache = loaded
            except Exception:
                cache = {}
        rec = cache.get(key)
        if (
            isinstance(rec, dict)
            and rec.get("size") == st.st_size
            and rec.get("mtime_ns") == st.st_mtime_ns
            and isinstance(rec.get("sha256"), str)
            and len(rec["sha256"]) == 64
        ):
            return rec["sha256"]

        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                if cancel_ev is not None and cancel_ev.is_set():
                    raise RuntimeError("Model loading cancelled by user")
                buf = fh.read(8 * 1024 * 1024)
                if not buf:
                    break
                h.update(buf)
        digest = h.hexdigest()
        cache[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
        try:
            self._hashes_file.parent.mkdir(parents=True, exist_ok=True)
            self._hashes_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
            os.chmod(self._hashes_file, 0o600)
        except OSError:
            pass
        return digest

    def capabilities(self) -> BackendCapabilities:
        return self.backend.capabilities()

    async def ensure_loaded(self, entry: CatalogEntry) -> None:
        """Load the target model (unloading any different active model first)."""
        self.load_phase = "Preparing model"
        self.loading_model_id = entry.id
        self.load_started_ts = time.monotonic()
        cancel_ev = asyncio.Event()
        self._cancel_load_event = cancel_ev

        try:
            self.load_phase = "Checking available memory"
            spec = speculation_settings(entry.effective_profile)
            if spec.mode != "off":
                if self.external_base_url:
                    raise ValueError("Hub cannot verify or reload startup-only MTP settings on an external inference server")
                validate_speculation_profile(entry, self.capabilities())
            if not entry.architecture_supported:
                self.state = ModelState.FAILED
                self.last_error = f"Architecture {entry.architecture!r} is not supported by Rigel.cpp"
                raise RuntimeError(self.last_error)

            if not entry.available and not bool(entry.effective_profile.get("allow_over_budget")):
                self.state = ModelState.FAILED
                self.last_error = entry.availability_note or (
                    f"{entry.label} exceeds available memory budget."
                )
                raise RuntimeError(self.last_error)

            if self.active_model and self.active_model.id == entry.id and self._is_proc_alive() and self._active_startup_key == startup_profile_key(entry):
                if await self.client.health():
                    self.state = ModelState.READY
                    self.load_phase = "Ready"
                    self.last_activity_ts = time.monotonic()
                    self.active_model = entry
                    return

            if self._proc is not None or self.active_model is not None:
                self.load_phase = "Unloading previous model"
            await self._unload_unlocked(cancel_active=False)

            if cancel_ev.is_set():
                self.state = ModelState.UNLOADED
                raise RuntimeError("Model loading cancelled by user")

            self.state = ModelState.LOADING
            self.load_phase = "Loading model"
            self.last_error = ""
            t0 = time.monotonic()

            if self.external_base_url:
                ok = await self.client.health()
                if not ok:
                    self.state = ModelState.FAILED
                    self.last_error = f"External inference server unreachable at {self.base_url}"
                    raise RuntimeError(self.last_error)
                self.active_model = entry
                self._active_startup_key = startup_profile_key(entry)
                self.active_props = (await self.client.props()) or {}
                self.last_load_ms = round((time.monotonic() - t0) * 1000.0, 1)
                self.state = ModelState.READY
                self.load_phase = "Ready"
                self.last_activity_ts = time.monotonic()
                return

            binary = self.backend.binary
            if not binary:
                self.state = ModelState.FAILED
                self.last_error = (
                    "llama-server executable not found. Build rigel.cpp or configure inference.binary_path."
                )
                raise RuntimeError(self.last_error)

            caps = await asyncio.to_thread(self.backend.validate_launch, entry)
            exp_src = str(entry.effective_profile.get("expert_source") or "").strip().lower()
            model_sha256 = ""
            if exp_src == "read":
                if not caps.supports_expert_source_read:
                    self.state = ModelState.FAILED
                    self.last_error = (
                        "Active llama-server binary lacks Rigel out-of-core expert_source support."
                    )
                    raise RuntimeError(self.last_error)
                self.load_phase = "Verifying model checksum"
                model_sha256 = await asyncio.to_thread(
                    self._resolve_model_sha256_sync, entry.path, cancel_ev
                )
                if spec.mode != "off" and model_sha256 != REFERENCE_SHA256:
                    raise ValueError("MTP runtime compatibility is unvalidated for this model checksum; use speculation off")

            if cancel_ev.is_set():
                self.state = ModelState.UNLOADED
                raise RuntimeError("Model loading cancelled by user")

            self.load_phase = "Initializing backend"
            args = build_llama_server_args(binary, entry, self.cfg, capabilities=caps)
            env = build_llama_server_env(entry, self.cfg, model_sha256=model_sha256)
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            self._log_handle = open(self.log_file, "wb")
            try:
                self._proc = subprocess.Popen(
                    args,
                    stdout=self._log_handle,
                    stderr=subprocess.STDOUT,
                    env=env,
                    start_new_session=True,
                )
                identity = process_identity(self._proc.pid)
                if identity:
                    self.pid_file.write_text(json.dumps(identity), encoding="utf-8")
                    os.chmod(self.pid_file, 0o600)
            except Exception as exc:
                self.state = ModelState.FAILED
                self.last_error = f"Failed to spawn llama-server: {exc}"
                self._close_log_handle()
                raise RuntimeError(self.last_error) from exc

            deadline = time.monotonic() + self.cfg.inference.startup_timeout_s
            while time.monotonic() < deadline:
                if cancel_ev.is_set():
                    await self._unload_unlocked(cancel_active=False)
                    self.state = ModelState.UNLOADED
                    self.last_error = "Model loading cancelled by user"
                    raise RuntimeError(self.last_error)
                if self._proc.poll() is not None:
                    code = self._proc.returncode
                    tail = self._tail_log()
                    await self._cleanup_dead_proc()
                    self.state = ModelState.FAILED
                    self.last_error = f"llama-server exited with code {code}.\n{tail}".strip()
                    raise RuntimeError(self.last_error)
                if (time.monotonic() - t0) > 2.5 and self.load_phase == "Initializing backend":
                    self.load_phase = "Preparing context"
                if await self.client.health():
                    self.active_model = entry
                    self._active_startup_key = startup_profile_key(entry)
                    self.mtp_runtime_status = "startup accepted; inference compatibility unverified" if spec.mode != "off" else "off"
                    self.active_props = (await self.client.props()) or {}
                    self.last_load_ms = round((time.monotonic() - t0) * 1000.0, 1)
                    self.state = ModelState.READY
                    self.load_phase = "Ready"
                    self.last_activity_ts = time.monotonic()
                    return
                await asyncio.sleep(0.4)

            await self._unload_unlocked(cancel_active=False)
            self.state = ModelState.FAILED
            self.last_error = f"Timed out loading {entry.filename} after {self.cfg.inference.startup_timeout_s}s"
            raise RuntimeError(self.last_error)
        except Exception as exc:
            self.last_error = str(exc)
            if self.state == ModelState.LOADING:
                await self._unload_unlocked(cancel_active=False)
                self.state = ModelState.FAILED
            raise
        finally:
            self._cancel_load_event = None
            if self.state != ModelState.LOADING:
                self.loading_model_id = ""
                if self.state != ModelState.READY:
                    self.load_phase = ""

    def _close_log_handle(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except Exception:
                pass
            self._log_handle = None

    async def _cleanup_dead_proc(self) -> None:
        self._proc = None
        self.active_model = None
        self.active_props = {}
        self._active_startup_key = ""
        self.mtp_runtime_status = "off"
        self.pid_file.unlink(missing_ok=True)
        self._close_log_handle()

    async def _unload_unlocked(self, *, cancel_active: bool = True) -> None:
        if self._proc is None and self.active_model is None:
            self.state = ModelState.UNLOADED
            return
        self.state = ModelState.UNLOADING
        if cancel_active and self._active_cancel is not None:
            self._active_cancel.set()

        if self._proc is not None and self._proc.poll() is None:
            pid = self._proc.pid
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.to_thread(self._proc.wait, 8)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await asyncio.to_thread(self._proc.wait)

        await self._cleanup_dead_proc()
        self.state = ModelState.UNLOADED

    async def unload(self) -> None:
        """Gracefully unload the active model."""
        if self._active_cancel is not None:
            self._active_cancel.set()
        async with self._lock:
            await self._unload_unlocked(cancel_active=False)

    def cancel_generation(self) -> bool:
        """Request immediate cancellation of the active inference stream."""
        if self._active_cancel is not None:
            self._active_cancel.set()
            return True
        return False

    def cancel_load(self) -> bool:
        """Abort an in-flight model loading sequence and terminate its starting server."""
        cancelled = False
        if self._cancel_load_event is not None:
            self._cancel_load_event.set()
            cancelled = True
        if self.state == ModelState.LOADING and self._proc is not None and self._proc.poll() is None:
            try:
                os.killpg(self._proc.pid, signal.SIGTERM)
                cancelled = True
            except ProcessLookupError:
                pass
        return cancelled

    def acquire_turn_lock(self):
        """Async context manager helper tracking queued inference requests."""
        manager = self

        class _TurnContext:
            async def __aenter__(self_ctx):
                manager.queue_depth += 1
                try:
                    await manager._lock.acquire()
                finally:
                    manager.queue_depth = max(0, manager.queue_depth - 1)
                cancel_ev = asyncio.Event()
                manager._active_cancel = cancel_ev
                return cancel_ev

            async def __aexit__(self_ctx, exc_type, exc, tb):
                manager._active_cancel = None
                if manager._is_proc_alive():
                    manager.state = ModelState.READY
                elif manager.state == ModelState.GENERATING:
                    manager.state = ModelState.FAILED
                manager.last_activity_ts = time.monotonic()
                manager._lock.release()

        return _TurnContext()

    def supports_native_tools(self) -> bool:
        caps = self.active_props.get("chat_template_caps") or {}
        return bool(caps.get("supports_tools"))

    def active_context_size(self) -> int:
        dgs = self.active_props.get("default_generation_settings") or {}
        if isinstance(dgs.get("n_ctx"), int) and dgs["n_ctx"] > 0:
            return int(dgs["n_ctx"])
        if self.active_model:
            return int(
                self.active_model.effective_profile.get("context")
                or self.cfg.inference.default_context
            )
        return self.cfg.inference.default_context

    def get_status(self) -> dict[str, Any]:
        # Detect unexpected crash while idle
        if self._proc is not None and self._proc.poll() is not None and self.state in (
            ModelState.READY,
            ModelState.GENERATING,
        ):
            code = self._proc.returncode
            self.last_error = f"Inference process crashed unexpectedly (exit {code}).\n{self._tail_log(15)}".strip()
            self.state = ModelState.FAILED
            self._proc = None
            self.active_model = None
            self.pid_file.unlink(missing_ok=True)
            self._close_log_handle()

        inspect_bin = self.backend.inspect_binary
        sys_mem = probe_system_memory(inspect_bin)
        rss_mib = read_process_rss_mib(self._proc.pid if self._proc else None)
        caps = self.capabilities()
        load_elapsed_ms = (
            round((time.monotonic() - self.load_started_ts) * 1000.0, 1)
            if self.state == ModelState.LOADING and self.load_started_ts > 0
            else None
        )
        return {
            "state": self.state.value,
            "load_phase": self.load_phase,
            "loading_model_id": self.loading_model_id,
            "load_elapsed_ms": load_elapsed_ms,
            "active_model": self.active_model.to_dict() if self.active_model else None,
            "active_context": self.active_context_size() if self.active_model else None,
            "native_tools_supported": self.supports_native_tools() if self.active_model else False,
            "reasoning_capabilities": (
                self.active_model.reasoning_capabilities(self.active_props) if self.active_model else None
            ),
            "modalities": self.active_props.get("modalities") or {},
            "load_time_ms": self.last_load_ms,
            "process_rss_mib": rss_mib,
            "queue_depth": self.queue_depth,
            "last_error": self.last_error,
            "last_metrics": self.last_metrics,
            "mtp_runtime_status": self.mtp_runtime_status,
            "system_memory": sys_mem,
            "binary_found": bool(caps.binary_found),
            "backend_capabilities": caps.to_dict(),
            "backend_provenance": self.backend.provenance() if not self.external_base_url else {"status": "external", "reason": "External server build and model identity are not managed by this Hub"},
        }
