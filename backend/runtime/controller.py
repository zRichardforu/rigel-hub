"""Centralized ToolExecutionController reusable across Chat and future Work runtimes."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from backend.tools.intent import RoutingDecision
from backend.tools.protocol import ParsedToolCall
from backend.tools.registry import ToolContext, ToolExecutionResult, ToolRegistry
from .completion_validator import CompletionValidator, DeliverableExpectation, ValidationOutcome
from .events import ExecutionDiagnostics, ExecutionState, ToolCallLifecycle, readable_status_for_state


@dataclass
class RuntimeCallbacks:
    """Transport-agnostic callbacks invoked during runtime orchestration."""

    on_state: Callable[[ExecutionState, str, str], Awaitable[None]] | None = None
    on_tool_call: Callable[[ToolCallLifecycle, str], Awaitable[None]] | None = None
    on_tool_result: Callable[[str, str, ToolExecutionResult, str], Awaitable[None]] | None = None
    on_sources: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None
    on_artifacts: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None


class ToolExecutionController:
    """Coordinates validated tool execution, lifecycle tracking, diagnostics, and completion checks."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        tool_ctx: ToolContext,
        diagnostics: ExecutionDiagnostics,
        callbacks: RuntimeCallbacks | None = None,
    ) -> None:
        self.registry = registry
        self.tool_ctx = tool_ctx
        self.diagnostics = diagnostics
        self.callbacks = callbacks or RuntimeCallbacks()
        self.state = ExecutionState.ANALYZING
        self.lifecycles: list[ToolCallLifecycle] = []
        self.tool_exec_records: list[tuple[str, ToolExecutionResult]] = []
        self.total_tools_ms: float = 0.0

    async def set_state(
        self,
        next_state: ExecutionState,
        detail: str = "",
        *,
        tool_name: str = "",
        arguments: dict[str, Any] | None = None,
    ) -> str:
        self.state = next_state
        readable = readable_status_for_state(
            next_state, tool_name=tool_name, arguments=arguments, detail=detail
        )
        if self.callbacks.on_state is not None:
            await self.callbacks.on_state(next_state, detail, readable)
        return readable

    async def execute_validated_call(
        self,
        *,
        call_uid: str,
        name: str,
        arguments: dict[str, Any],
        source: str,
        approval_status: str = "auto",
        allowed_categories: set[str] | None = None,
    ) -> tuple[int, ToolExecutionResult]:
        lifecycle = ToolCallLifecycle(
            call_uid=call_uid,
            tool_name=name,
            source=source,
            stage="validated" if allowed_categories is None else "rejected",
            arguments=dict(arguments or {}),
        )
        self.lifecycles.append(lifecycle)
        label = readable_status_for_state(
            ExecutionState.EXECUTING_TOOL, tool_name=name, arguments=arguments
        )

        if allowed_categories is None:
            lifecycle.stage = "executing"
            await self.set_state(
                ExecutionState.EXECUTING_TOOL, f"tool={name}", tool_name=name, arguments=arguments
            )
            if self.callbacks.on_tool_call is not None:
                await self.callbacks.on_tool_call(lifecycle, label)

        started_wall = time.time()
        tc_id, res = await self.registry.execute(
            name,
            arguments,
            self.tool_ctx,
            call_uid=call_uid,
            approval_status=approval_status,
            allowed_categories=allowed_categories,
        )
        self.total_tools_ms += res.duration_ms
        self.tool_exec_records.append((name, res))

        artifact_ids = [int(a["id"]) for a in (res.artifacts or []) if isinstance(a, dict) and a.get("id")]
        lifecycle.artifact_ids = artifact_ids
        if allowed_categories is not None:
            lifecycle.stage = "rejected"
            lifecycle.error = res.output
        elif res.is_error:
            lifecycle.stage = "failed"
            lifecycle.error = res.output
        else:
            lifecycle.stage = "succeeded"

        exit_code = res.meta.get("exit_code") if isinstance(res.meta, dict) else None
        self.diagnostics.record_execution(
            call_uid=call_uid,
            source=source,
            tool_name=name,
            arguments=arguments,
            started_wall=started_wall,
            duration_ms=res.duration_ms,
            is_error=res.is_error,
            exit_code=exit_code,
            artifact_ids=artifact_ids,
            rejected=(allowed_categories is not None),
        )

        if res.sources and self.callbacks.on_sources is not None:
            await self.callbacks.on_sources(res.sources)
        if res.artifacts:
            await self.set_state(ExecutionState.COLLECTING_ARTIFACTS, f"count={len(res.artifacts)}")
            if self.callbacks.on_artifacts is not None:
                await self.callbacks.on_artifacts(res.artifacts)
        if self.callbacks.on_tool_result is not None:
            await self.callbacks.on_tool_result(call_uid, name, res, label)
        return tc_id, res

    def validate_completion(
        self,
        *,
        expectation: DeliverableExpectation,
        response_text: str,
    ) -> ValidationOutcome:
        outcome = CompletionValidator.validate(
            expectation=expectation,
            response_text=response_text,
            tool_exec_records=self.tool_exec_records,
            artifacts=self.tool_ctx.pending_artifacts,
            db=self.tool_ctx.db,
        )
        self.diagnostics.completion_validation_status = "passed" if outcome.passed else "failed"
        self.diagnostics.completion_missing_items = list(outcome.missing)
        self.diagnostics.fake_prose_detected = outcome.fake_prose_detected
        return outcome
