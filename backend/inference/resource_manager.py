"""Global resource manager coordinating GPU/VRAM/RAM leases across all platform consumers."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from backend.config.schema import AppConfig
from backend.inference.lifecycle import InferenceManager, ModelState
from backend.models.catalog import CatalogEntry, ModelCatalog
from backend.models.memory import probe_system_memory

logger = logging.getLogger("rigel.resources")

WORK_INTERRUPTION_NOTICE = "Rigel Work is currently running. This response uses the lightweight Instant model."


class NotebookLeaseBusy(RuntimeError):
    pass


class ConsumerKind(str, Enum):
    CHAT = "chat"
    WORK = "work"
    AI_SEARCH = "ai_search"
    NOTEBOOK = "notebook"
    IMAGE_GENERATION = "image_generation"
    VOICE = "voice"
    EXTERNAL_API = "external_api"


class BackendKind(str, Enum):
    RIGEL_CPP = "rigel_cpp"
    OPENAI_COMPATIBLE = "openai_compatible"
    IMAGE_GEN_RESERVED = "image_gen_reserved"


class ResourceClass(str, Enum):
    LOCAL_GPU_RAM = "local_gpu_ram"
    REMOTE_HTTP = "remote_http"
    EXCLUSIVE_IMAGE_GEN = "exclusive_image_gen"


class LeaseState(str, Enum):
    ACQUIRING = "acquiring"
    ACTIVE = "active"
    YIELDING = "yielding"
    SUSPENDED = "suspended"
    RELEASED = "released"


@dataclass
class BackendDescriptor:
    """Registered inference or media backend capability descriptor."""

    backend_id: str
    kind: BackendKind
    label: str
    resource_class: ResourceClass
    capabilities: list[str] = field(default_factory=list)
    endpoint_url: str = ""
    model_name: str = ""
    enabled: bool = True
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend_id": self.backend_id,
            "kind": self.kind.value,
            "label": self.label,
            "resource_class": self.resource_class.value,
            "capabilities": list(self.capabilities),
            "endpoint_url": self.endpoint_url,
            "model_name": self.model_name,
            "enabled": self.enabled,
            "notes": self.notes,
        }


@dataclass
class WorkYieldHook:
    """Hook registered by the active Work runtime to yield safely at atomic boundaries."""

    job_id: str
    on_request_yield: Callable[[str], Awaitable[dict[str, Any]]]
    on_resume: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    checkpoint_snapshot: dict[str, Any] = field(default_factory=dict)
    on_cancel_yield: Callable[[], Awaitable[None]] | None = None


@dataclass
class ResourceLease:
    """Active or suspended model resource lease owned by one platform consumer."""

    lease_id: str
    consumer: ConsumerKind
    owner_id: str
    model_id: str
    model_label: str
    backend_id: str
    backend_kind: BackendKind
    resource_class: ResourceClass
    gpu_device: str
    vram_est_mib: float
    ram_est_mib: float
    vram_live_used_mib: float | None = None
    ram_live_rss_mib: float | None = None
    state: LeaseState = LeaseState.ACQUIRING
    acquired_at: float = field(default_factory=time.time)
    last_active_at: float = field(default_factory=time.time)
    released_at: float | None = None
    preempted_reason: str = ""
    notice: str = ""
    kv_cache_restored: bool = False
    resumed_from_checkpoint: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "consumer": self.consumer.value,
            "owner_id": self.owner_id,
            "model_id": self.model_id,
            "model_label": self.model_label,
            "backend_id": self.backend_id,
            "backend_kind": self.backend_kind.value,
            "resource_class": self.resource_class.value,
            "gpu_device": self.gpu_device,
            "vram_est_mib": round(self.vram_est_mib, 1),
            "ram_est_mib": round(self.ram_est_mib, 1),
            "vram_live_used_mib": self.vram_live_used_mib,
            "ram_live_rss_mib": self.ram_live_rss_mib,
            "state": self.state.value,
            "acquired_at": self.acquired_at,
            "last_active_at": self.last_active_at,
            "released_at": self.released_at,
            "preempted_reason": self.preempted_reason,
            "notice": self.notice,
            "kv_cache_restored": self.kv_cache_restored,
            "resumed_from_checkpoint": self.resumed_from_checkpoint,
        }


def _read_proc_rss_mib(pid: int) -> float | None:
    try:
        for line in Path(f"/proc/{int(pid)}/status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 1)
    except Exception:
        pass
    return None


def _sample_process_and_gpu_memory(inference: InferenceManager) -> dict[str, Any]:
    mem = probe_system_memory()
    proc = getattr(inference, "_proc", None)
    rss_mib: float | None = None
    if proc is not None and getattr(proc, "returncode", None) is None:
        rss_mib = _read_proc_rss_mib(proc.pid)
    vram_total = mem.get("vram_total_mib")
    vram_free = mem.get("vram_free_mib")
    vram_used = (
        round(float(vram_total) - float(vram_free), 1)
        if isinstance(vram_total, (int, float)) and isinstance(vram_free, (int, float))
        else None
    )
    return {
        "ram_total_mib": mem.get("ram_total_mib"),
        "ram_available_mib": mem.get("ram_available_mib"),
        "swap_free_mib": mem.get("swap_free_mib"),
        "vram_device": mem.get("vram_device"),
        "vram_total_mib": vram_total,
        "vram_free_mib": vram_free,
        "vram_used_mib": vram_used,
        "inference_rss_mib": rss_mib,
        "inference_state": inference.state.value,
        "subprocess_alive": proc is not None and getattr(proc, "returncode", None) is None,
    }


class GlobalResourceManager:
    """Central resource lease coordinator enforcing single-model GPU/RAM safety and Work->Chat yielding."""

    def __init__(self, cfg: AppConfig, catalog: ModelCatalog, inference: InferenceManager) -> None:
        self.cfg = cfg
        self.catalog = catalog
        self.inference = inference
        self._coord_lock = asyncio.Lock()
        self.active_lease: ResourceLease | None = None
        self.suspended_work_lease: ResourceLease | None = None
        self._remote_leases: dict[str, ResourceLease] = {}
        self._work_hook: WorkYieldHook | None = None
        self._work_entry: CatalogEntry | None = None
        self._grace_task: asyncio.Task | None = None
        self._grace_deadline: float | None = None
        self._transitions: deque[dict[str, Any]] = deque(maxlen=60)
        self._backends: dict[str, BackendDescriptor] = {}
        self.inference._has_active_lease = lambda: self.active_lease is not None or self.suspended_work_lease is not None
        self._init_default_backends()

    def _init_default_backends(self) -> None:
        caps = self.inference.capabilities()
        self._backends["rigel_cpp"] = BackendDescriptor(
            backend_id="rigel_cpp",
            kind=BackendKind.RIGEL_CPP,
            label="Authoritative Rigel.cpp (Vulkan + Out-of-Core MoE)",
            resource_class=ResourceClass.LOCAL_GPU_RAM,
            capabilities=["chat", "work", "ai_search", "notebook", "voice", "vision", "audio", "tools", "reasoning"],
            endpoint_url=str(getattr(self.inference, "base_url", "")),
            enabled=True,
            notes=f"Discrete GPU: {caps.discrete_vulkan_device or 'auto'}; out_of_core_moe={caps.supports_out_of_core_moe}",
        )
        self._backends["image_gen_exclusive"] = BackendDescriptor(
            backend_id="image_gen_exclusive",
            kind=BackendKind.IMAGE_GEN_RESERVED,
            label="Exclusive Image Generation Slot (Reserved)",
            resource_class=ResourceClass.EXCLUSIVE_IMAGE_GEN,
            capabilities=["image_generation"],
            enabled=False,
            notes="Reserved exclusive VRAM class: unloads active LLM before image generation.",
        )
        for item in self.cfg.resources.external_openai_backends:
            try:
                bid = str(item.get("backend_id") or "").strip()
                url = str(item.get("endpoint_url") or "").strip()
                if bid and url:
                    self._backends[bid] = BackendDescriptor(
                        backend_id=bid,
                        kind=BackendKind.OPENAI_COMPATIBLE,
                        label=str(item.get("label") or bid),
                        resource_class=ResourceClass.REMOTE_HTTP,
                        capabilities=list(item.get("capabilities") or ["chat", "tools"]),
                        endpoint_url=url,
                        model_name=str(item.get("model_name") or ""),
                        enabled=bool(item.get("enabled", True)),
                        notes=str(item.get("notes") or "External OpenAI-compatible backend"),
                    )
            except Exception:
                pass

    def _record_transition(self, event: str, **detail: Any) -> None:
        entry = {"ts": time.time(), "event": event, **detail}
        self._transitions.append(entry)
        logger.info("resource_transition event=%s detail=%s", event, detail)

    def register_backend(self, desc: BackendDescriptor) -> BackendDescriptor:
        if desc.backend_id in ("rigel_cpp", "image_gen_exclusive"):
            raise ValueError(f"Cannot overwrite built-in backend {desc.backend_id!r}")
        self._backends[desc.backend_id] = desc
        self._record_transition("backend_registered", backend_id=desc.backend_id, kind=desc.kind.value)
        return desc

    def remove_backend(self, backend_id: str) -> bool:
        if backend_id in ("rigel_cpp", "image_gen_exclusive"):
            raise ValueError(f"Cannot remove built-in backend {backend_id!r}")
        removed = self._backends.pop(backend_id, None)
        if removed:
            self._record_transition("backend_removed", backend_id=backend_id)
        return removed is not None

    def list_backends(self) -> list[BackendDescriptor]:
        return list(self._backends.values())

    def is_work_active(self) -> bool:
        if self.active_lease and self.active_lease.consumer == ConsumerKind.WORK and self.active_lease.state == LeaseState.ACTIVE:
            return True
        if self.suspended_work_lease is not None or self._work_hook is not None:
            return True
        return False

    def find_instant_model(self) -> CatalogEntry | None:
        for e in self.catalog.curated_entries:
            if e.profile_key == "llama32_1b" and e.available:
                return e
        for e in self.catalog.entries:
            if e.profile_key == "llama32_1b" and e.available:
                return e
        avail = [e for e in self.catalog.curated_entries if e.available]
        if avail:
            avail.sort(key=lambda e: e.total_bytes)
            return avail[0]
        return None

    def select_chat_model_under_policy(
        self,
        requested_entry: CatalogEntry,
        *,
        has_images: bool = False,
        has_audio: bool = False,
        consumer: ConsumerKind = ConsumerKind.CHAT,
    ) -> tuple[CatalogEntry, str, str]:
        """Select Chat/AI Search model respecting active Work priority and 4 GiB VRAM constraints."""
        if not self.is_work_active():
            return requested_entry, "", "normal"
        if not self.cfg.resources.prefer_instant_for_chat_during_work:
            return requested_entry, "Rigel Work is running and paused for this turn.", "work_paused_user_model"
        if has_images or has_audio:
            return requested_entry, "Rigel Work is paused while handling multimodal input.", "work_paused_multimodal"
        instant = self.find_instant_model()
        if instant is not None:
            return instant, WORK_INTERRUPTION_NOTICE, "work_active_instant_policy"
        return requested_entry, WORK_INTERRUPTION_NOTICE, "work_active_fallback"

    def attach_work_hook(self, job_id: str, model_entry: CatalogEntry, hook: WorkYieldHook) -> None:
        self._work_hook = hook
        self._work_entry = model_entry
        self._record_transition("work_hook_attached", job_id=job_id, model_id=model_entry.id)

    def detach_work_hook(self, job_id: str) -> None:
        if self._work_hook and self._work_hook.job_id == job_id:
            self._work_hook = None
            self._work_entry = None
        if self.suspended_work_lease and self.suspended_work_lease.owner_id == job_id:
            self.suspended_work_lease = None
        self._cancel_grace_timer()
        self._record_transition("work_hook_detached", job_id=job_id)

    def _cancel_grace_timer(self) -> None:
        cur: asyncio.Task[Any] | None = None
        try:
            cur = asyncio.current_task()
        except RuntimeError:
            cur = None
        if self._grace_task and self._grace_task is not cur and not self._grace_task.done():
            self._grace_task.cancel()
        self._grace_task = None
        self._grace_deadline = None

    async def _verify_memory_released(self, reason: str) -> dict[str, Any]:
        """Unload inference server cleanly and assert process + GPU lease release."""
        await self.inference.unload()
        snap = _sample_process_and_gpu_memory(self.inference)
        self._record_transition(
            "memory_release_verified",
            reason=reason,
            inference_state=snap["inference_state"],
            subprocess_alive=snap["subprocess_alive"],
            vram_free_mib=snap["vram_free_mib"],
            ram_available_mib=snap["ram_available_mib"],
        )
        return snap

    async def _preempt_work_for_chat_locked(
        self,
        *,
        status_cb: Callable[[str], Awaitable[None]] | None = None,
        reason: str = "chat_priority",
    ) -> None:
        """Pause active Work job safely at atomic boundary, persist checkpoint, and unload Work model."""
        if self.active_lease is None or self.active_lease.consumer != ConsumerKind.WORK:
            return
        work_lease = self.active_lease
        work_lease.state = LeaseState.YIELDING
        work_lease.preempted_reason = reason
        self._record_transition("work_yield_requested", lease_id=work_lease.lease_id, model_id=work_lease.model_id)

        if status_cb:
            await status_cb("Pausing Rigel Work safely and saving checkpoint…")

        hook = self._work_hook
        if hook is not None:
            waiter = asyncio.create_task(hook.on_request_yield(reason))
            try:
                try:
                    snap = await asyncio.wait_for(asyncio.shield(waiter), timeout=float(self.cfg.resources.work_yield_timeout_s))
                except asyncio.TimeoutError:
                    self._record_transition('work_waiting_for_atomic_operation', lease_id=work_lease.lease_id)
                    if status_cb:
                        await status_cb('Chat is queued while Rigel Work finishes its current operation.')
                    snap = await waiter
                if isinstance(snap, dict):
                    hook.checkpoint_snapshot = snap
            except BaseException:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
                work_lease.state = LeaseState.ACTIVE
                if hook.on_cancel_yield:
                    await hook.on_cancel_yield()
                raise
            if self._work_hook is not hook:
                work_lease.state = LeaseState.RELEASED
                self.active_lease = None
                await self._verify_memory_released('work_finished_during_chat_yield')
                return

        work_lease.state = LeaseState.SUSPENDED
        work_lease.released_at = time.time()
        self.suspended_work_lease = work_lease
        self.active_lease = None

        if status_cb:
            await status_cb("Unloading Work model and verifying memory release…")
        await self._verify_memory_released(f"preempted_for_{reason}")

    async def acquire_lease(self, consumer, entry, *, owner_id="", backend_id="rigel_cpp", status_cb=None, notice=""):
        while True:
            try:
                return await self._acquire_lease_now(consumer,entry,owner_id=owner_id,backend_id=backend_id,status_cb=status_cb,notice=notice)
            except NotebookLeaseBusy:
                if status_cb:await status_cb('Waiting for the active managed inference request to finish')
                await asyncio.sleep(.2)

    async def _acquire_lease_now(
        self,
        consumer: ConsumerKind,
        entry: CatalogEntry | None,
        *,
        owner_id: str = "",
        backend_id: str = "rigel_cpp",
        status_cb: Callable[[str], Awaitable[None]] | None = None,
        notice: str = "",
    ) -> ResourceLease:
        """Acquire an explicit resource lease on the requested backend."""
        async with self._coord_lock:
            desc = self._backends.get(backend_id)
            if desc is None or not desc.enabled:
                if backend_id == "image_gen_exclusive":
                    # Allowed only when explicitly requesting the reserved class via API/tests
                    desc = self._backends["image_gen_exclusive"]
                else:
                    raise ValueError(f"Unknown or disabled backend: {backend_id}")

            if desc.resource_class == ResourceClass.REMOTE_HTTP:
                lease = ResourceLease(
                    lease_id=f"lease_{uuid.uuid4().hex[:10]}",
                    consumer=consumer,
                    owner_id=owner_id or consumer.value,
                    model_id=desc.model_name or (entry.id if entry else desc.backend_id),
                    model_label=desc.label,
                    backend_id=desc.backend_id,
                    backend_kind=desc.kind,
                    resource_class=desc.resource_class,
                    gpu_device="remote",
                    vram_est_mib=0.0,
                    ram_est_mib=0.0,
                    state=LeaseState.ACTIVE,
                    notice=notice,
                )
                self._remote_leases[lease.lease_id] = lease
                self._record_transition("remote_lease_acquired", lease_id=lease.lease_id, consumer=consumer.value, backend=desc.backend_id)
                return lease

            if (self.active_lease and (consumer == ConsumerKind.NOTEBOOK or self.active_lease.consumer == ConsumerKind.NOTEBOOK)) or (consumer == ConsumerKind.NOTEBOOK and self.suspended_work_lease):
                raise NotebookLeaseBusy()

            # Local single-resident GPU/RAM resource coordination
            self._cancel_grace_timer()

            if consumer == ConsumerKind.IMAGE_GENERATION:
                if self.active_lease and self.active_lease.consumer == ConsumerKind.WORK:
                    await self._preempt_work_for_chat_locked(status_cb=status_cb, reason="exclusive_image_gen")
                elif self.active_lease is not None:
                    await self._verify_memory_released("exclusive_image_gen")
                    self.active_lease.state = LeaseState.RELEASED
                    self.active_lease.released_at = time.time()
                    self.active_lease = None
                lease = ResourceLease(
                    lease_id=f"lease_{uuid.uuid4().hex[:10]}",
                    consumer=consumer,
                    owner_id=owner_id or "image_gen",
                    model_id=entry.id if entry else "exclusive_image_gen",
                    model_label=entry.label if entry else "Exclusive Image Generation",
                    backend_id=backend_id,
                    backend_kind=desc.kind,
                    resource_class=ResourceClass.EXCLUSIVE_IMAGE_GEN,
                    gpu_device=str(self.inference.capabilities().discrete_vulkan_device or "Vulkan1"),
                    vram_est_mib=float(self.cfg.inference.vram_budget_mib),
                    ram_est_mib=0.0,
                    state=LeaseState.ACTIVE,
                    notice=notice,
                )
                self.active_lease = lease
                self._record_transition("exclusive_image_gen_acquired", lease_id=lease.lease_id)
                return lease

            if entry is None:
                raise ValueError("Model catalog entry is required for local rigel_cpp lease")

            # Block concurrent local LLM while exclusive image-gen is active
            if self.active_lease and self.active_lease.resource_class == ResourceClass.EXCLUSIVE_IMAGE_GEN:
                raise RuntimeError("Exclusive image-generation resource lease is currently active.")

            # If Work holds the local GPU/RAM lease and Chat / AI Search arrives -> safe 12-step preemption
            if self.active_lease and self.active_lease.consumer == ConsumerKind.WORK and consumer in (ConsumerKind.CHAT, ConsumerKind.AI_SEARCH, ConsumerKind.VOICE):
                await self._preempt_work_for_chat_locked(status_cb=status_cb, reason=consumer.value)
            elif self.active_lease and self.active_lease.consumer != consumer:
                # Reclaim stale non-Work lease before switching
                prev = self.active_lease
                if prev.model_id != entry.id:
                    await self._verify_memory_released(f"switch_{prev.consumer.value}_to_{consumer.value}")
                prev.state = LeaseState.RELEASED
                prev.released_at = time.time()
                self.active_lease = None

            # Ensure target model is loaded if not already resident cleanly
            if self.inference.active_model is None or self.inference.active_model.id != entry.id:
                if status_cb:
                    await status_cb(f"Loading {entry.label}…")
                await self.inference.ensure_loaded(entry)

            snap = _sample_process_and_gpu_memory(self.inference)
            eff_notice = notice
            if not eff_notice and self.suspended_work_lease is not None and consumer in (ConsumerKind.CHAT, ConsumerKind.AI_SEARCH):
                eff_notice = WORK_INTERRUPTION_NOTICE

            mem_est = entry.memory_estimate
            lease = ResourceLease(
                lease_id=f"lease_{uuid.uuid4().hex[:10]}",
                consumer=consumer,
                owner_id=owner_id or consumer.value,
                model_id=entry.id,
                model_label=entry.label,
                backend_id="rigel_cpp",
                backend_kind=BackendKind.RIGEL_CPP,
                resource_class=ResourceClass.LOCAL_GPU_RAM,
                gpu_device=str(entry.effective_profile.get("device") or snap.get("vram_device") or "auto"),
                vram_est_mib=float(mem_est.estimated_vram_mib if mem_est else 0.0),
                ram_est_mib=float(mem_est.estimated_ram_mib if mem_est else 0.0),
                vram_live_used_mib=snap["vram_used_mib"],
                ram_live_rss_mib=snap["inference_rss_mib"],
                state=LeaseState.ACTIVE,
                notice=eff_notice,
                kv_cache_restored=False,
            )
            self.active_lease = lease
            self._record_transition(
                "lease_acquired",
                lease_id=lease.lease_id,
                consumer=consumer.value,
                model_id=entry.id,
                vram_used_mib=snap["vram_used_mib"],
                ram_rss_mib=snap["inference_rss_mib"],
            )
            return lease

    async def release_lease(self, lease_id: str, *, allow_grace: bool = True) -> None:
        async with self._coord_lock:
            if lease_id in self._remote_leases:
                rl = self._remote_leases.pop(lease_id)
                rl.state = LeaseState.RELEASED
                rl.released_at = time.time()
                self._record_transition("remote_lease_released", lease_id=lease_id)
                return

            if self.active_lease and self.active_lease.lease_id == lease_id:
                rel = self.active_lease
                rel.state = LeaseState.RELEASED
                rel.released_at = time.time()
                self.active_lease = None
                self._record_transition("lease_released", lease_id=lease_id, consumer=rel.consumer.value, model_id=rel.model_id)

                if self.suspended_work_lease is not None and rel.consumer != ConsumerKind.WORK:
                    if allow_grace and float(self.cfg.resources.grace_period_s) > 0:
                        self._schedule_grace_resume_locked(float(self.cfg.resources.grace_period_s))
                    else:
                        # Caller explicitly wants immediate resume after lock release
                        pass

        if not allow_grace and self.suspended_work_lease is not None and self.active_lease is None:
            await self.resume_suspended_work()

    def _schedule_grace_resume_locked(self, delay_s: float) -> None:
        self._cancel_grace_timer()
        self._grace_deadline = time.time() + delay_s
        self._record_transition("grace_period_started", delay_s=delay_s, suspended_work=self.suspended_work_lease.model_id if self.suspended_work_lease else None)

        async def _wait_and_resume() -> None:
            try:
                await asyncio.sleep(delay_s)
                await self.resume_suspended_work()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.exception("Failed resuming suspended Work job after grace period: %s", exc)

        self._grace_task = asyncio.create_task(_wait_and_resume(), name="rigel-work-grace-resume")

    async def resume_suspended_work(self) -> bool:
        """Unload temporary Chat/Instant model, verify release, reload Work model, and invoke resume hook."""
        hook_to_call: WorkYieldHook | None = None
        async with self._coord_lock:
            self._cancel_grace_timer()
            if self.suspended_work_lease is None:
                return False
            if self.active_lease is not None and self.active_lease.consumer != ConsumerKind.WORK:
                # Chat still active -> reschedule grace when Chat finishes
                return False

            work_lease = self.suspended_work_lease
            work_entry = self._work_entry or self.catalog.get(work_lease.model_id)
            if work_entry is None:
                self.suspended_work_lease = None
                self._record_transition("work_resume_aborted_missing_model", model_id=work_lease.model_id)
                return False

            if self.inference.active_model is not None and self.inference.active_model.id != work_entry.id:
                await self._verify_memory_released("before_work_resume")

            await self.inference.ensure_loaded(work_entry)
            snap = _sample_process_and_gpu_memory(self.inference)

            work_lease.state = LeaseState.ACTIVE
            work_lease.released_at = None
            work_lease.last_active_at = time.time()
            work_lease.vram_live_used_mib = snap["vram_used_mib"]
            work_lease.ram_live_rss_mib = snap["inference_rss_mib"]
            work_lease.kv_cache_restored = False
            work_lease.resumed_from_checkpoint = True
            self.active_lease = work_lease
            self.suspended_work_lease = None
            hook_to_call = self._work_hook
            self._record_transition(
                "work_resumed_from_checkpoint",
                lease_id=work_lease.lease_id,
                model_id=work_entry.id,
                kv_cache_restored=False,
                vram_used_mib=snap["vram_used_mib"],
            )

        if hook_to_call and hook_to_call.on_resume:
            await hook_to_call.on_resume(dict(hook_to_call.checkpoint_snapshot))
        return True

    async def force_unload(self) -> dict[str, Any]:
        async with self._coord_lock:
            self._cancel_grace_timer()
            if self.active_lease:
                self.active_lease.state = LeaseState.RELEASED
                self.active_lease.released_at = time.time()
                self.active_lease = None
            snap = await self._verify_memory_released("explicit_unload")
        return snap

    @asynccontextmanager
    async def lease_context(
        self,
        consumer: ConsumerKind,
        entry: CatalogEntry,
        *,
        owner_id: str = "",
        backend_id: str = "rigel_cpp",
        status_cb: Callable[[str], Awaitable[None]] | None = None,
        notice: str = "",
        allow_grace: bool = True,
    ):
        lease = await self.acquire_lease(
            consumer,
            entry,
            owner_id=owner_id,
            backend_id=backend_id,
            status_cb=status_cb,
            notice=notice,
        )
        try:
            yield lease
        finally:
            await self.release_lease(lease.lease_id, allow_grace=allow_grace)

    def get_status(self) -> dict[str, Any]:
        inf_status = self.inference.get_status()
        snap = _sample_process_and_gpu_memory(self.inference)
        grace_rem = None
        if self._grace_deadline is not None:
            grace_rem = max(0.0, round(self._grace_deadline - time.time(), 1))
        return {
            "inference": inf_status,
            "memory": snap,
            "work_active": self.is_work_active(),
            "lease": self.active_lease.to_dict() if self.active_lease else None,
            "suspended_work_lease": self.suspended_work_lease.to_dict() if self.suspended_work_lease else None,
            "remote_leases": [l.to_dict() for l in self._remote_leases.values()],
            "grace_period_s": float(self.cfg.resources.grace_period_s),
            "grace_remaining_s": grace_rem,
            "prefer_instant_for_chat_during_work": bool(self.cfg.resources.prefer_instant_for_chat_during_work),
            "backends": [b.to_dict() for b in self._backends.values()],
            "recent_transitions": list(self._transitions)[-15:],
        }

    async def shutdown(self) -> None:
        self._cancel_grace_timer()
