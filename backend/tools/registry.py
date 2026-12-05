"""Unified tool registry with JSON schema validation, timeouts, limits, and auditing."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from backend.database.db import Database


class ToolValidationError(ValueError):
    """Raised when tool arguments fail schema validation."""


@dataclass
class ToolContext:
    """Per-turn execution context passed to tool handlers."""

    conversation_id: int
    message_id: int | None
    db: Database
    search_calls_used: int = 0
    max_search_calls: int = 4
    research_depth: str = "quick"
    source_seq: int = 0
    seen_queries: set[str] = field(default_factory=set)
    seen_tool_calls: set[str] = field(default_factory=set)
    page_cache: dict[str, Any] = field(default_factory=dict)
    pending_artifacts: list[dict[str, Any]] = field(default_factory=list)
    collected_sources: list[dict[str, Any]] = field(default_factory=list)
    failed_code_hashes: set[str] = field(default_factory=set)
    executions_used: int = 0
    max_executions: int = 12
    cancel_event: asyncio.Event | None = None


@dataclass
class ToolExecutionResult:
    """Normalized tool execution result."""

    tool_name: str
    output: str
    is_error: bool = False
    duration_ms: float = 0.0
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolDefinition:
    """Registered tool specification."""

    name: str
    description: str
    parameters: dict[str, Any]
    category: str  # "web" | "math" | "python" | "meta"
    handler: Callable[[dict[str, Any], ToolContext], Awaitable[ToolExecutionResult]]
    timeout_s: float = 20.0
    max_output_chars: int = 12_000
    short_description: str = ""

    def to_openai_tool(self, *, compact: bool = True) -> dict[str, Any]:
        desc = (self.short_description or self.description).strip()
        if compact and len(desc) > 120:
            desc = desc[:117].rstrip() + "..."
        params = dict(self.parameters)
        if compact:
            c_props: dict[str, Any] = {}
            for k, v in (params.get("properties") or {}).items():
                entry: dict[str, Any] = {"type": v.get("type", "string")}
                if "enum" in v:
                    entry["enum"] = v["enum"]
                c_props[k] = entry
            params = {
                "type": "object",
                "properties": c_props,
                "required": list(params.get("required") or []),
            }
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": desc,
                "parameters": params,
            },
        }


def build_escalation_tool_definition() -> dict[str, Any]:
    """Minimal capability-escalation tool allowing narrow Tier B turns to request additional tool categories."""
    return {
        "type": "function",
        "function": {
            "name": "request_capability",
            "description": "Request additional tools ('web', 'math', or 'python') if the current subset is insufficient.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["web", "math", "python"]},
                    "reason": {"type": "string"},
                },
                "required": ["category"],
            },
        },
    }


def validate_tool_arguments(schema: dict[str, Any], arguments: Any) -> dict[str, Any]:
    """Validate tool call arguments against a JSON Schema subset."""
    if not isinstance(arguments, dict):
        raise ToolValidationError("Tool arguments must be a JSON object")

    props: dict[str, Any] = schema.get("properties") or {}
    required: list[str] = schema.get("required") or []

    for req_key in required:
        if req_key not in arguments or arguments[req_key] is None:
            raise ToolValidationError(f"Missing required argument: {req_key}")

    cleaned: dict[str, Any] = {}
    for key, val in arguments.items():
        if key not in props:
            continue
        spec = props[key]
        expected = spec.get("type")
        if val is None and expected != "null":
            continue
        if expected == "string":
            if not isinstance(val, str):
                raise ToolValidationError(f"Argument {key!r} must be a string")
            max_len = spec.get("maxLength", 20000)
            if len(val) > max_len:
                raise ToolValidationError(f"Argument {key!r} exceeds maxLength {max_len}")
            if "enum" in spec and val not in spec["enum"]:
                raise ToolValidationError(f"Argument {key!r} must be one of {spec['enum']}")
        elif expected == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise ToolValidationError(f"Argument {key!r} must be an integer")
        elif expected == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ToolValidationError(f"Argument {key!r} must be a number")
        elif expected == "boolean":
            if not isinstance(val, bool):
                raise ToolValidationError(f"Argument {key!r} must be a boolean")
        elif expected == "array":
            if not isinstance(val, list):
                raise ToolValidationError(f"Argument {key!r} must be an array")
        elif expected == "object":
            if not isinstance(val, dict):
                raise ToolValidationError(f"Argument {key!r} must be an object")
        cleaned[key] = val

    for key, spec in props.items():
        if key not in cleaned and "default" in spec:
            cleaned[key] = spec["default"]

    return cleaned


class ToolRegistry:
    """Registry and bounded executor for AI tools."""

    def __init__(self, max_output_chars: int = 12_000) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self.default_max_output_chars = max_output_chars

    def register(self, tool: ToolDefinition) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def list_tools(self, categories: set[str] | None = None) -> list[ToolDefinition]:
        if not categories:
            return list(self._tools.values())
        return [t for t in self._tools.values() if t.category in categories]

    def openai_tools(self, categories: set[str] | None = None) -> list[dict[str, Any]]:
        return [t.to_openai_tool() for t in self.list_tools(categories)]

    async def execute(
        self,
        name: str,
        raw_arguments: dict[str, Any],
        ctx: ToolContext,
        *,
        call_uid: str = "",
        approval_status: str = "auto",
        allowed_categories: set[str] | None = None,
    ) -> tuple[int, ToolExecutionResult]:
        tool = self._tools.get(name)
        t0 = time.monotonic()
        if ctx.executions_used >= ctx.max_executions:
            tc_id = ctx.db.record_tool_call(
                conversation_id=ctx.conversation_id,
                message_id=ctx.message_id,
                call_uid=call_uid or name,
                tool_name=name,
                arguments=raw_arguments if isinstance(raw_arguments, dict) else {},
                approval_status="rejected",
                status="error",
            )
            err = ToolExecutionResult(
                tool_name=name,
                output=f"Tool execution limit reached ({ctx.max_executions} calls per turn). Summarize using existing results.",
                is_error=True,
                duration_ms=0.0,
            )
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=err.output,
                is_error=True,
                duration_ms=0.0,
                status="error",
            )
            return tc_id, err
        if not tool:
            tc_id = ctx.db.record_tool_call(
                conversation_id=ctx.conversation_id,
                message_id=ctx.message_id,
                call_uid=call_uid or "unknown",
                tool_name=name,
                arguments=raw_arguments if isinstance(raw_arguments, dict) else {},
                approval_status=approval_status,
                status="error",
            )
            err = ToolExecutionResult(
                tool_name=name, output=f"Unknown tool: {name}", is_error=True, duration_ms=0.0
            )
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=err.output,
                is_error=True,
                duration_ms=0.0,
                status="error",
            )
            return tc_id, err

        if allowed_categories is not None and tool.category not in allowed_categories:
            tc_id = ctx.db.record_tool_call(
                conversation_id=ctx.conversation_id,
                message_id=ctx.message_id,
                call_uid=call_uid or tool.name,
                tool_name=tool.name,
                arguments=raw_arguments if isinstance(raw_arguments, dict) else {},
                approval_status="rejected",
                status="error",
            )
            err = ToolExecutionResult(
                tool_name=tool.name,
                output=f"Tool {tool.name!r} is disabled for this request (category {tool.category!r} off).",
                is_error=True,
            )
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=err.output,
                is_error=True,
                duration_ms=0.0,
                status="error",
            )
            return tc_id, err

        try:
            validated = validate_tool_arguments(tool.parameters, raw_arguments)
        except ToolValidationError as exc:
            tc_id = ctx.db.record_tool_call(
                conversation_id=ctx.conversation_id,
                message_id=ctx.message_id,
                call_uid=call_uid or tool.name,
                tool_name=tool.name,
                arguments=raw_arguments if isinstance(raw_arguments, dict) else {},
                approval_status=approval_status,
                status="error",
            )
            err = ToolExecutionResult(tool_name=tool.name, output=f"Invalid arguments: {exc}", is_error=True)
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=err.output,
                is_error=True,
                duration_ms=0.0,
                status="error",
            )
            return tc_id, err

        tc_id = ctx.db.record_tool_call(
            conversation_id=ctx.conversation_id,
            message_id=ctx.message_id,
            call_uid=call_uid or tool.name,
            tool_name=tool.name,
            arguments=validated,
            approval_status=approval_status,
            status="running",
        )
        ctx.db.log_audit(
            "tool_execute",
            actor="assistant",
            detail={"tool": tool.name, "conversation_id": ctx.conversation_id, "call_id": tc_id},
        )

        ctx.executions_used += 1
        limit_chars = min(tool.max_output_chars, self.default_max_output_chars)
        try:
            res = await asyncio.wait_for(tool.handler(validated, ctx), timeout=tool.timeout_s)
            res.duration_ms = round((time.monotonic() - t0) * 1000.0, 1)
            if len(res.output) > limit_chars:
                res.output = res.output[:limit_chars] + "\n...[output truncated]"
            for art in res.artifacts:
                if isinstance(art, dict) and art.get("id"):
                    ctx.db.link_artifact_tool_call(int(art["id"]), tc_id)
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=res.output,
                is_error=res.is_error,
                duration_ms=res.duration_ms,
                status="error" if res.is_error else "completed",
                meta=res.meta,
            )
            return tc_id, res
        except asyncio.TimeoutError:
            dur = round((time.monotonic() - t0) * 1000.0, 1)
            err = ToolExecutionResult(
                tool_name=tool.name,
                output=f"Tool {tool.name} timed out after {tool.timeout_s}s.",
                is_error=True,
                duration_ms=dur,
            )
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=err.output,
                is_error=True,
                duration_ms=dur,
                status="error",
            )
            return tc_id, err
        except asyncio.CancelledError:
            dur = round((time.monotonic() - t0) * 1000.0, 1)
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text="Tool execution cancelled.",
                is_error=True,
                duration_ms=dur,
                status="cancelled",
            )
            raise
        except Exception as exc:
            dur = round((time.monotonic() - t0) * 1000.0, 1)
            err = ToolExecutionResult(
                tool_name=tool.name,
                output=f"Tool error ({type(exc).__name__}): {exc}",
                is_error=True,
                duration_ms=dur,
            )
            ctx.db.complete_tool_call(
                tool_call_id=tc_id,
                conversation_id=ctx.conversation_id,
                output_text=err.output,
                is_error=True,
                duration_ms=dur,
                status="error",
            )
            return tc_id, err
