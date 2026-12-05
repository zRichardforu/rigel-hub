"""Deliverable-based completion validator preventing false claims and unexecuted tools."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.tools.intent import RoutingDecision
from backend.tools.registry import ToolExecutionResult
from .state import PendingTaskState


_FILENAME_EXTRACT_RE = re.compile(
    r"\b([A-Za-z0-9_.-]+\.(?:txt|md|log|c|cc|cpp|cxx|h|hh|hpp|hxx|py|js|ts|html|css|json|yaml|yml|toml|ini|xml|sh|sql|csv|tsv|xlsx|docx|pdf|pptx|odt|ods|zip|tar\.gz|cmake))\b",
    re.IGNORECASE,
)
_CMake_RE = re.compile(r"\b(CMakeLists\.txt)\b")
_EXT_MENTION_RE = re.compile(
    r"\b(xlsx|docx|pdf|pptx|odt|ods|zip|tar\.gz|csv)\b",
    re.IGNORECASE,
)

_FAKE_CALL_PROSE_RE = re.compile(
    r"(?:Calling\s+tool\s*:\s*[A-Za-z0-9_]+\s*\(|"
    r"<rigel_tool>|"
    r"<tool_call>)",
    re.IGNORECASE,
)
_FAKE_EXEC_CLAIM_RE = re.compile(
    r"\b(?:I\s+have\s+(?:executed|run)\s+(?:the\s+)?(?:python|code|script)|"
    r"I\s+(?:have\s+)?generated\s+(?:two|three|\d+|the\s+)?\s*(?:separate\s+)?(?:image\s+files?|plots?|figures?|graphs?|files?|spreadsheets?|documents?|reports?|archives?)|"
    r"(?:saved|written|exported)\s+(?:the\s+)?(?:output|file|spreadsheet|report|archive|plots?)\s+(?:to|as)\b)",
    re.IGNORECASE,
)


@dataclass
class DeliverableExpectation:
    """Evidence required before marking a tool-dependent turn complete."""

    requires_execution: bool = False
    require_non_error_execution: bool = False
    required_any_tools: set[str] = field(default_factory=set)
    expected_plot_count: int = 0
    expected_filenames: list[str] = field(default_factory=list)
    expected_extensions: list[str] = field(default_factory=list)
    requires_search: bool = False


@dataclass
class ValidationOutcome:
    """Result of completion validation against actual execution and artifact evidence."""

    passed: bool
    missing: list[str] = field(default_factory=list)
    fake_prose_detected: bool = False
    feedback_prompt: str = ""


def build_deliverable_expectation(
    prompt: str,
    routing: RoutingDecision,
    pending_task: PendingTaskState | None = None,
) -> DeliverableExpectation:
    """Infer mandatory deliverables from user request, routing, and active pending task."""
    exp = DeliverableExpectation()
    txt = (prompt or "").strip()
    low = txt.lower()

    if "mathematical_explanation" in routing.intents and not routing.explicit_tool_requested:
        return exp

    plot_det_count = sum(1 for name, _ in routing.deterministic_calls if name == "plot_function")
    if "visualisation" in routing.intents and (
        routing.explicit_tool_requested
        or plot_det_count > 0
        or re.search(r"\b(plot|plots|graph|graphs|chart|charts|figure|figures|visuali[sz]e|visuali[sz]ation|draw|построй|нарисуй|график|визуализ|изображен)\b", low)
    ):
        exp.requires_execution = True
        exp.require_non_error_execution = True
        exp.required_any_tools.update({"plot_function", "python_execute"})
        count_hint = plot_det_count
        if count_hint == 0 and pending_task and pending_task.task_kind == "plot":
            count_hint = pending_task.figure_count or len(pending_task.requested_functions)
        if count_hint == 0:
            if re.search(r"\b(three|3)\s+(?:separate\s+)?(?:plots?|figures?|graphs?|images?)|три\s+(?:отдельн\w*\s+)?(?:график|изображен)", low):
                count_hint = 3
            elif re.search(r"\b(two|2|both)\s+(?:separate\s+)?(?:plots?|figures?|graphs?|images?)|два\s+(?:отдельн\w*\s+)?(?:график|изображен)", low):
                count_hint = 2
            else:
                count_hint = 1
        exp.expected_plot_count = max(1, count_hint)

    # Named files or document formats explicitly requested for generation/creation/download
    wants_file_action = bool(
        re.search(
            r"\b(create|generate|write|export|save|make|build|give|provide|deliver|send|download\w*|"
            r"создай\w*|сгенерируй\w*|сохрани\w*|экспортируй\w*|сделай\w*|выдай\w*|пришли\w*|предоставь\w*|(?:д|л)ай\w*)\b|"
            r"скачать|\bas\s+(?:a\s+|separate\s+)?downloadable\s+files?\b|в\s+виде\s+(?:отдельн\w*\s+)?(?:скачиваем\w*\s+)?файл\w*",
            low,
        )
    )
    is_file_followup = bool(
        pending_task
        and pending_task.task_kind == "file"
        and pending_task.requested_filenames
        and ("create_file" in routing.recommended_tools or wants_file_action or routing.explicit_tool_requested)
    )
    if (wants_file_action or is_file_followup) and not re.search(r"\b(explain|what\s+is|how\s+does|объясни)\b", low):
        fnames = list(dict.fromkeys(_FILENAME_EXTRACT_RE.findall(txt) + _CMake_RE.findall(txt)))
        # Exclude image filenames when already expecting plots unless explicitly requested as files
        non_plot_files = [f for f in fnames if not f.lower().endswith((".png", ".jpg", ".jpeg"))]
        if not non_plot_files and pending_task and pending_task.task_kind == "file" and pending_task.requested_filenames:
            non_plot_files = list(pending_task.requested_filenames)
        if non_plot_files:
            exp.requires_execution = True
            exp.require_non_error_execution = True
            exp.required_any_tools.update({"create_file", "create_files", "export_files", "python_execute"})
            exp.expected_filenames = non_plot_files

        exts_found = [f".{m.lower().lstrip('.')}" for m in _EXT_MENTION_RE.findall(txt)]
        # Exclude extensions already covered by specific filenames
        existing_exts = {f".{f.rsplit('.', 1)[-1].lower()}" for f in non_plot_files if "." in f}
        missing_exts = []
        for ext in dict.fromkeys(exts_found):
            if ext not in existing_exts:
                missing_exts.append(ext)
        if not missing_exts and not non_plot_files and pending_task and pending_task.task_kind == "file" and pending_task.output_formats:
            missing_exts = list(pending_task.output_formats)
        if missing_exts:
            exp.requires_execution = True
            exp.require_non_error_execution = True
            exp.required_any_tools.update({"create_file", "create_files", "export_files", "python_execute"})
            exp.expected_extensions = missing_exts

    if routing.explicit_python_requested or (
        routing.explicit_tool_requested
        and ("code_execution" in routing.intents or "mathematical_computation" in routing.intents)
    ):
        exp.requires_execution = True
        exp.require_non_error_execution = True
        exp.required_any_tools.update(
            {"python_execute", "calculate", "solve_equation", "differentiate", "integrate", "matrix_operation", "physics_calculate", "plot_function", "create_file", "create_files", "export_files"}
        )

    if routing.explicit_tool_requested and any(
        i in routing.intents for i in ("current_information", "technical_research", "academic_research")
    ):
        exp.requires_execution = True
        exp.requires_search = True
        exp.required_any_tools.update({"web_search", "search_news", "search_academic", "open_url", "find_in_page"})

    return exp


def detect_fake_tool_or_artifact_prose(
    text: str,
    *,
    tool_exec_records: list[tuple[str, ToolExecutionResult]],
    artifacts: list[dict[str, Any]],
) -> tuple[bool, list[str]]:
    """Detect raw pseudo-tool syntax or false execution/artifact claims unsupported by runtime evidence."""
    body = (text or "").strip()
    if not body:
        return False, []
    reasons: list[str] = []
    if _FAKE_CALL_PROSE_RE.search(body):
        reasons.append("Assistant emitted unparsed tool-call text instead of executing a validated tool.")
    successful_tools = [name for name, res in tool_exec_records if not res.is_error]
    if _FAKE_EXEC_CLAIM_RE.search(body):
        if not successful_tools:
            reasons.append("Assistant claimed tool execution or file generation without any verified tool execution.")
        elif re.search(r"\b(?:image\s+files?|plots?|figures?|graphs?|files?|spreadsheets?|documents?|reports?|archives?)\b", body, re.IGNORECASE) and not artifacts:
            reasons.append("Assistant claimed generated files or images without any verified registered artifacts.")
    return bool(reasons), reasons


class CompletionValidator:
    """Verifies that requested executions and deliverable artifacts actually exist."""

    @staticmethod
    def validate(
        *,
        expectation: DeliverableExpectation,
        response_text: str,
        tool_exec_records: list[tuple[str, ToolExecutionResult]],
        artifacts: list[dict[str, Any]],
        db: Any = None,
    ) -> ValidationOutcome:
        missing: list[str] = []
        valid_artifacts: list[dict[str, Any]] = []
        for art in artifacts or []:
            aid = art.get("id")
            rec = db.get_artifact(int(aid)) if (db is not None and aid is not None) else art
            spath = (rec or {}).get("storage_path") or art.get("storage_path")
            if spath:
                p = Path(str(spath))
                if not p.is_file() or p.stat().st_size <= 0:
                    continue
            valid_artifacts.append(art)

        fake_prose, fake_reasons = detect_fake_tool_or_artifact_prose(
            response_text,
            tool_exec_records=tool_exec_records,
            artifacts=valid_artifacts,
        )
        if fake_prose:
            missing.extend(fake_reasons)

        successful_names = [name for name, res in tool_exec_records if not res.is_error]
        all_names = [name for name, _ in tool_exec_records]

        if expectation.requires_execution:
            if not all_names:
                missing.append("No tool execution occurred for an explicit execution request.")
            elif expectation.require_non_error_execution and not successful_names:
                missing.append("All tool executions failed; no successful verified execution occurred.")
            elif expectation.required_any_tools and not any(n in expectation.required_any_tools for n in successful_names):
                if expectation.require_non_error_execution:
                    missing.append(
                        f"Expected successful execution of one of {sorted(expectation.required_any_tools)}."
                    )

        if expectation.expected_plot_count > 0:
            image_arts = [
                a
                for a in valid_artifacts
                if a.get("kind") == "plot_png" or str(a.get("mime_type") or "").startswith("image/")
            ]
            if len(image_arts) < expectation.expected_plot_count:
                missing.append(
                    f"Expected {expectation.expected_plot_count} independent image artifact(s), found {len(image_arts)}."
                )

        if expectation.expected_filenames:
            actual_names = {str(a.get("filename") or "").lower() for a in valid_artifacts}
            for fname in expectation.expected_filenames:
                fl = fname.lower()
                if fl not in actual_names and not any(an.endswith("/" + fl) for an in actual_names):
                    # Also accept if packaged inside a requested archive when an archive exists
                    has_archive = any(str(a.get("filename") or "").lower().endswith((".zip", ".tar.gz")) for a in valid_artifacts)
                    if not (has_archive and ".zip" in (expectation.expected_extensions or [])):
                        missing.append(f"Expected file artifact {fname!r} was not generated and registered.")

        if expectation.expected_extensions:
            actual_names = [str(a.get("filename") or "").lower() for a in valid_artifacts]
            for ext in expectation.expected_extensions:
                if not any(an.endswith(ext.lower()) for an in actual_names):
                    missing.append(f"Expected {ext} artifact was not generated and registered.")

        if expectation.requires_search and not any(
            n in ("web_search", "search_news", "search_academic", "open_url", "find_in_page")
            for n in successful_names
        ):
            missing.append("Expected a verified web search execution.")

        # Deduplicate preserving order
        seen: set[str] = set()
        dedup_missing = [m for m in missing if not (m in seen or seen.add(m))]
        if not dedup_missing:
            return ValidationOutcome(passed=True, missing=[], fake_prose_detected=False)

        feedback = (
            "Completion validation failed because required deliverables are missing:\n- "
            + "\n- ".join(dedup_missing)
            + "\nYou MUST fulfill these using valid tool calls now. Do NOT output tool calls as prose or claim files were created unless the tool returned verified artifacts."
        )
        return ValidationOutcome(
            passed=False,
            missing=dedup_missing,
            fake_prose_detected=fake_prose,
            feedback_prompt=feedback,
        )
