"""Context-aware intent and follow-up resolution decoupled from Chat UI."""

from __future__ import annotations

import re
from typing import Any

from backend.tools.intent import RoutingDecision, route_intent_and_tier
from .state import (
    PendingTaskState,
    _extract_filenames,
    derive_pending_task_state,
    extract_plot_expressions,
    is_retry_or_download_followup,
    normalize_math_tokens,
)


_NEGATED_CODE_RE = re.compile(
    r"\b(?:not\s+(?:just\s+)?(?:the\s+)?code|no\s+code|instead\s+of\s+(?:the\s+)?code|"
    r"rather\s+than\s+(?:the\s+)?code|without\s+code|"
    r"не\s+код|без\s+кода|вместо\s+кода)\b",
    re.IGNORECASE,
)

_FOLLOWUP_DOWNLOAD_FILE_RE = re.compile(
    r"(?:"
    r"(?:нет|no)[,.\s]+(?:give|send|дай|лай)\s+(?:мне|me)\s+(?:as\s+(?:a\s+|separate\s+)?downloadable\s+files?|(?:сам[и]?\s+)?файл\w*)|"
    r"(?:give|send|provide)\s+me\s+(?:the\s+)?(?:actual\s+)?(?:downloadable\s+)?files?|"
    r"\bas\s+(?:a\s+|separate\s+)?downloadable\s+files?\b|"
    r"(?:д|л)ай(?:те)?\s+(?:мне\s+)?(?:сам[и]?\s+)?(?:файл\w*(?:\s+скачать|\s+для\s+скачивания)?|скачать)|"
    r"(?:выдай|пришли|сделай|положи)\s+(?:мне\s+)?(?:сам[и]?\s+)?(?:файл\w*(?:\s+скачать|\s+для\s+скачивания)?|скачать)|"
    r"нуж(?:ен|ны)\s+(?:сам[и]?\s+)?файл\w*(?:\s+(?:для\s+)?скачивани\w*|\s+скачать)?|"
    r"хочу\s+скачать(?:\s+файл\w*)?|"
    r"в\s+виде\s+(?:отдельн\w*\s+)?(?:скачиваем\w*\s+)?файл\w*"
    r")",
    re.IGNORECASE,
)

_FOLLOWUP_GENERIC_TOOL_RE = re.compile(
    r"^(?:"
    r"use\s+(?:your\s+|the\s+)?tools?(?:\s+and\s+(?:give|show)\s+me\s+(?:the\s+)?(?:visuali[sz]ation|plots?|graphs?|images?|results?|files?))?|"
    r"(?:actually\s+)?(?:run|execute)\s+(?:it|that|this|the\s+code)|"
    r"(?:show|give)\s+me\s+(?:the\s+)?(?:actual\s+)?(?:result|visuali[sz]ation|images?|plots?|graphs?|output|downloadable\s+files?|files?)|"
    r"(?:actually\s+)?(?:generate|create|save|make)\s+(?:the\s+)?(?:files?|images?|plots?|graphs?|charts?)|"
    r"make\s+them\s+separate(?:\s+(?:plots?|figures?|images?))?|"
    r"separate\s+(?:plots?|figures?|images?|files?|them)|"
    r"построй(?:\s+же)?\s+график\w*|не\s+код(?:,\s*а\s+сам\s+график)?|"
    r"сделай\s+(?:два|три|\d+|их)?\s*отдельн\w*\s*(?:изображен\w*|график\w*|рисунк\w*)?|"
    r"используй\s+(?:свой\s+)?инструмент|покажи\s+(?:результат|график\w*|изображен\w*)|"
    r"(?:а\s+)?теперь\s+сохрани\s+(?:это\s+)?в\s+файл|"
    r"(?:нет[,.\s]+)?(?:д|л)ай(?:те)?\s+(?:мне\s+)?(?:сам[и]?\s+)?(?:файл\w*(?:\s+скачать)?|скачать)|"
    r"(?:нет|no)[,.\s]+(?:give|дай|лай)\s+(?:me|мне)\s+as\s+(?:a\s+|separate\s+)?downloadable\s+files?"
    r")[.!?\s]*$",
    re.IGNORECASE,
)

_FOLLOWUP_DO_SAME_RE = re.compile(
    r"(?:do\s+the\s+same\s+(?:for|with)|same\s+(?:thing\s+)?for|repeat\s+(?:that\s+)?for|"
    r"(?:сделай|повтори)\s+то\s+же\s+самое\s+для)\s+(.+)$",
    re.IGNORECASE,
)


def _strip_negated_code_phrases(text: str) -> str:
    return _NEGATED_CODE_RE.sub(" ", text or "").strip()


