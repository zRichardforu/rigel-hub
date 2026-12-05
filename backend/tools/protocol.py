"""Native OpenAI tool calling and stateful streaming fallback tool-protocol parser."""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

from .registry import ToolDefinition


_OPEN_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("<rigel_tool>", "</rigel_tool>", "tag"),
    ("<tool_call>", "</tool_call>", "tag"),
    ("```rigel-tool", "```", "fence"),
)
_UNTRUSTED_OPENS: tuple[tuple[str, str], ...] = (
    ("<untrusted_external_content", "</untrusted_external_content>"),
    ("<untrusted_external_excerpts", "</untrusted_external_excerpts>"),
)
_VALID_JSON_ESCAPES = frozenset('"\\/bfnrtu')
_XML_FUNC_RE = re.compile(r"<function=([A-Za-z0-9_.-]+)\s*>(.*?)(?:</function>|$)", re.DOTALL)
_XML_PARAM_RE = re.compile(r"<parameter=([A-Za-z0-9_.-]+)\s*>(.*?)</parameter>", re.DOTALL)


@dataclass
class ParsedToolCall:
    """Normalized tool call extracted from native API or fallback protocol."""

    call_uid: str
    name: str
    arguments: dict[str, Any]
    source: str  # "native" | "fallback"
    parse_error: str = ""
    raw_text: str = ""


@dataclass
class ToolProtocolResult:
    """Cleaned assistant text alongside parsed tool calls and protocol errors."""

    display_text: str
    tool_calls: list[ParsedToolCall] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _longest_partial_suffix(text: str, candidates: tuple[str, ...]) -> int:
    max_k = 0
    for marker in candidates:
        limit = min(len(text), len(marker) - 1)
        for k in range(limit, 0, -1):
            if text.endswith(marker[:k]) and k > max_k:
                max_k = k
                break
    return max_k


def _scan_json_object(text: str, start: int = 0) -> tuple[str, int, bool] | None:
    """Scan a balanced JSON object starting at the first '{' from `start`.

    Returns `(json_text, end_index_exclusive, closed_cleanly)` or None if no '{' found.
    """
    brace_start = text.find("{", start)
    if brace_start == -1:
        return None

    depth = 0
    in_str = False
    escaped = False
    i = brace_start
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[brace_start : i + 1], i + 1, True
        i += 1
    return text[brace_start:], n, False


def _repair_json_escapes(raw: str) -> str:
    """Escape unescaped control chars and invalid backslash escapes inside JSON string literals."""
    out: list[str] = []
    in_str = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if not in_str:
            out.append(ch)
            if ch == '"':
                in_str = True
            i += 1
            continue

        if ch == "\\":
            if i + 1 < n:
                nxt = raw[i + 1]
                if nxt in _VALID_JSON_ESCAPES:
                    if nxt == "u":
                        hex_part = raw[i + 2 : i + 6]
                        if len(hex_part) == 4 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
                            out.append(raw[i : i + 6])
                            i += 6
                            continue
                        out.append("\\\\u")
                        i += 2
                        continue
                    out.append("\\" + nxt)
                    i += 2
                    continue
                # Invalid JSON escape such as \( or \s inside Python code strings
                out.append("\\\\" + nxt)
                i += 2
                continue
            out.append("\\\\")
            i += 1
            continue

        if ch == '"':
            out.append(ch)
            in_str = False
            i += 1
            continue
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _parse_json_dict_lenient(raw: str) -> tuple[dict[str, Any] | None, str]:
    """Parse a JSON object strictly first, then with deterministic escape repair."""
    candidate = raw.strip()
    if not candidate:
        return None, "Empty JSON tool payload"
    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError as first_err:
        repaired = _repair_json_escapes(candidate)
        try:
            obj = json.loads(repaired)
        except json.JSONDecodeError:
            return None, f"Invalid tool JSON: {first_err.msg} (line {first_err.lineno}, col {first_err.colno})"
    if not isinstance(obj, dict):
        return None, "Tool payload must be a JSON object"
    return obj, ""


