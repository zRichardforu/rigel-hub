"""Adaptive multi-label English/Russian intent routing, follow-up resolution, and 3-tier planning."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.runtime.state import extract_plot_expressions, normalize_math_tokens


INTENT_CATEGORIES: tuple[str, ...] = (
    "casual_conversation",
    "general_knowledge",
    "current_information",
    "technical_research",
    "academic_research",
    "mathematical_computation",
    "mathematical_explanation",
    "programming",
    "code_execution",
    "data_analysis",
    "visualisation",
    "image_understanding",
    "document_analysis",
    "multi_step_problem_solving",
)

_URL_RE = re.compile(r"https?://[^\s<>\"'\]]+", re.IGNORECASE)

_CASUAL_RE = re.compile(
    r"^\s*(?:"
    r"hi|hello|hey|yo|good\s+(?:morning|afternoon|evening)|how\s+are\s+you|what'?s\s+up|"
    r"thanks|thank\s+you|ok|okay|bye|see\s+you|"
    r"привет|здравствуй(?:те)?|доброе\s+утро|добрый\s+(?:день|вечер)|как\s+дела|спасибо|пока|хорошо|ладно"
    r")(?:[!.,?\s]+(?:how\s+are\s+you|what'?s\s+up|как\s+дела|как\s+ты))?[!?.,\s]*$",
    re.IGNORECASE,
)

_CREATIVE_OR_TRANSLATE_RE = re.compile(
    r"\b(translate|translation|rewrite|paraphrase|poem|haiku|story|summarize\s+the\s+concept|переведи\s+текст|напиши\s+стих|рассказ)\b",
    re.IGNORECASE,
)

_CURRENT_INFO_RE = re.compile(
    r"\b(current|latest|today|yesterday|recent|news|headline|version|release|price|weather|stock|who\s+is\s+the\s+current|when\s+did|lts|"
    r"последн\w*|текущ\w*|актуальн\w*|сегодня|вчера|свеж\w*|верси\w*|новост\w*|цена|погод\w*)\b",
    re.IGNORECASE,
)

_TECH_RESEARCH_RE = re.compile(
    r"\b(search|look\s+up|find\s+online|documentation|docs|compare|comparison|versus|vs\.?|benchmark|differences?\s+between|"
    r"найди|поищи|сравни\w*|документац\w*|отличи\w*|бенчмарк\w*|обзор)\b",
    re.IGNORECASE,
)

_ACADEMIC_RE = re.compile(
    r"\b(arxiv|paper|study|journal|doi|academic|citation|peer[- ]reviewed|research\s+evidence|literature|meta-analysis|"
    r"научн\w*\s+стат\w*|исследован\w*|публикац\w*|журнал\w*)\b",
    re.IGNORECASE,
)

_NEWS_RE = re.compile(
    r"\b(news|headline|breaking|today|yesterday|this\s+week|новост\w*|сегодня|на\s+этой\s+неделе)\b",
    re.IGNORECASE,
)

_PLOT_RE = re.compile(
    r"\b(plots?|graphs?|charts?|figures?|histograms?|scatter|bar\s+charts?|3d\s+surface|vector\s+field|"
    r"visuali[sz](?:e|es|ed|ing|ations?)?|diagrams?|draw|"
    r"построй\w*\s+график\w*|нарисуй\w*\s+график\w*|график\w*|визуализ\w*|гистограмм\w*|диаграмм\w*|"
    r"отдельн\w*\s+изображен\w*|(?:два|три|несколько)\s+(?:отдельн\w*\s+)?(?:график\w*|изображен\w*)|"
    r"(?:two|three|\d+)\s+separate\s+(?:plots?|figures?|graphs?|charts?|images?))\b",
    re.IGNORECASE,
)

_MATH_COMP_RE = re.compile(
    r"\b(calc|calculate|compute|evaluate|determinant|inverse|eigenvalue|eigenvalues|matrix|solve|equation|"
    r"differentiate|derivative|integrate|integral|factorial|sqrt|sin|cos|tan|log|limit|taylor|"
    r"convert\s+\d|kinetic\s+energy|potential\s+energy|velocity|joules?|newtons?|watts?|pascals?|"
    r"вычисли\w*|посчитай\w*|реши\w*|уравнен\w*|определител\w*|матриц\w*|собственн\w*\s+значен\w*|"
    r"производн\w*|дифференцир\w*|интеграл\w*|интегрир\w*|кинетическ\w*\s+энерг\w*|джоул\w*|конверт\w*|переведи\s+\d)\b",
    re.IGNORECASE,
)

_MATH_EXPLAIN_RE = re.compile(
    r"\b(explain\s+(?:how|why|what|the)?\s*(?:math|proof|theorem|formula|derivative|integral|matplotlib|numpy|pandas|python)|"
    r"how\s+does\s+(?:matplotlib|numpy|pandas|sympy|python)\s+work|"
    r"why\s+does\s+.*work|"
    r"what\s+is\s+(?:a|an|the)\s+(?:eigenvalue|derivative|integral|determinant|theorem|matplotlib|numpy)|"
    r"объясни\w*\s+(?:как\s+работа\w*|теорем\w*|формул\w*|производн\w*|интеграл\w*)|"
    r"что\s+такое\s+(?:matplotlib|numpy|производн\w*|интеграл\w*))\b",
    re.IGNORECASE,
)

_NEGATED_CODE_RE = re.compile(
    r"\b(?:not\s+(?:just\s+)?(?:the\s+)?code|no\s+code|instead\s+of\s+(?:the\s+)?code|"
    r"rather\s+than\s+(?:the\s+)?code|without\s+code|"
    r"не\s+код|без\s+кода|вместо\s+кода)\b",
    re.IGNORECASE,
)

_PROGRAMMING_RE = re.compile(
    r"\b(python|javascript|typescript|rust|c\+\+|sql|code|function|class|bug|debug|fix\s+the\s+bug|"
    r"refactor|algorithm|unit\s+test|traceback|syntaxerror|напиши\s+функц\w*|исправь\s+ошибк\w*|код|программ\w*)\b|```",
    re.IGNORECASE,
)

_CODE_EXEC_RE = re.compile(
    r"\b(run\s+(?:this|the|a\s+)?(?:python|code|script)|use\s+(?:your\s+|the\s+)?(?:(?:python|matplotlib|numpy|pandas|sympy)\s+)?tool|"
    r"(?:with|using|via|in)\s+(?:the\s+)?(?:python|matplotlib)(?:\s+tool)?|python\s+(?:tool|script)|execute(?:\s+(?:this|python|code))?|"
    r"simulate|simulation|verify\s+(?:in|with)\s+python|monte\s+carlo|benchmark|dataframe|"
    r"(?:create|generate|write|export|save|make)\s+(?:a\s+|an\s+|two\s+|three\s+|\d+\s+)?(?:csv|json|xlsx|docx|pdf|pptx|odt|ods|zip|tar\.gz|files?|report|spreadsheet|archive)|"
    r"выполни\w*|запусти\w*|просимулируй\w*|использу\w*\s+(?:свой\s+)?(?:инструмент|python|питон|matplotlib)|"
    r"(?:с\s+помощью|через)\s+(?:python|питон|matplotlib)|"
    r"(?:создай\w*|сгенерируй\w*|сохрани\w*)\s+(?:csv|xlsx|docx|pdf|pptx|odt|ods|zip|файл\w*|отч[её]т|таблиц\w*|архив))\b",
    re.IGNORECASE,
)

_EXPLICIT_TOOL_ACTION_RE = re.compile(
    r"\b(use\s+(?:your\s+|the\s+)?(?:(?:python|matplotlib|search|web\s+search|calculator|math)\s+)?tools?|"
    r"run\s+(?:this|the|a\s+)?(?:python|code|script)|execute\s+(?:python|this\s+code)|"
    r"plots?\b|graphs?\b|draw\b|visuali[sz](?:e|ation)\b|generate\s+(?:two|three|a|an|\d+)\s+(?:separate\s+)?(?:plots?|figures?|graphs?|files?)|"
    r"create\s+(?:a\s+|an\s+)?(?:csv|xlsx|docx|pdf|pptx|odt|ods|zip|files?)|search\s+(?:for|the\s+web)|look\s+up|"
    r"использу\w*\s+(?:свой\s+)?(?:инструмент|python|питон|matplotlib)|запусти\w*\s+(?:python|код)|"
    r"построй\w*\s+график|нарисуй\w*\s+график|создай\w*\s+(?:два|три|csv|файл\w*)|найди\s+в\s+интернете|поищи)\b",
    re.IGNORECASE,
)

_DATA_ANALYSIS_RE = re.compile(
    r"\b(std|standard\s+deviation|mean|median|variance|regression|correlation|dataset|csv|pandas|anova|p-value|"
    r"дисперси\w*|среднее|корреляц\w*|регресси\w*|анализ\s+данных)\b",
    re.IGNORECASE,
)

_DOC_RE = re.compile(
    r"\b(document|attached\s+file|pdf|uploaded\s+file|according\s+to\s+the\s+(?:file|pdf|document)|"
    r"документ\w*|прикрепл\w*\s+файл\w*|из\s+файла)\b",
    re.IGNORECASE,
)

_MULTISTEP_RE = re.compile(
    r"\b(compare|and\s+then|first\s+.*then|step\s+by\s+step|verify|contradict|comprehensive|trade-?offs|"
    r"сравни\w*|а\s+затем|пошагово|проанализируй\w*\s+подробно|перепроверь)\b",
    re.IGNORECASE,
)

_FOLLOWUP_PLOT_RE = re.compile(
    r"^(?:now\s+)?(?:plot|graph|draw|visualize|visualise)\s+(?:it|that|this|the\s+(?:result|function|derivative))\.?!?\s*$|"
    r"^(?:а\s+теперь\s+)?(?:построй|нарисуй|сделай)\s+(?:его\s+|её\s+)?график\.?!?\s*$",
    re.IGNORECASE,
)

_FOLLOWUP_CHECK_RE = re.compile(
    r"\b(?:check|verify|recheck|double[- ]?check)\s+(?:that|it|the\s+result|the\s+calculation|again)\b|"
    r"\b(?:перепроверь|проверь)\s*(?:вычислен\w*|результат|это|ответ)?\b",
    re.IGNORECASE,
)

_FOLLOWUP_FRESH_RE = re.compile(
    r"\b(?:find\s+newer\s+sources|newer\s+sources|more\s+recent|what\s+about\s+the\s+latest|"
    r"а\s+что\s+насч[её]т\s+последн\w*|найди\s+(?:более\s+)?свеж\w*|обнови\s+источники)\b",
    re.IGNORECASE,
)


@dataclass
class RoutingDecision:
    """Structured multi-label intent routing & 3-tier orchestration decision."""

    intents: list[str]
    confidence: float
    tier: Literal["A", "B", "C"]
    recommended_tools: list[str]
    requires_fresh_information: bool
    estimated_complexity: Literal["low", "medium", "high"]
    research_depth: Literal["none", "quick", "standard", "deep"]
    research_budget: int
    verification_required: bool
    reasoning_level: Literal["minimal", "standard", "extended"]
    deterministic_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    follow_up_context: str = ""
    explicit_tool_requested: bool = False
    explicit_python_requested: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "intents": self.intents,
            "confidence": self.confidence,
            "confidence_type": "heuristic",
            "tier": self.tier,
            "recommended_tools": self.recommended_tools,
            "requires_fresh_information": self.requires_fresh_information,
            "estimated_complexity": self.estimated_complexity,
            "research_depth": self.research_depth,
            "research_budget": self.research_budget,
            "verification_required": self.verification_required,
            "reasoning_level": self.reasoning_level,
            "explicit_tool_requested": self.explicit_tool_requested,
            "explicit_python_requested": self.explicit_python_requested,
        }


@dataclass
class IntentToolPlan:
    """Backward-compatible projection wrapping RoutingDecision."""

    tool_names: set[str]
    deterministic_calls: list[tuple[str, dict[str, Any]]]
    decision: RoutingDecision | None = None


def activity_label_for_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> str:
    """Human-friendly compact activity indicator labels per §11/§19."""
    if tool_name in ("web_search", "search_news", "search_academic", "open_url", "find_in_page"):
        return "Searching"
    if tool_name == "plot_function":
        return "Creating visualization"
    if tool_name in ("create_file", "export_files"):
        return "Generating file"
    if tool_name in ("calculate", "physics_calculate", "solve_equation", "differentiate", "integrate", "matrix_operation"):
        return "Verifying result"
    if tool_name == "python_execute":
        code = str((arguments or {}).get("code") or "")
        if "plt." in code or "subplots(" in code or "savefig(" in code:
            return "Creating visualization"
        return "Running Python"
    if tool_name == "request_capability":
        return "Preparing"
    return f"Running {tool_name}"


def _extract_matrix_literals(text: str) -> list[list[Any]]:
    mats: list[list[Any]] = []
    for m in re.finditer(
        r"(\[\s*\[[^\]]+\](?:\s*,\s*\[[^\]]+\])*\s*\]|\[\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?)*\s*\])",
        text,
    ):
        try:
            val = ast.literal_eval(m.group(1))
            if isinstance(val, list) and val:
                mats.append(val)
        except Exception:
            continue
    return mats


def _clean_math_expr(raw: str) -> str:
    s = raw.strip().rstrip("?.!,;")
    # Strip trailing tool/display clauses ("using matplotlib", "and show me it", etc.)
    s = re.sub(
        r"\s+(?:using|with|via|с\s+помощью|через)\s+(?:the\s+)?(?:matplotlib|python|pyplot)(?:\s+tool)?\b.*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\s+(?:and|и)\s+(?:show|display|render|return|покажи|выведи)\b.*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\s+(?:on\s+the\s+same\s+(?:graph|plot|chart)|на\s+одном\s+графике)\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"^(?:me\s+)?(?:a\s+)?(?:func(?:tion)?\s+like|function\s+of|graph\s+of|the\s+)?(?:expression|function|equation|выражение|функцию|уравнение|график(?:\s+функции)?)\s+",
        "",
        s,
        flags=re.IGNORECASE,
    )
    # Strip trailing variable specifiers that break SymPy parsing (e.g. "x^2 - 5x + 6 = 0 for x")
    s = re.sub(r"\s+(?:with\s+respect\s+to|in\s+terms\s+of|for|по\s+переменной|по)\s+[a-zA-Z]\b\s*$", "", s, flags=re.IGNORECASE)
    return s.strip().rstrip("?.!,;")


def _find_recent_expression(recent_messages: list[dict[str, Any]] | None) -> str:
    """Locate the most recent math formula or equation in conversation history for follow-ups."""
    if not recent_messages:
        return ""
    for m in reversed(recent_messages[-6:]):
        txt = str(m.get("content") or "")
        m_eq = re.search(
            r"([a-zA-Z0-9_^*+\-/().\s]+=[^=\n]+|"
            r"[0-9a-zA-Z_().^+\-*/\s]*\b(?:sin|cos|tan|exp|log|sqrt)\([^)\n]+\)[^\n]*|"
            r"\d+(?:\.\d+)?(?:\s*(?:\*\*|[\^*/+-])\s*\d+(?:\.\d+)?)+)",
            txt,
        )
        if m_eq:
            cand = _clean_math_expr(m_eq.group(1))
            if 2 <= len(cand) <= 120:
                return cand
    return ""


def _find_recent_topic(recent_messages: list[dict[str, Any]] | None) -> str:
    if not recent_messages:
        return ""
    for m in reversed(recent_messages[-6:]):
        if m.get("role") == "user":
            t = str(m.get("content") or "").strip()
            if t and not _FOLLOWUP_FRESH_RE.search(t):
                return t[:160]
    return ""


def _extract_deterministic_math_calls(
    effective_txt: str,
    *,
    wants_plot: bool,
    wants_math: bool,
    explicit_python: bool = False,
) -> list[tuple[str, dict[str, Any]]]:
    det: list[tuple[str, dict[str, Any]]] = []

    # Explicit separate plot expressions require one real plotting execution per figure.
    if wants_plot and re.search(
        r"\b(separate|separately|independent)\b|\b(?:two|three|\d+)\s+(?:separate\s+)?(?:plots?|figures?|graphs?|images?)|"
        r"отдельн|(?:два|три)\s+(?:отдельн\w*\s+)?(?:график|изображен)",
        effective_txt,
        re.IGNORECASE,
    ):
        expressions = extract_plot_expressions(effective_txt)
        expressions = [_clean_math_expr(normalize_math_tokens(e)).strip(" .,;") for e in expressions]
        expressions = [e for e in expressions if e and len(e) < 80]
        if 2 <= len(expressions) <= 8:
            return [("plot_function", {"expression": e, "domain": [-10, 10], "title": f"y = {e}"}) for e in expressions]

    # Case A: "Calculate the derivative of EXPR and plot the original function" (EN/RU)
    m_deriv_and_orig = re.search(
        r"(?:calculate|compute|find|вычисли\w*|найди)\s+(?:the\s+)?(?:derivative\s+of|производн\w*\s+(?:от|функции)?)\s+([^\n]+?)\s+(?:and|и)\s+(?:plot|graph|построй\w*\s+график|нарисуй\w*\s+график)\s+(?:the\s+)?(?:original\s+function|исходн\w*\s+функц\w*)",
        effective_txt,
        re.IGNORECASE,
    )
    if m_deriv_and_orig:
        expr = _clean_math_expr(m_deriv_and_orig.group(1))
        if expr and len(expr) <= 120:
            det.append(("differentiate", {"expression": expr}))
            det.append(("plot_function", {"expression": expr, "domain": [-10, 10], "title": f"y = {expr}"}))
            return det

    # Case B: "Plot the derivative of EXPR"
    m_plot_deriv = re.search(
        r"(?:plot|graph|построй\w*\s+график\w*|нарисуй\w*\s+график\w*)\s+(?:of\s+)?(?:the\s+)?(?:derivative\s+of|производн\w*\s+от|производн\w*)\s+([^\n]+)",
        effective_txt,
        re.IGNORECASE,
    )
    if m_plot_deriv:
        expr = _clean_math_expr(m_plot_deriv.group(1))
        if expr:
            det.append(
                (
                    "python_execute",
                    {
                        "code": (
                            "import numpy as np, sympy as sp, matplotlib.pyplot as plt\n"
                            "from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor\n"
                            "x = sp.Symbol('x')\n"
                            "tr = standard_transformations + (implicit_multiplication_application, convert_xor)\n"
                            f"f = parse_expr({expr!r}, local_dict={{'x': x}}, transformations=tr)\n"
                            "df = sp.simplify(sp.diff(f, x))\n"
                            "xs = np.linspace(-6.5, 6.5, 500)\n"
                            "fn_df = sp.lambdify(x, df, 'numpy')\n"
                            "ys = np.array(fn_df(xs), dtype=float)\n"
                            "fig, ax = plt.subplots(figsize=(7, 4))\n"
                            "ax.plot(xs, ys, linewidth=2, label=f'd/dx ({sp.latex(f)}) = {sp.latex(df)}')\n"
                            "ax.axhline(0, color='#888', lw=0.8)\n"
                            "ax.grid(True, alpha=0.25)\n"
                            "ax.legend()\n"
                            "ax.set_title(f'Derivative: {df}')\n"
                            "plt.tight_layout()\n"
                            "print('Derivative:', df)\n"
                        )
                    },
                )
            )
        return det

    if wants_plot:
        # Multi-function plot: "Plot sin(x) and cos(x) on the same graph"
        m_multi = re.search(
            r"(?:plot|graph|draw|построй\w*\s+график\w*|нарисуй\w*\s+график\w*)\s+([^\n]+?)\s+(?:and|и)\s+([^\n]+?)(?:\s+(?:on\s+the\s+same|together|на\s+одном|from|от)\b.*)?$",
            effective_txt,
            re.IGNORECASE,
        )
        if m_multi:
            e1 = _clean_math_expr(m_multi.group(1))
            e2 = _clean_math_expr(m_multi.group(2))
            if (
                e1
                and e2
                and len(e1) <= 50
                and len(e2) <= 50
                and not re.search(r"\b(show|display|tell|explain|покажи|расскажи|matplotlib|python|two|separate|отдельн)\b", f"{e1} {e2}", re.IGNORECASE)
                and any(ch in f"{e1}{e2}" for ch in ("x", "sin", "cos", "tan", "^", "*", "+", "-"))
            ):
                e1_clean = e1.split("=", 1)[1].strip() if "=" in e1 else e1
                e2_clean = e2.split("=", 1)[1].strip() if "=" in e2 else e2
                det.append(
                    (
                        "python_execute",
                        {
                            "code": (
                                "import numpy as np, sympy as sp, matplotlib.pyplot as plt\n"
                                "from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor\n"
                                "x = sp.Symbol('x')\n"
                                "tr = standard_transformations + (implicit_multiplication_application, convert_xor)\n"
                                f"exprs = [{e1_clean!r}, {e2_clean!r}]\n"
                                "xs = np.linspace(-10, 10, 600)\n"
                                "fig, ax = plt.subplots(figsize=(7.5, 4.5))\n"
                                "for raw_e in exprs:\n"
                                "    ex = parse_expr(raw_e, local_dict={'x': x}, transformations=tr)\n"
                                "    fn = sp.lambdify(x, ex, modules=['numpy'])\n"
                                "    ys = np.where(np.isfinite(np.array(fn(xs), dtype=float)), np.array(fn(xs), dtype=float), np.nan)\n"
                                "    ax.plot(xs, ys, linewidth=2.0, label=f'y = {ex}')\n"
                                "ax.axhline(0, color='#888', linewidth=0.8, alpha=0.6)\n"
                                "ax.axvline(0, color='#888', linewidth=0.8, alpha=0.6)\n"
                                "ax.grid(True, alpha=0.25)\n"
                                "ax.legend()\n"
                                f"ax.set_title({f'{e1_clean} & {e2_clean}'!r})\n"
                                "plt.tight_layout()\n"
                                "print('Plotted:', ', '.join(exprs))\n"
                            )
                        },
                    )
                )
                return det

        # Domain extraction independently of trailing tool/display phrase
        m_dom = re.search(r"(?:from|от)\s+(-?\d+(?:\.\d+)?)\s+(?:to|до)\s+(-?\d+(?:\.\d+)?)", effective_txt, re.IGNORECASE)
        dom = [float(m_dom.group(1)), float(m_dom.group(2))] if m_dom else [-10, 10]
        m_plot = re.search(
            r"(?:plot|graph|draw|построй\w*\s+график\w*|нарисуй\w*\s+график\w*)\s+([^\n]+)$",
            effective_txt,
            re.IGNORECASE,
        )
        if m_plot:
            raw_body = re.sub(r"\s+(?:from|от)\s+-?\d+(?:\.\d+)?\s+(?:to|до)\s+-?\d+(?:\.\d+)?\b.*$", "", m_plot.group(1), flags=re.IGNORECASE)
            expr = _clean_math_expr(raw_body)
            if "=" in expr:
                expr = expr.split("=", 1)[1].strip()
            if (
                expr
                and len(expr) <= 60
                and not re.search(r"\b(it|that|this|histogram|scatter|bar|pie|vector|surface|separate|two|график|отдельн)\b", expr, re.IGNORECASE)
                and re.search(r"[x0-9]|sin|cos|tan|exp|log|sqrt", expr, re.IGNORECASE)
            ):
                det.append(("plot_function", {"expression": expr, "domain": dom, "title": f"y = {expr}"}))
                return det

    if not wants_math:
        return det

    # Physics / engineering: conversion + kinetic energy / kinematics ONLY when explicit numeric quantities parse cleanly
    m_ke = re.search(
        r"(\d+(?:\.\d+)?)\s*(km/h|m/s|mph|км/ч|м/с).*?(\d+(?:\.\d+)?)\s*(kg|g|кг)",
        effective_txt,
        re.IGNORECASE | re.DOTALL,
    )
    if not m_ke:
        m_ke2 = re.search(
            r"(\d+(?:\.\d+)?)\s*(kg|g|кг).*?(\d+(?:\.\d+)?)\s*(km/h|m/s|mph|км/ч|м/с)",
            effective_txt,
            re.IGNORECASE | re.DOTALL,
        )
        if m_ke2 and re.search(r"kinetic\s+energy|кинетическ", effective_txt, re.IGNORECASE):
            det.append(
                (
                    "physics_calculate",
                    {
                        "formula": "kinetic_energy",
                        "inputs": {"mass": f"{m_ke2.group(1)} {m_ke2.group(2)}", "velocity": f"{m_ke2.group(3)} {m_ke2.group(4)}"},
                    },
                )
            )
            return det
    elif re.search(r"kinetic\s+energy|кинетическ", effective_txt, re.IGNORECASE):
        det.append(
            (
                "physics_calculate",
                {
                    "formula": "kinetic_energy",
                    "inputs": {"velocity": f"{m_ke.group(1)} {m_ke.group(2)}", "mass": f"{m_ke.group(3)} {m_ke.group(4)}"},
                },
            )
        )
        return det

    m_conv = re.search(
        r"(?:convert|перевед\w*)\s+(\d+(?:\.\d+)?)\s*([a-zA-Z/^0-9*._-]+)\s+(?:to|into|in|в)\s+([a-zA-Z/^0-9*._-]+)",
        effective_txt,
        re.IGNORECASE,
    )
    if m_conv:
        det.append(
            (
                "physics_calculate",
                {
                    "formula": "unit_convert",
                    "inputs": {"value": float(m_conv.group(1)), "from_unit": m_conv.group(2), "to_unit": m_conv.group(3)},
                },
            )
        )
        return det

    mats = _extract_matrix_literals(effective_txt)
    if mats and re.search(r"\b(det|determinant|определител\w*)\b", effective_txt, re.IGNORECASE):
        det.append(("matrix_operation", {"operation": "det", "matrices": [mats[0]]}))
    elif mats and re.search(r"\b(inv|inverse|обратн\w*)\b", effective_txt, re.IGNORECASE):
        det.append(("matrix_operation", {"operation": "inv", "matrices": [mats[0]]}))
    elif mats and re.search(r"\b(eigen|eigenvalue|eigenvalues|собственн\w*)\b", effective_txt, re.IGNORECASE):
        det.append(("matrix_operation", {"operation": "eigen", "matrices": [mats[0]]}))
    elif len(mats) >= 2 and re.search(r"\b(solve|реши\w*)\b", effective_txt, re.IGNORECASE):
        det.append(("matrix_operation", {"operation": "solve", "matrices": mats[:2]}))
    else:
        m_solve = re.search(r"\b(?:solve|реши\w*)\s+(?:for\s+\w+\s*:\s*)?([^\n]+)", effective_txt, re.IGNORECASE)
        m_diff = re.search(r"\b(?:differentiate|derivative\s+of|продифференцируй\w*|производн\w*\s+(?:от|функции)?)\s+([^\n]+)", effective_txt, re.IGNORECASE)
        m_int = re.search(r"\b(?:integrate|integral\s+of|проинтегрируй\w*|интеграл\w*\s+(?:от)?)\s+([^\n]+?)(?:\s+(?:from|от)\s+([^\s]+)\s+(?:to|до)\s+([^\s.,;?!]+))?$", effective_txt, re.IGNORECASE)
        if m_solve and "=" in m_solve.group(1):
            eq_clean = _clean_math_expr(m_solve.group(1))
            if eq_clean:
                det.append(("solve_equation", {"equation": eq_clean}))
        elif m_diff:
            expr = _clean_math_expr(m_diff.group(1))
            if expr and len(expr) <= 120:
                det.append(("differentiate", {"expression": expr}))
        elif m_int:
            expr = _clean_math_expr(m_int.group(1))
            if expr and len(expr) <= 120:
                args: dict[str, Any] = {"expression": expr}
                if m_int.group(2) and m_int.group(3):
                    args["bounds"] = [m_int.group(2), m_int.group(3)]
                det.append(("integrate", args))
        else:
            arith_txt = re.sub(
                r"\s+(?:using|with|via|in|с\s+помощью|через)\s+(?:the\s+)?(?:python|питон)(?:\s+tool)?[.!?\s]*$",
                "",
                effective_txt,
                flags=re.IGNORECASE,
            ).strip()
            m_calc = re.search(
                r"(?:calc|calculate|compute|evaluate|what\s+is|вычисли\w*|посчитай\w*)\s+([0-9+\-*/^().\s]{3,80})[?\s.!]*$",
                arith_txt,
                re.IGNORECASE,
            )
            if m_calc and re.search(r"\d[\s)]*(?:\*\*|[\^*/+-])", m_calc.group(1)):
                expr_c = _clean_math_expr(m_calc.group(1))
                if explicit_python:
                    py_expr = expr_c.replace("^", "**")
                    det.append(("python_execute", {"code": f"result = {py_expr}\nprint(result)"}))
                else:
                    det.append(("calculate", {"expression": expr_c}))
    return det


def route_intent_and_tier(
    prompt: str,
    *,
    tools_enabled: bool,
    search_enabled: bool,
    supports_native: bool,
    has_images: bool = False,
    has_documents: bool = False,
    recent_messages: list[dict[str, Any]] | None = None,
    default_research_depth: str = "auto",
) -> RoutingDecision:
    """Classify EN/RU multi-label intents with follow-up context and produce a 3-tier plan."""
    txt = prompt.strip()
    follow_ctx = ""

    if not txt:
        return RoutingDecision(
            intents=["casual_conversation"],
            confidence=0.9,
            tier="A",
            recommended_tools=[],
            requires_fresh_information=False,
            estimated_complexity="low",
            research_depth="none",
            research_budget=0,
            verification_required=False,
            reasoning_level="minimal",
        )

    # Check casual greetings strictly first (unless attachments exist)
    if _CASUAL_RE.match(txt) and not has_images and not has_documents:
        return RoutingDecision(
            intents=["casual_conversation"],
            confidence=0.95,
            tier="A",
            recommended_tools=[],
            requires_fresh_information=False,
            estimated_complexity="low",
            research_depth="none",
            research_budget=0,
            verification_required=False,
            reasoning_level="minimal",
        )

    # Context-aware follow-up inheritance
    is_followup_plot = bool(_FOLLOWUP_PLOT_RE.match(txt))
    is_followup_calc_it = bool(
        re.search(
            r"\b(?:calculate|compute|evaluate|solve|вычисли\w*|посчитай\w*|реши\w*)\s+(?:it|that|this|это|его)\b",
            txt,
            re.IGNORECASE,
        )
    )
    is_followup_check = bool(_FOLLOWUP_CHECK_RE.search(txt)) or is_followup_calc_it
    is_followup_fresh = bool(_FOLLOWUP_FRESH_RE.search(txt))

    effective_txt = txt
    if is_followup_plot:
        prev_expr = _find_recent_expression(recent_messages)
        if prev_expr:
            follow_ctx = prev_expr
            effective_txt = f"plot {prev_expr}"
    elif is_followup_check:
        prev_expr = _find_recent_expression(recent_messages)
        if prev_expr:
            follow_ctx = prev_expr
            if is_followup_calc_it and re.search(r"\b(?:python|питон)\b", txt, re.IGNORECASE):
                effective_txt = f"use python to calculate {prev_expr}"
            else:
                effective_txt = f"solve {prev_expr}" if "=" in prev_expr else f"calculate {prev_expr}"
    elif is_followup_fresh:
        prev_topic = _find_recent_topic(recent_messages)
        if prev_topic:
            follow_ctx = prev_topic
            effective_txt = f"{prev_topic} {txt}"

    intents: list[str] = []
    urls = _URL_RE.findall(effective_txt)
    has_fresh = bool(urls) or bool(_CURRENT_INFO_RE.search(effective_txt)) or is_followup_fresh
    has_tech_res = bool(_TECH_RESEARCH_RE.search(effective_txt))
    has_acad = bool(_ACADEMIC_RE.search(effective_txt))
    has_math_expl = bool(_MATH_EXPLAIN_RE.search(effective_txt))
    has_explicit_action = bool(_EXPLICIT_TOOL_ACTION_RE.search(effective_txt))
    explain_only = has_math_expl and not has_explicit_action
    has_plot = is_followup_plot or (bool(_PLOT_RE.search(effective_txt)) and not explain_only)
    has_math_num = bool(re.search(r"\d+\s*(?:\*\*|[\^*/+-])\s*\d+", effective_txt))
    has_math_comp = bool(_MATH_COMP_RE.search(effective_txt)) or has_math_num or is_followup_check
    prog_scan_txt = _NEGATED_CODE_RE.sub(" ", effective_txt)
    has_prog = bool(_PROGRAMMING_RE.search(prog_scan_txt))
    wants_files = bool(
        re.search(
            r"(?:\b(create|generate|write|export|save|make|build|give|provide|deliver|send|output|"
            r"создай\w*|сгенерируй\w*|сохрани\w*|экспортируй\w*|сделай\w*|выдай\w*|пришли\w*|предоставь\w*|"
            r"(?:д|л)ай(?:\s+мне)?)\b.*"
            r"(?:\b(?:files?|download(?:able)?|txt|xlsx|docx|pdf|pptx|odt|ods|zip|tar\.gz|"
            r"c|cc|cpp|cxx|h|hh|hpp|hxx|py|js|ts|html|css|json|yaml|yml|toml|csv|"
            r"report|spreadsheet|archive|файл\w*|скачать|скачивани\w*|отч[её]т\w*|таблиц\w*|архив\w*)\b|"
            r"\.[a-z0-9]{1,6}\b|CMakeLists\.txt|Makefile|Dockerfile))|"
            r"(?:\bas\s+(?:a\s+|separate\s+)?downloadable\s+files?\b|в\s+виде\s+(?:отдельн\w*\s+)?(?:скачиваем\w*\s+)?файл\w*)",
            effective_txt,
            re.IGNORECASE | re.DOTALL,
        )
    ) and not explain_only
    has_exec = bool(_CODE_EXEC_RE.search(effective_txt)) and not explain_only
    has_data = bool(_DATA_ANALYSIS_RE.search(effective_txt)) and not explain_only
    has_doc = has_documents or bool(_DOC_RE.search(effective_txt))
    has_multi = bool(_MULTISTEP_RE.search(effective_txt))
    explicit_python = bool(
        re.search(
            r"\b(?:use|with|using|via|run|execute|in|использу\w*|запусти\w*|выполни\w*|с\s+помощью|через)\s+"
            r"(?:the\s+|your\s+)?(?:python|питон|matplotlib|numpy|pandas|sympy)|"
            r"(?:python|matplotlib)\s+tool\b|"
            r"(?:create|generate|write|создай\w*|сгенерируй\w*)\s+(?:a\s+|an\s+|two\s+|three\s+|\d+\s+)?(?:csv|separate\s+plots?|two\s+separate\s+plots?|three\s+separate\s+plots?|два\s+отдельн\w*\s+график|три\s+отдельн\w*\s+график)",
            effective_txt,
            re.IGNORECASE,
        )
    ) and not explain_only
    explicit_tool_req = bool(
        tools_enabled
        and not explain_only
        and (
            explicit_python
            or has_exec
            or has_plot
            or wants_files
            or bool(
                re.search(
                    r"\b(use\s+(?:your\s+|the\s+)?tool|search\s+(?:for|the\s+web)|find\s+online|look\s+up|"
                    r"использу\w*\s+(?:свой\s+)?инструмент|найди\s+в\s+интернете|поищи\s+в\s+сети)\b",
                    effective_txt,
                    re.IGNORECASE,
                )
            )
        )
    )

    if has_images:
        intents.append("image_understanding")
    if has_doc:
        intents.append("document_analysis")
    if has_acad:
        intents.append("academic_research")
    if has_fresh:
        intents.append("current_information")
    if has_tech_res and (has_fresh or not has_prog or "compare" in effective_txt.lower() or "сравни" in effective_txt.lower() or urls):
        intents.append("technical_research")
    has_explicit_math_task = bool(
        re.search(
            r"\b(calculate|compute|evaluate|solve|differentiate|derivative|integrate|integral|"
            r"determinant|matrix|eigen|convert|kinetic|вычисли\w*|посчитай\w*|реши\w*|производн\w*|интеграл\w*|определител\w*)\b",
            effective_txt,
            re.IGNORECASE,
        )
    )
    if (
        has_math_comp
        and not (has_math_expl and not has_math_num and not _extract_matrix_literals(effective_txt) and "=" not in effective_txt)
        and not (has_plot and not has_explicit_math_task)
    ):
        intents.append("mathematical_computation")
    if has_math_expl:
        intents.append("mathematical_explanation")
    if has_data:
        intents.append("data_analysis")
    if has_plot:
        intents.append("visualisation")
    if has_exec:
        intents.append("code_execution")
    if has_prog:
        intents.append("programming")

    if not intents:
        if _CREATIVE_OR_TRANSLATE_RE.search(txt) or len(txt) < 120:
            intents.append("general_knowledge")
        else:
            intents.append("general_knowledge")

    # Multi-step detection across distinct capability families
    active_families = sum(
        1
        for cond in (
            any(i in intents for i in ("current_information", "technical_research", "academic_research")),
            "mathematical_computation" in intents,
            "visualisation" in intents,
            "programming" in intents or "code_execution" in intents,
            "data_analysis" in intents,
        )
        if cond
    )
    if (has_multi and (active_families >= 1 or has_fresh or has_math_comp)) or active_families >= 2:
        if "multi_step_problem_solving" not in intents:
            intents.append("multi_step_problem_solving")

    # Recommended tools (narrow minimal subset!)
    rec_tools: list[str] = []
    if tools_enabled:
        if wants_files and not explain_only:
            rec_tools.extend(["create_file", "create_files", "export_files"])
        if explicit_python or "code_execution" in intents or "data_analysis" in intents:
            rec_tools.append("python_execute")
        if search_enabled and any(
            i in intents for i in ("current_information", "technical_research", "academic_research")
        ):
            if "academic_research" in intents:
                rec_tools.extend(["search_academic", "web_search", "open_url", "find_in_page"])
            elif _NEWS_RE.search(effective_txt):
                rec_tools.extend(["search_news", "web_search", "open_url"])
            elif urls:
                rec_tools.extend(["open_url", "find_in_page", "web_search"])
            else:
                rec_tools.extend(["web_search", "open_url", "find_in_page"])

        if "mathematical_computation" in intents:
            if re.search(r"km/h|m/s|mph|kg|joule|newton|watt|convert|kinetic|physics|джоул|переведи\s+\d", effective_txt, re.IGNORECASE):
                rec_tools.extend(["physics_calculate", "calculate"])
            elif _extract_matrix_literals(effective_txt) or "matrix" in effective_txt.lower() or "determinant" in effective_txt.lower() or "определител" in effective_txt.lower():
                rec_tools.extend(["matrix_operation", "calculate"])
            elif "solve" in effective_txt.lower() or "реши" in effective_txt.lower() or "=" in effective_txt:
                rec_tools.extend(["solve_equation", "calculate"])
            elif "differentiate" in effective_txt.lower() or "derivative" in effective_txt.lower() or "производн" in effective_txt.lower():
                rec_tools.extend(["differentiate", "calculate"])
            elif "integrate" in effective_txt.lower() or "integral" in effective_txt.lower() or "интеграл" in effective_txt.lower():
                rec_tools.extend(["integrate", "calculate"])
            else:
                rec_tools.extend(["calculate", "solve_equation"])

        if "visualisation" in intents:
            if explicit_python:
                rec_tools.extend(["python_execute", "plot_function"])
            else:
                rec_tools.extend(["plot_function", "python_execute"])
        if (
            "programming" in intents
            and has_multi
            and not (wants_files and not explicit_python and not has_exec and not has_data)
            and "python_execute" not in rec_tools
        ):
            rec_tools.append("python_execute")

    # Deduplicate preserving priority order
    seen_t: set[str] = set()
    rec_tools = [t for t in rec_tools if not (t in seen_t or seen_t.add(t))]

    # Research depth & budget
    needs_search = search_enabled and any(
        i in intents for i in ("current_information", "technical_research", "academic_research")
    )
    if not needs_search:
        r_depth: Literal["none", "quick", "standard", "deep"] = "none"
        r_budget = 0
    elif default_research_depth in ("quick", "standard", "deep"):
        r_depth = default_research_depth  # type: ignore[assignment]
        r_budget = {"quick": 1, "standard": 3, "deep": 5}[r_depth]
    elif "multi_step_problem_solving" in intents and (has_acad or "technical_research" in intents):
        r_depth = "deep"
        r_budget = 5
    elif "technical_research" in intents or "academic_research" in intents or len(urls) >= 2:
        r_depth = "standard"
        r_budget = 3
    else:
        r_depth = "quick"
        r_budget = 1

    # Execution Tier A / B / C
    verification_req = bool(
        is_followup_check
        or "mathematical_computation" in intents
        or "data_analysis" in intents
        or "code_execution" in intents
    )
    if "multi_step_problem_solving" in intents or r_depth in ("standard", "deep") or len(rec_tools) >= 5:
        tier: Literal["A", "B", "C"] = "C"
        complexity: Literal["low", "medium", "high"] = "high"
        reasoning_lvl: Literal["minimal", "standard", "extended"] = "extended"
    elif rec_tools or has_images or has_doc or "programming" in intents:
        tier = "B"
        complexity = "medium"
        reasoning_lvl = "standard" if ("programming" in intents or "mathematical_computation" in intents or has_doc) else "minimal"
    else:
        tier = "A"
        complexity = "low"
        reasoning_lvl = "minimal"

    # Pure explanation / programming write-only turns keep tools empty unless execution, files, or search requested
    if (
        "programming" in intents
        and "code_execution" not in intents
        and "visualisation" not in intents
        and "mathematical_computation" not in intents
        and not explicit_python
        and not explicit_tool_req
        and not wants_files
        and not needs_search
    ):
        rec_tools = []
        tier = "B"
        complexity = "medium"
        reasoning_lvl = "standard"

    # Deterministic pre-calls for smaller models OR verified unambiguous math/plot/quick-web turns
    det_calls: list[tuple[str, dict[str, Any]]] = []
    separate_figures = has_plot and bool(
        re.search(
            r"\b(separate|separately|independent)\b|\b(?:two|three|\d+)\s+(?:separate\s+)?(?:plots?|figures?|graphs?|images?)|"
            r"отдельн|(?:два|три)\s+(?:отдельн\w*\s+)?(?:график|изображен)",
            effective_txt,
            re.IGNORECASE,
        )
    )
    if tools_enabled and (not supports_native or explicit_python or separate_figures or (verification_req and not has_prog)):
        if urls and search_enabled:
            det_calls.append(("open_url", {"url": urls[0]}))
        elif needs_search and not supports_native:
            if "academic_research" in intents:
                det_calls.append(("search_academic", {"query": effective_txt[:240]}))
            elif _NEWS_RE.search(effective_txt):
                det_calls.append(("search_news", {"query": effective_txt[:240]}))
            else:
                det_calls.append(("web_search", {"query": effective_txt[:240], "category": "general"}))

        math_det = _extract_deterministic_math_calls(
            effective_txt,
            wants_plot=has_plot,
            wants_math=("mathematical_computation" in intents),
            explicit_python=explicit_python,
        )
        det_calls.extend(math_det)

    # Heuristic confidence reflects rule specificity (multi-signal matches higher)
    heuristic_conf = 0.72
    if det_calls or _CASUAL_RE.match(txt) or has_images or urls:
        heuristic_conf = 0.94
    elif len(intents) >= 2 or rec_tools:
        heuristic_conf = 0.86

    return RoutingDecision(
        intents=intents,
        confidence=round(heuristic_conf, 2),
        tier=tier,
        recommended_tools=rec_tools,
        requires_fresh_information=has_fresh,
        estimated_complexity=complexity,
        research_depth=r_depth,
        research_budget=r_budget,
        verification_required=verification_req,
        reasoning_level=reasoning_lvl,
        deterministic_calls=det_calls,
        follow_up_context=follow_ctx,
        explicit_tool_requested=explicit_tool_req,
        explicit_python_requested=explicit_python,
    )


def plan_tools_for_turn(
    prompt: str,
    *,
    tools_enabled: bool,
    search_enabled: bool,
    supports_native: bool,
    has_images: bool = False,
    has_documents: bool = False,
    recent_messages: list[dict[str, Any]] | None = None,
) -> IntentToolPlan:
    """Choose only relevant tools for the turn and add deterministic fallback calls if needed."""
    dec = route_intent_and_tier(
        prompt,
        tools_enabled=tools_enabled,
        search_enabled=search_enabled,
        supports_native=supports_native,
        has_images=has_images,
        has_documents=has_documents,
        recent_messages=recent_messages,
    )
    return IntentToolPlan(
        tool_names=set(dec.recommended_tools),
        deterministic_calls=list(dec.deterministic_calls),
        decision=dec,
    )