def _extract_recent_file_context(recent_messages: list[dict[str, Any]] | None) -> tuple[list[str], str]:
    """Find filenames from the most recent non-followup turn pair when user asks to deliver files."""
    msgs = [m for m in (recent_messages or []) if m.get("role") in ("user", "assistant")]
    if not msgs:
        return [], ""
    idx = len(msgs) - 1
    steps = 0
    while idx >= 1 and steps < 4:
        role = msgs[idx].get("role")
        txt = str(msgs[idx].get("content") or "")
        if role == "user" and is_retry_or_download_followup(txt):
            idx -= 1
            steps += 1
            continue
        if role == "assistant" and idx >= 1 and msgs[idx - 1].get("role") == "user" and is_retry_or_download_followup(str(msgs[idx - 1].get("content") or "")):
            idx -= 2
            steps += 1
            continue
        break

    # Only inspect the immediately preceding turn pair at idx
    pair_texts: list[str] = []
    source_u = ""
    if idx >= 0 and msgs[idx].get("role") == "assistant":
        pair_texts.append(str(msgs[idx].get("content") or ""))
        if idx >= 1 and msgs[idx - 1].get("role") == "user":
            source_u = str(msgs[idx - 1].get("content") or "")
            pair_texts.insert(0, source_u)
    elif idx >= 0 and msgs[idx].get("role") == "user":
        source_u = str(msgs[idx].get("content") or "")
        pair_texts.append(source_u)

    found: list[str] = []
    for t in pair_texts:
        for fn in _extract_filenames(t):
            if not fn.lower().endswith((".png", ".jpg", ".jpeg", ".svg")) and fn not in found:
                found.append(fn)
    return found, source_u