def _parse_xml_tool_calls(body: str) -> list[ParsedToolCall]:
    """Parse Qwen3.5/3.6 XML `<function=name><parameter=k>v</parameter></function>` invocations."""
    calls: list[ParsedToolCall] = []
    for fm in _XML_FUNC_RE.finditer(body):
        fn_name = fm.group(1).strip()
        inner = fm.group(2)
        if not fn_name:
            continue
        args: dict[str, Any] = {}
        for pm in _XML_PARAM_RE.finditer(inner):
            pname = pm.group(1).strip()
            pval = pm.group(2)
            if pval.startswith("\r\n"):
                pval = pval[2:]
            elif pval.startswith("\n"):
                pval = pval[1:]
            if pval.endswith("\r\n"):
                pval = pval[:-2]
            elif pval.endswith("\n"):
                pval = pval[:-1]
            stripped = pval.strip()
            if stripped in ("true", "false", "null") or (
                stripped.startswith(("[", "{")) and stripped.endswith(("]", "}"))
            ):
                try:
                    args[pname] = json.loads(stripped)
                    continue
                except Exception:
                    pass
            args[pname] = pval
        calls.append(
            ParsedToolCall(
                call_uid=f"fb_{secrets.token_hex(6)}",
                name=fn_name,
                arguments=args,
                source="fallback",
                raw_text=fm.group(0),
            )
        )
    return calls


def _parse_tool_block_body(body: str, *, allow_unclosed: bool = False) -> tuple[list[ParsedToolCall], str]:
    """Parse one or more tool calls inside a `<rigel_tool>`, `<tool_call>`, or `rigel-tool` block."""
    trimmed = body.strip()
    if not trimmed:
        return [], "Empty tool invocation block"

    if "<function=" in trimmed:
        xml_calls = _parse_xml_tool_calls(trimmed)
        if xml_calls:
            return xml_calls, ""

    calls: list[ParsedToolCall] = []
    errors: list[str] = []
    pos = 0
    n = len(trimmed)
    while pos < n:
        scanned = _scan_json_object(trimmed, pos)
        if scanned is None:
            break
        json_text, end_idx, closed_cleanly = scanned
        pos = end_idx
        if not closed_cleanly:
            if not allow_unclosed:
                errors.append("Unclosed JSON object inside tool invocation")
                break
            # Recover single missing trailing brace only if otherwise valid JSON
            obj, err = _parse_json_dict_lenient(json_text + "}")
            if obj is None:
                errors.append(err or "Incomplete tool JSON payload")
                break
        else:
            obj, err = _parse_json_dict_lenient(json_text)
            if obj is None:
                errors.append(err)
                continue

        raw_name = obj.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            errors.append("Tool JSON object missing string 'name'")
            continue
        raw_args = obj.get("arguments")
        if raw_args is None:
            parsed_args: dict[str, Any] = {}
        elif isinstance(raw_args, str):
            parsed_dict, arg_err = _parse_json_dict_lenient(raw_args)
            if parsed_dict is None:
                calls.append(
                    ParsedToolCall(
                        call_uid=f"fb_{secrets.token_hex(6)}",
                        name=raw_name.strip(),
                        arguments={},
                        source="fallback",
                        parse_error=arg_err,
                        raw_text=json_text,
                    )
                )
                continue
            parsed_args = parsed_dict
        elif isinstance(raw_args, dict):
            parsed_args = raw_args
        else:
            calls.append(
                ParsedToolCall(
                    call_uid=f"fb_{secrets.token_hex(6)}",
                    name=raw_name.strip(),
                    arguments={},
                    source="fallback",
                    parse_error="Tool 'arguments' must be a JSON object",
                    raw_text=json_text,
                )
            )
            continue

        calls.append(
            ParsedToolCall(
                call_uid=f"fb_{secrets.token_hex(6)}",
                name=raw_name.strip(),
                arguments=parsed_args,
                source="fallback",
                raw_text=json_text,
            )
        )

    if not calls and not errors:
        errors.append("Unrecognized tool invocation syntax")
    return calls, "; ".join(errors)


def merge_native_tool_call_deltas(
    accum: dict[int, dict[str, Any]], deltas: list[dict[str, Any]]
) -> None:
    """Accumulate OpenAI-compatible streaming tool_calls delta fragments."""
    for d in deltas:
        idx = int(d.get("index", 0))
        entry = accum.setdefault(
            idx, {"id": d.get("id") or f"call_{secrets.token_hex(6)}", "name": "", "arguments": ""}
        )
        if d.get("id"):
            entry["id"] = d["id"]
        fn = d.get("function") or {}
        if fn.get("name"):
            entry["name"] += fn["name"]
        if fn.get("arguments"):
            entry["arguments"] += fn["arguments"]


