"""Reusable, UI-agnostic agent runtime components shared by Chat and future Work."""

from .completion_validator import (
    CompletionValidator,
    DeliverableExpectation,
    ValidationOutcome,
    build_deliverable_expectation,
)
from .context_resolver import resolve_context_and_intent
from .controller import RuntimeCallbacks, ToolExecutionController
from .events import (
    ExecutionDiagnostics,
    ExecutionState,
    ToolCallLifecycle,
    ToolExecutionRecord,
    readable_status_for_state,
)
from .profiles import ModelCapabilityProfile, get_model_capability_profile
from .state import PendingTaskState, derive_pending_task_state

__all__ = [
    "CompletionValidator",
    "DeliverableExpectation",
    "ExecutionDiagnostics",
    "ExecutionState",
    "ModelCapabilityProfile",
    "PendingTaskState",
    "RuntimeCallbacks",
    "ToolCallLifecycle",
    "ToolExecutionController",
    "ToolExecutionRecord",
    "ValidationOutcome",
    "build_deliverable_expectation",
    "derive_pending_task_state",
    "get_model_capability_profile",
    "readable_status_for_state",
    "resolve_context_and_intent",
]