def resolve_context_and_intent(
    prompt: str,
    *,
    tools_enabled: bool,
    search_enabled: bool,
    supports_native: bool,
    has_images: bool = False,
    has_documents: bool = False,
    has_audio: bool = False,
    recent_messages: list[dict[str, Any]] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    pending_task: PendingTaskState | None = None,
    default_research_depth: str = "auto",
) -> tuple[RoutingDecision, PendingTaskState, str]:
    """Resolve follow-up references, pending task context, and multi-label intent plan.

    Returns `(routing_decision, active_pending_task, effective_prompt)`.
    """
    raw = (prompt or "").strip()
    active_task = pending_task or derive_pending_task_state(recent_messages, artifacts=artifacts)
    effective_prompt = raw
    explicit_files_in_raw = _extract_filenames(raw)
    is_download_followup = bool(_FOLLOWUP_DOWNLOAD_FILE_RE.search(raw)) and not explicit_files_in_raw

    if is_download_followup and active_task.task_kind != "file":
        ctx_files, ctx_user = _extract_recent_file_context(recent_messages)
        if ctx_files:
            active_task = PendingTaskState(
                task_kind="file",
                output_formats=sorted({f".{f.rsplit('.', 1)[-1].lower()}" for f in ctx_files if "." in f}),
                requested_filenames=ctx_files,
                execution_mandatory=True,
                remaining_deliverables=[f"file:{f}" for f in ctx_files],
                source_prompt=ctx_user[:240],
                resolved=False,
            )

    # Handle explicit "save this to a file" / "actually generate the file" / "give me the files" follow-ups
    if is_download_followup or (
        not explicit_files_in_raw
        and re.search(
            r"\b(?:actually\s+)?(?:generate|create|save)\s+(?:the\s+|this\s+(?:to\s+a\s+)?)?files?\b|"
            r"(?:теперь\s+)?сохрани\s+(?:это\s+)?в\s+файл",
            raw,
            re.IGNORECASE,
        )
    ):
        if active_task.task_kind == "file" and active_task.requested_filenames:
            files_clause = ", ".join(active_task.requested_filenames)
            effective_prompt = f"Create and save separate downloadable files: {files_clause}. {raw}"
        elif active_task.task_kind == "file" and active_task.source_prompt:
            effective_prompt = f"{active_task.source_prompt}\n{raw}"
        elif recent_messages:
            last_u = next(
                (str(m.get("content") or "") for m in reversed(recent_messages) if m.get("role") == "user"),
                "",
            )
            if last_u and "file" not in raw.lower() and "файл" not in raw.lower():
                effective_prompt = f"{raw} ({last_u[:180]})"
            else:
                effective_prompt = f"Create and save a downloadable file for the previous output. {raw}"

    # Handle "Do the same for <another function>"
    m_same = _FOLLOWUP_DO_SAME_RE.search(raw)
    if m_same:
        target_arg = m_same.group(1).strip().rstrip(".!?")
        prev_u = next(
            (str(m.get("content") or "") for m in reversed(recent_messages or []) if m.get("role") == "user"),
            "",
        )
        prev_l = (active_task.source_prompt or prev_u).lower()
        target_exprs = extract_plot_expressions(target_arg)
        clean_target = target_exprs[0] if target_exprs else target_arg
        if active_task.task_kind == "plot" or re.search(r"\b(plot|graph|chart|visuali[sz]|график)\b", prev_l):
            effective_prompt = f"Plot {clean_target} using matplotlib"
        elif re.search(r"\b(differentiate|derivative|производн)\b", prev_l):
            effective_prompt = f"Differentiate {clean_target}"
        elif re.search(r"\b(integrate|integral|интеграл)\b", prev_l):
            effective_prompt = f"Integrate {clean_target}"
        elif re.search(r"\b(solve|реши)\b", prev_l):
            effective_prompt = f"Solve {clean_target}"
        elif re.search(r"\b(calc|calculate|compute|python|вычисли|посчитай)\b", prev_l):
            effective_prompt = f"Use Python tool to calculate {clean_target}"

    # Handle generic execution / visualization follow-ups ("Use your tool and give me visualisation. Not code",
    # "Not code.", "Show me the result.", "Make them separate.", "Не код, а сам график.")
    stripped_for_match = _strip_negated_code_phrases(raw)
    is_generic_followup = bool(_FOLLOWUP_GENERIC_TOOL_RE.match(raw)) or bool(
        re.search(
            r"\b(use\s+(?:your\s+|the\s+)?tool|give\s+me\s+(?:the\s+)?visuali[sz]ation|"
            r"make\s+them\s+separate|not\s+(?:just\s+)?(?:the\s+)?code|show\s+me\s+(?:the\s+)?(?:actual\s+)?(?:images?|plots?|result)|"
            r"не\s+код|сам\s+график|отдельн\w*\s+изображен)\b",
            raw,
            re.IGNORECASE,
        )
    )
    if (
        is_generic_followup
        and not m_same
        and not extract_plot_expressions(stripped_for_match)
        and active_task.task_kind == "plot"
        and active_task.requested_functions
    ):
        sep_word = (
            "separate "
            if (
                active_task.separate_figures
                or len(active_task.requested_functions) > 1
                or re.search(r"\bseparate\b|отдельн|два|три", raw, re.IGNORECASE)
            )
            else ""
        )
        expr_clause = " and ".join(f"y={normalize_math_tokens(f)}" for f in active_task.requested_functions)
        count_word = {2: "two", 3: "three", 4: "four"}.get(len(active_task.requested_functions), str(len(active_task.requested_functions)))
        effective_prompt = f"Generate {count_word} {sep_word}plots of {expr_clause}. Show the actual images."

    elif (
        is_generic_followup
        and not m_same
        and active_task.task_kind == "file"
        and active_task.source_prompt
        and not re.search(r"\.[a-z0-9]{1,6}\b", raw, re.IGNORECASE)
    ):
        effective_prompt = f"{active_task.source_prompt}. Actually generate and register the downloadable file(s)."

    routing = route_intent_and_tier(
        effective_prompt,
        tools_enabled=tools_enabled,
        search_enabled=search_enabled,
        supports_native=supports_native,
        has_images=has_images,
        has_documents=has_documents,
        recent_messages=recent_messages,
        default_research_depth=default_research_depth,
    )

    if effective_prompt != raw and not routing.follow_up_context:
        routing.follow_up_context = effective_prompt[:240]

    # Ensure pure tool/download follow-up requests do not regress to Tier A or programming write-only mode.
    if tools_enabled and (is_generic_followup or is_download_followup):
        if active_task.task_kind == "plot" and not routing.recommended_tools:
            routing.intents = [i for i in routing.intents if i != "programming"]
            if "visualisation" not in routing.intents:
                routing.intents.append("visualisation")
            routing.recommended_tools = ["plot_function", "python_execute"]
            routing.explicit_tool_requested = True
            routing.tier = "B"
        elif active_task.task_kind == "file":
            routing.recommended_tools = ["create_file", "create_files", "export_files"]
            routing.explicit_tool_requested = True
            routing.tier = "B"
        elif is_download_followup:
            if not routing.recommended_tools or "create_file" not in routing.recommended_tools:
                routing.recommended_tools = ["create_file", "create_files", "export_files"]
            routing.explicit_tool_requested = True
            routing.tier = "B"
        elif not routing.recommended_tools and re.search(
            r"\b(use\s+(?:your\s+)?tool|run|execute|используй\s+инструмент)\b", raw, re.IGNORECASE
        ):
            routing.recommended_tools = ["python_execute", "create_file", "create_files", "plot_function"]
            routing.explicit_tool_requested = True
            routing.tier = "B"

    return routing, active_task, effective_prompt