def finalize_native_tool_calls(accum: dict[int, dict[str, Any]]) -> list[ParsedToolCall]:
    """Convert accumulated native tool_calls deltas into validated ParsedToolCall entries."""
    calls: list[ParsedToolCall] = []
    for idx in sorted(accum.keys()):
        item = accum[idx]
        name = item["name"].strip()
        if not name:
            continue
        raw_args = item["arguments"].strip() or "{}"
        parsed_args, parse_err = _parse_json_dict_lenient(raw_args)
        calls.append(
            ParsedToolCall(
                call_uid=item["id"],
                name=name,
                arguments=parsed_args if parsed_args is not None else {},
                source="native",
                parse_error=parse_err,
                raw_text=raw_args,
            )
        )
    return calls


class ToolProtocolStreamFilter:
    """Stateful chunk-by-chunk filter isolating tool markers from visible assistant prose.

    Prevents `<rigel_tool>`, `<tool_call>`, and ```` ```rigel-tool ```` blocks (including
    split markers across SSE chunks and missing closing tags) from leaking into Markdown/KaTeX,
    while passing ordinary code fences and untrusted external excerpts untouched.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._state = "TEXT"  # TEXT | IN_TOOL | IN_CODE_FENCE | IN_UNTRUSTED
        self._tool_kind = ""
        self._tool_close = ""
        self._tool_buf = ""
        self._untrusted_close = ""
        self.tool_calls: list[ParsedToolCall] = []
        self.errors: list[str] = []

    def _find_fence_end(self, text: str, start: int = 0) -> int:
        return text.find("```", start)

    def _find_tool_block_end(self) -> tuple[int, int] | None:
        """Locate end of current tool block (explicit closing tag/fence)."""
        if self._tool_kind == "tag":
            idx = self._tool_buf.find(self._tool_close)
            if idx != -1:
                return idx, idx + len(self._tool_close)
            return None

        # Fence mode (```rigel-tool): look for balanced JSON first so ``` inside Python strings cannot prematurely close it
        scanned = _scan_json_object(self._tool_buf, 0)
        if scanned is not None and scanned[2]:
            after_json = scanned[1]
            fence_idx = self._tool_buf.find("```", after_json)
            if fence_idx != -1:
                return after_json, fence_idx + 3
        else:
            fence_idx = self._tool_buf.find("\n```")
            if fence_idx != -1:
                return fence_idx, fence_idx + 4
        return None

    def feed(self, chunk: str) -> str:
        """Consume a streaming content chunk and return safe visible display delta."""
        if not chunk:
            return ""
        self._buf += chunk
        visible: list[str] = []

        while self._buf:
            if self._state == "IN_TOOL":
                self._tool_buf += self._buf
                self._buf = ""
                end_span = self._find_tool_block_end()
                if end_span is not None:
                    body_end, close_end = end_span
                    body = self._tool_buf[:body_end]
                    rest = self._tool_buf[close_end:]
                    self._tool_buf = ""
                    self._state = "TEXT"
                    parsed, err = _parse_tool_block_body(body, allow_unclosed=False)
                    self.tool_calls.extend(parsed)
                    if err:
                        self.errors.append(err)
                    self._buf = rest.lstrip("\r\n")
                    continue
                break

            if self._state == "IN_CODE_FENCE":
                idx = self._find_fence_end(self._buf)
                if idx != -1:
                    visible.append(self._buf[: idx + 3])
                    self._buf = self._buf[idx + 3 :]
                    self._state = "TEXT"
                    continue
                hold = _longest_partial_suffix(self._buf, ("```",))
                if hold == 0:
                    visible.append(self._buf)
                    self._buf = ""
                elif len(self._buf) > hold:
                    visible.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                break

            if self._state == "IN_UNTRUSTED":
                idx = self._buf.find(self._untrusted_close)
                if idx != -1:
                    end_i = idx + len(self._untrusted_close)
                    visible.append(self._buf[:end_i])
                    self._buf = self._buf[end_i:]
                    self._state = "TEXT"
                    continue
                hold = _longest_partial_suffix(self._buf, (self._untrusted_close,))
                if hold == 0:
                    visible.append(self._buf)
                    self._buf = ""
                elif len(self._buf) > hold:
                    visible.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                break

            # STATE == TEXT: find earliest tool open, ordinary code fence, or untrusted span
            best_idx = -1
            best_kind = ""
            best_spec: Any = None

            for open_m, close_m, kind in _OPEN_MARKERS:
                idx = self._buf.find(open_m)
                if idx != -1 and (best_idx == -1 or idx < best_idx):
                    best_idx = idx
                    best_kind = "tool"
                    best_spec = (open_m, close_m, kind)

            fence_idx = self._buf.find("```")
            if fence_idx != -1:
                # Distinguish ```rigel-tool from ordinary ```lang fences
                tail_after = self._buf[fence_idx:]
                if len(tail_after) < len("```rigel-tool") and "```rigel-tool".startswith(tail_after):
                    # Wait for more characters before deciding whether this fence is rigel-tool or ordinary code
                    if best_idx == -1 or fence_idx <= best_idx:
                        if fence_idx > 0:
                            visible.append(self._buf[:fence_idx])
                            self._buf = self._buf[fence_idx:]
                        break
                elif not tail_after.startswith("```rigel-tool"):
                    if best_idx == -1 or fence_idx < best_idx:
                        best_idx = fence_idx
                        best_kind = "code_fence"
                        best_spec = None

            for u_open, u_close in _UNTRUSTED_OPENS:
                uidx = self._buf.find(u_open)
                if uidx != -1 and (best_idx == -1 or uidx < best_idx):
                    best_idx = uidx
                    best_kind = "untrusted"
                    best_spec = (u_open, u_close)

            if best_idx != -1:
                if best_idx > 0:
                    visible.append(self._buf[:best_idx])
                if best_kind == "tool":
                    open_m, close_m, kind = best_spec
                    self._buf = self._buf[best_idx + len(open_m) :]
                    self._state = "IN_TOOL"
                    self._tool_kind = kind
                    self._tool_close = close_m
                    self._tool_buf = ""
                    continue
                if best_kind == "code_fence":
                    visible.append("```")
                    self._buf = self._buf[best_idx + 3 :]
                    self._state = "IN_CODE_FENCE"
                    continue
                if best_kind == "untrusted":
                    u_open, u_close = best_spec
                    visible.append(self._buf[best_idx : best_idx + len(u_open)])
                    self._buf = self._buf[best_idx + len(u_open) :]
                    self._state = "IN_UNTRUSTED"
                    self._untrusted_close = u_close
                    continue

            hold_candidates = tuple(m[0] for m in _OPEN_MARKERS) + ("```",) + tuple(u[0] for u in _UNTRUSTED_OPENS)
            hold = _longest_partial_suffix(self._buf, hold_candidates)
            if hold == 0:
                visible.append(self._buf)
                self._buf = ""
            elif len(self._buf) > hold:
                visible.append(self._buf[:-hold])
                self._buf = self._buf[-hold:]
            break

        return "".join(visible)

    def flush(self) -> tuple[str, list[ParsedToolCall], list[str]]:
        """Finalize stream, recovering valid unclosed tool calls without leaking protocol."""
        trailing = ""
        if self._state == "IN_TOOL":
            body = self._tool_buf + self._buf
            self._tool_buf = ""
            self._buf = ""
            self._state = "TEXT"
            parsed, err = _parse_tool_block_body(body, allow_unclosed=True)
            self.tool_calls.extend(parsed)
            if err:
                self.errors.append(err)
        elif self._buf:
            # Strip trailing stray closing tool markers if model emitted an orphan close tag
            rem = self._buf
            self._buf = ""
            if rem.strip() not in ("</rigel_tool>", "</tool_call>"):
                trailing = rem

        return trailing, list(self.tool_calls), list(self.errors)


def extract_fallback_tool_calls(text: str) -> ToolProtocolResult:
    """Extract only explicit <rigel_tool> / <tool_call> or ```rigel-tool blocks; never arbitrary JSON or code."""
    flt = ToolProtocolStreamFilter()
    vis1 = flt.feed(text or "")
    vis2, calls, errs = flt.flush()
    cleaned = (vis1 + vis2).strip()
    return ToolProtocolResult(display_text=cleaned, tool_calls=calls, errors=errs)


def build_fallback_tool_instructions(tools: list[ToolDefinition]) -> str:
    """Render concise instructions for smaller models lacking reliable native tool calling."""
    if not tools:
        return ""
    lines = [
        "You have access to structured tools. ONLY invoke a tool when needed; do not execute ordinary code examples.",
        "To invoke a tool, output exactly:",
        '<rigel_tool>{"name": "<tool_name>", "arguments": { ... }}</rigel_tool>',
        "Always close with </rigel_tool> and escape backslashes properly inside JSON strings.",
        "Available tools:",
    ]
    for t in tools:
        req = t.parameters.get("required") or []
        props = list((t.parameters.get("properties") or {}).keys())
        lines.append(f"- {t.name}({', '.join(props)}) [required: {', '.join(req)}]: {t.description}")
    return "\n".join(lines)
