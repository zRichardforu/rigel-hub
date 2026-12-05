"""Legacy malformed assistant response detection and safe context sanitization."""

from __future__ import annotations

import re
from typing import Any


_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_LEGACY_CHATML_LEAK_RE = re.compile(
    r"(?:<\|im_end\|>\s*<\|im_start\|>\s*(?:system|user|assistant|bot)\b|"
    r"<\|im_start\|>\s*(?:system|user|bot)\b|"
    r"<\|eot_id\|>\s*<\|start_header_id\|>)",
    re.IGNORECASE,
)


def classify_legacy_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Identify known malformed legacy assistant messages without mutating legitimate code or user text."""
    if msg.get("role") != "assistant":
        return {"is_malformed": False, "reason": ""}

    content = str(msg.get("content") or "")
    if not content.strip():
        return {"is_malformed": False, "reason": ""}

    # Ignore content inside fenced code blocks so legitimate ChatML/tokenizer docs aren't flagged
    outside_fences = _CODE_FENCE_RE.sub(" ", content)

    if _LEGACY_CHATML_LEAK_RE.search(outside_fences):
        return {
            "is_malformed": True,
            "reason": "Legacy simulated multi-turn ChatML loop (<|im_start|>/<|im_end|>).",
        }

    # Repeated single-token/punctuation collapse (e.g. "GGGGGGGGGG..." from corrupt weights)
    stripped = outside_fences.strip()
    if len(stripped) >= 24:
        no_ws = re.sub(r"\s+", "", stripped)
        if len(no_ws) >= 20:
            most_common = max(no_ws.count(ch) for ch in set(no_ws[:16]))
            if (most_common / len(no_ws)) >= 0.85:
                return {
                    "is_malformed": True,
                    "reason": "Degenerate repeated character loop in legacy output.",
                }

    return {"is_malformed": False, "reason": ""}
