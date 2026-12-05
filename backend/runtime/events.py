"""Execution lifecycle states, readable status labels, and structured diagnostics."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ExecutionState(str, Enum):
    """Explicit lifecycle states for a single agent orchestration turn."""

    IDLE = "IDLE"
    ANALYZING = "ANALYZING"
    PREPARING_TOOL = "PREPARING_TOOL"
    VALIDATING_TOOL = "VALIDATING_TOOL"
    EXECUTING_TOOL = "EXECUTING_TOOL"
    COLLECTING_ARTIFACTS = "COLLECTING_ARTIFACTS"
    CONTINUING_GENERATION = "CONTINUING_GENERATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


def readable_status_for_state(
    state: ExecutionState,
    *,
    tool_name: str = "",
    arguments: dict[str, Any] | None = None,
    detail: str = "",
) -> str:
    """Return a concise, accurate human-readable status label for frontend display."""
    if state in (ExecutionState.ANALYZING, ExecutionState.PREPARING_TOOL, ExecutionState.VALIDATING_TOOL):
        if detail == "verifying_result":
            return "Verifying result"
        return "Preparing"
    if state == ExecutionState.EXECUTING_TOOL:
        if tool_name in ("web_search", "search_news", "search_academic", "open_url", "find_in_page"):
            return "Searching"
        if tool_name == "plot_function":
            return "Creating visualization"
        if tool_name in ("create_file", "export_files"):
            return "Generating file"
        if tool_name == "python_execute":
            code = str((arguments or {}).get("code") or "")
            if "plt." in code or "subplots(" in code or "savefig(" in code:
                return "Creating visualization"
            return "Running Python"
        if tool_name in ("calculate", "solve_equation", "differentiate", "integrate", "matrix_operation", "physics_calculate"):
            return "Verifying result"
        return "Preparing"
    if state == ExecutionState.COLLECTING_ARTIFACTS:
        return "Verifying result"
    if state == ExecutionState.CONTINUING_GENERATION:
        if detail == "verifying_result":
            return "Verifying result"
        return "Preparing"
    if state == ExecutionState.COMPLETED:
        return "Completed"
    if state == ExecutionState.FAILED:
        return "Failed"
    if state == ExecutionState.CANCELLED:
        return "Cancelled"
    return "Preparing"


@dataclass
class ToolCallLifecycle:
    """Explicit lifecycle distinction between proposed, validated, executing, and completed calls."""

    call_uid: str
    tool_name: str
    source: str  # "native" | "fallback" | "deterministic" | "approved"
    stage: str = "proposed"  # proposed | validated | rejected | executing | succeeded | failed
    arguments: dict[str, Any] = field(default_factory=dict)
    artifact_ids: list[int] = field(default_factory=list)
    error: str = ""


def _redact_args_summary(arguments: dict[str, Any]) -> dict[str, Any]:
    """Summarize validated tool arguments for diagnostics without logging large payloads or secrets."""
    summary: dict[str, Any] = {}
    for k, v in (arguments or {}).items():
        kl = str(k).lower()
        if any(s in kl for s in ("password", "secret", "token", "key", "auth", "cookie")):
            summary[k] = "<redacted>"
        elif isinstance(v, str):
            summary[k] = f"<str:{len(v)} chars>" if len(v) > 200 else v
        elif isinstance(v, list):
            summary[k] = v[:10] if len(v) <= 10 else f"<list:{len(v)} items>"
        elif isinstance(v, dict):
            summary[k] = f"<dict:{len(v)} keys>"
        else:
            summary[k] = v
    return summary


@dataclass
class ToolExecutionRecord:
    """Structured diagnostic record for a single actual tool execution."""

    tool_name: str
    validated_arguments: dict[str, Any]
    execution_start: float
    execution_duration_ms: float
    execution_status: str  # "succeeded" | "failed" | "rejected"
    exit_code: int | None = None
    artifact_ids: list[int] = field(default_factory=list)
    call_uid: str = ""
    source: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_uid": self.call_uid,
            "source": self.source,
            "tool_name": self.tool_name,
            "validated_arguments": _redact_args_summary(self.validated_arguments),
            "execution_start": round(self.execution_start, 3),
            "execution_duration_ms": round(self.execution_duration_ms, 1),
            "execution_status": self.execution_status,
            "exit_code": self.exit_code,
            "artifact_ids": list(self.artifact_ids),
        }


@dataclass
class ExecutionDiagnostics:
    """Turn-level structured execution diagnostics (never includes secrets)."""

    request_id: str
    conversation_id: int
    selected_model: str
    started_at: float = field(default_factory=time.time)
    tool_executions: list[ToolExecutionRecord] = field(default_factory=list)
    recovery_attempts: int = 0
    completion_validation_status: str = "pending"  # pending | passed | failed | skipped
    completion_missing_items: list[str] = field(default_factory=list)
    fake_prose_detected: bool = False

    def record_execution(
        self,
        *,
        call_uid: str,
        source: str,
        tool_name: str,
        arguments: dict[str, Any],
        started_wall: float,
        duration_ms: float,
        is_error: bool,
        exit_code: int | None = None,
        artifact_ids: list[int] | None = None,
        rejected: bool = False,
    ) -> None:
        status = "rejected" if rejected else ("failed" if is_error else "succeeded")
        self.tool_executions.append(
            ToolExecutionRecord(
                call_uid=call_uid,
                source=source,
                tool_name=tool_name,
                validated_arguments=dict(arguments or {}),
                execution_start=started_wall,
                execution_duration_ms=duration_ms,
                execution_status=status,
                exit_code=exit_code,
                artifact_ids=list(artifact_ids or []),
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "conversation_id": self.conversation_id,
            "selected_model": self.selected_model,
            "tool_executions": [t.to_dict() for t in self.tool_executions],
            "recovery_attempts": self.recovery_attempts,
            "completion_validation_status": self.completion_validation_status,
            "completion_missing_items": list(self.completion_missing_items),
            "fake_prose_detected": self.fake_prose_detected,
        }
