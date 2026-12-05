"""Structured pending-task state persisted/reconstructed across conversation turns."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


_MATH_FUNC_EXPR_RE = re.compile(
    r"(?:\by\s*=\s*([A-Za-z0-9_^*+\-/().\s²³π]+)|"
    r"\b((?:sin|cos|tan|exp|log|sqrt)\s*\([^)\n]+\)|[xX]\s*(?:\*\*|\^)\s*\d+|x[²³]))",
    re.IGNORECASE,
)
_FILENAME_RE = re.compile(
    r"(?:\b([A-Za-z0-9_.-]+\.(?:txt|md|log|c|cc|cpp|cxx|h|hh|hpp|hxx|py|js|ts|html|css|json|yaml|yml|toml|ini|xml|sh|sql|csv|tsv|xlsx|docx|pdf|pptx|odt|ods|zip|tar\.gz|cmake|png|jpg|svg))\b|"
    r"\b(CMakeLists\.txt|Makefile|Dockerfile)\b)",
    re.IGNORECASE,
)
_FILE_ACTION_RE = re.compile(
    r"\b(create|generate|write|save|export|make|build|give|provide|deliver|send|download\w*|"
    r"создай\w*|сгенерируй\w*|сохрани\w*|экспортируй\w*|сделай\w*|выдай\w*|пришли\w*|(?:д|л)ай\w*)\b|"
    r"скачать|as\s+(?:a\s+|separate\s+)?downloadable\s+files?|в\s+виде\s+(?:отдельн\w*\s+)?(?:скачиваем\w*\s+)?файл\w*",
    re.IGNORECASE,
)
_RETRY_DOWNLOAD_FOLLOWUP_RE = re.compile(
    r"^(?:"
    r"(?:нет|no)[,.\s]+.*?(?:download(?:able)?|файл\w*|скачать|tools?|code)|"
    r"(?:д|л)ай(?:те)?\s+(?:мне\s+)?(?:сам[и]?\s+)?(?:файл\w*|скачать)(?:\s+скачать)?|"
    r"(?:сделай|выдай|пришли|хочу)\s+(?:мне\s+)?(?:сам[и]?\s+)?(?:файл\w*|скачать)(?:\s+скачать|\s+для\s+скачивания)?|"
    r"(?:give|send|provide)\s+me\s+(?:the\s+)?(?:actual\s+)?(?:downloadable\s+)?files?|"
    r"(?:actually\s+)?(?:generate|create|save|make)\s+(?:the\s+)?(?:files?|images?|plots?|graphs?|charts?)|"
    r"(?:use\s+(?:your\s+|the\s+)?tools?|run\s+it|not\s+(?:just\s+)?(?:the\s+)?code|не\s+код(?:,\s*а\s+сам\s+график)?)"
    r")[\s.!?,]*$",
    re.IGNORECASE,
)


@dataclass
class PendingTaskState:
    """Tracks the active user task objective and unresolved deliverables across turns."""

    task_kind: str = "none"  # none | plot | file | python | math | search
    requested_functions: list[str] = field(default_factory=list)
    figure_count: int = 0
    separate_figures: bool = False
    output_formats: list[str] = field(default_factory=list)
    requested_filenames: list[str] = field(default_factory=list)
    execution_mandatory: bool = False
    generated_artifacts: list[dict[str, Any]] = field(default_factory=list)
    remaining_deliverables: list[str] = field(default_factory=list)
    source_prompt: str = ""
    resolved: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_kind": self.task_kind,
            "requested_functions": list(self.requested_functions),
            "figure_count": self.figure_count,
            "separate_figures": self.separate_figures,
            "output_formats": list(self.output_formats),
            "requested_filenames": list(self.requested_filenames),
            "execution_mandatory": self.execution_mandatory,
            "generated_artifacts": [
                {"id": a.get("id"), "filename": a.get("filename"), "kind": a.get("kind")}
                for a in self.generated_artifacts
            ],
            "remaining_deliverables": list(self.remaining_deliverables),
            "source_prompt": self.source_prompt[:240],
            "resolved": self.resolved,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PendingTaskState:
        return cls(
            task_kind=str(raw.get("task_kind") or "none"),
            requested_functions=[str(x) for x in (raw.get("requested_functions") or []) if x],
            figure_count=int(raw.get("figure_count") or 0),
            separate_figures=bool(raw.get("separate_figures")),
            output_formats=[str(x) for x in (raw.get("output_formats") or []) if x],
            requested_filenames=[str(x) for x in (raw.get("requested_filenames") or []) if x],
            execution_mandatory=bool(raw.get("execution_mandatory")),
            generated_artifacts=list(raw.get("generated_artifacts") or []),
            remaining_deliverables=[str(x) for x in (raw.get("remaining_deliverables") or []) if x],
            source_prompt=str(raw.get("source_prompt") or ""),
            resolved=bool(raw.get("resolved", True)),
        )


def normalize_math_tokens(text: str) -> str:
    return (
        text.replace("²", "**2")
        .replace("³", "**3")
        .replace("−", "-")
        .replace("×", "*")
        .replace("π", "pi")
    )


def extract_plot_expressions(text: str) -> list[str]:
    """Extract mathematical expressions mentioned for plotting (e.g. y=x^2, y=x^3, sin(x), cos(x), tan(x))."""
    cleaned = normalize_math_tokens(text or "")
    # Remove LaTeX inline delimiters so `$y=x^2$` parses cleanly
    cleaned = cleaned.replace("$", " ")
    # Mask common non-function equations like figsize=(10, 6) or label='...'
    cleaned = re.sub(r"(?:figsize|color|label|dpi)\s*=\s*[^\s,)]+", " ", cleaned)

    found: list[str] = []
    # 1) Explicit y = expr / f(x) = expr clauses
    for m in re.finditer(
        r"(?:^|[\s,:;(])(?:y|f\s*\(\s*x\s*\)|g\s*\(\s*x\s*\))\s*=\s*([A-Za-z0-9_^*+\-/().\s]+?)(?=(?:\s+(?:and|or|from|to|with|using|on|in|for|и|от|до|с|через)\b|[,;\n]|$))",
        cleaned,
        re.IGNORECASE,
    ):
        expr = m.group(1).strip().strip(".,;:")
        expr = re.sub(r"\s+(?:using|with|via|and|from|и|через)\b.*$", "", expr, flags=re.IGNORECASE).strip()
        if expr and len(expr) <= 80 and re.search(r"[x0-9]", expr, re.IGNORECASE):
            if expr not in found:
                found.append(expr)

    if found:
        return found

    # 2) Bare expressions in lists like "sin(x), cos(x), and tan(x)" or "x^2 and x^3"
    # Extract segments after plot/graph/draw/figures/plots/график/изображени
    m_after = re.search(
        r"(?:plots?|graphs?|charts?|figures?|visuali[sz]ations?|график\w*|изображен\w*)\s*(?:of|for|:|по)?\s*([^\n]+)",
        cleaned,
        re.IGNORECASE,
    )
    scope = m_after.group(1) if m_after else cleaned
    scope = re.sub(r"\b(?:show\s+me|not\s+(?:the\s+)?code|using\s+matplotlib|with\s+python|separate(?:ly)?|отдельн\w*)\b.*$", "", scope, flags=re.IGNORECASE)
    parts = re.split(r"\s*(?:,|;|\band\b|\bи\b)\s*", scope)
    for part in parts:
        p = part.strip().strip(".,;:")
        while p.startswith("(") and p.count("(") > p.count(")"):
            p = p[1:].strip()
        while p.endswith(")") and p.count(")") > p.count("("):
            p = p[:-1].strip()
        if p.startswith("(") and p.endswith(")") and "(" not in p[1:-1]:
            p = p[1:-1].strip()
        # Keep only plausible math expressions containing x or trig/exp/log/sqrt
        m_expr = re.search(
            r"([0-9+\-*/^().\s]*(?:sin|cos|tan|exp|log|sqrt)\s*\([^)]+\)[0-9+\-*/^().\sx]*|[0-9+\-*/().\s]*\bx\b(?:\s*(?:\*\*|\^)\s*-?\d+|\s*[+\-*/]\s*[0-9x]+)*)",
            p,
            re.IGNORECASE,
        )
        if m_expr:
            cand = m_expr.group(1).strip().strip(".,;:")
            if cand and len(cand) <= 60 and cand not in found:
                found.append(cand)
    return found


def _extract_filenames(text: str) -> list[str]:
    out: list[str] = []
    for m in _FILENAME_RE.finditer(text or ""):
        name = m.group(1) or m.group(2)
        if name and name not in out:
            out.append(name)
    return out


def is_retry_or_download_followup(text: str) -> bool:
    """Return True when a short user turn asks to execute/deliver/download an unresolved prior task."""
    return bool(_RETRY_DOWNLOAD_FOLLOWUP_RE.match((text or "").strip()))


def _infer_task_from_text(text: str) -> PendingTaskState | None:
    if not text or not text.strip():
        return None
    low = text.lower()
    is_explain = bool(re.search(r"\b(explain|what\s+is|how\s+does|объясни)\b", low))
    funcs = extract_plot_expressions(text)
    has_plot_words = bool(
        re.search(
            r"\b(plots?|graphs?|charts?|figures?|visuali[sz](?:e|ations?)|matplotlib|pyplot|"
            r"график\w*|визуализ\w*|изображен\w*|диаграмм\w*)\b",
            low,
        )
    )
    has_sep = bool(re.search(r"\b(separate|separately|two|three|both|independent)\b|отдельн|два|три|обоих", low))
    files = _extract_filenames(text)

    if has_plot_words and (funcs or any(f.lower().endswith((".png", ".jpg", ".svg")) for f in files)) and not is_explain:
        count = len(funcs) if funcs else (len([f for f in files if f.lower().endswith((".png", ".jpg", ".svg"))]) or (2 if re.search(r"\btwo\b|\bдва\b", low) else 1))
        rem = [f"plot:{f}" for f in funcs] if funcs else [f"plot_{i+1}" for i in range(count)]
        return PendingTaskState(
            task_kind="plot",
            requested_functions=funcs,
            figure_count=count,
            separate_figures=has_sep or count > 1,
            output_formats=["png"],
            requested_filenames=[f for f in files if f.lower().endswith((".png", ".jpg", ".svg"))],
            execution_mandatory=True,
            remaining_deliverables=rem,
            source_prompt=text.strip(),
            resolved=False,
        )

    non_plot_files = [f for f in files if not f.lower().endswith((".png", ".jpg", ".svg"))]
    if non_plot_files and not is_explain and (_FILE_ACTION_RE.search(low) or "download" in low or "скач" in low or "файл" in low):
        exts = sorted({f".{f.rsplit('.', 1)[-1].lower()}" for f in non_plot_files if "." in f})
        return PendingTaskState(
            task_kind="file",
            output_formats=exts,
            requested_filenames=non_plot_files,
            execution_mandatory=True,
            remaining_deliverables=[f"file:{f}" for f in non_plot_files],
            source_prompt=text.strip(),
            resolved=False,
        )

    if not non_plot_files and not is_explain and _FILE_ACTION_RE.search(low):
        ext_hits = re.findall(r"\b(xlsx|docx|pdf|pptx|odt|ods|zip|tar\.gz|csv)\b", low)
        if ext_hits:
            exts = sorted({f".{e.lower()}" for e in ext_hits})
            return PendingTaskState(
                task_kind="file",
                output_formats=exts,
                requested_filenames=[],
                execution_mandatory=True,
                remaining_deliverables=[f"ext:{e}" for e in exts],
                source_prompt=text.strip(),
                resolved=False,
            )
    return None


def _parse_orch_meta(raw_meta: Any) -> dict[str, Any]:
    if isinstance(raw_meta, dict):
        return raw_meta
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def derive_pending_task_state(
    recent_messages: list[dict[str, Any]] | None,
    *,
    artifacts: list[dict[str, Any]] | None = None,
) -> PendingTaskState:
    """Reconstruct active unresolved task state from the latest relevant conversation turn.

    Inspects only the latest turn pair, walking backward strictly across consecutive retry/download
    follow-ups that produced zero artifacts so unrelated completed turns never hijack new follow-ups.
    """
    msgs = [m for m in (recent_messages or []) if m.get("role") in ("user", "assistant")]
    if not msgs:
        return PendingTaskState()

    arts_by_msg: dict[int, list[dict[str, Any]]] = {}
    for a in artifacts or []:
        mid = a.get("message_id")
        if mid is not None:
            arts_by_msg.setdefault(int(mid), []).append(a)

    idx = len(msgs) - 1
    # If trailing message is a regenerated/unanswered retry follow-up user turn, look at preceding turn pair
    if msgs[idx].get("role") == "user":
        if is_retry_or_download_followup(str(msgs[idx].get("content") or "")) and idx >= 1:
            idx -= 1
        else:
            inferred_last = _infer_task_from_text(str(msgs[idx].get("content") or ""))
            return inferred_last or PendingTaskState(resolved=True)

    # Walk backward at most 4 steps ONLY while consecutive turns were short retry/download follow-ups with 0 artifacts
    steps = 0
    while (
        idx >= 2
        and steps < 4
        and msgs[idx].get("role") == "assistant"
        and msgs[idx - 1].get("role") == "user"
        and not arts_by_msg.get(int(msgs[idx].get("id") or -1))
        and is_retry_or_download_followup(str(msgs[idx - 1].get("content") or ""))
    ):
        idx -= 2
        steps += 1

    latest = msgs[idx]
    if latest.get("role") == "assistant":
        meta = _parse_orch_meta(latest.get("orchestration_meta_json"))
        tools_used = meta.get("tools_used") or []
        msg_arts = arts_by_msg.get(int(latest.get("id") or -1), [])
        prev_is_adjacent = idx >= 1 and msgs[idx - 1].get("role") == "user"
        prev_user = msgs[idx - 1] if prev_is_adjacent else None
        base_text = str(prev_user.get("content") or "") if prev_user else ""
        inferred_u = _infer_task_from_text(base_text) if prev_user else None

        if isinstance(meta.get("pending_task"), dict):
            pt = PendingTaskState.from_dict(meta["pending_task"])
            if (
                inferred_u is not None
                and not msg_arts
                and inferred_u.task_kind != "none"
                and pt.task_kind != inferred_u.task_kind
            ):
                pt = inferred_u
            if not msg_arts and pt.task_kind in ("file", "plot"):
                pt.resolved = False
            if not pt.resolved:
                return pt

        if not tools_used and not msg_arts:
            if inferred_u is not None:
                return inferred_u
            inferred_a = _infer_task_from_text(str(latest.get("content") or ""))
            if inferred_a is not None:
                return inferred_a
            return PendingTaskState(resolved=True)

        if msg_arts or tools_used:
            if inferred_u is not None:
                inferred_u.generated_artifacts = msg_arts
                if inferred_u.task_kind in ("file", "plot") and not msg_arts:
                    inferred_u.resolved = False
                else:
                    inferred_u.remaining_deliverables = []
                    inferred_u.resolved = True
                return inferred_u
            return PendingTaskState(generated_artifacts=msg_arts, resolved=bool(msg_arts or not tools_used))

    inferred_last = _infer_task_from_text(str(latest.get("content") or ""))
    return inferred_last or PendingTaskState(resolved=True)
