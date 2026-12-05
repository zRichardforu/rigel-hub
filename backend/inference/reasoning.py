"""Unified stateful streaming reasoning parser independent of model-specific delimiter formats."""

from __future__ import annotations

import re
from typing import Any


# Ordered multi-format reasoning tag pairs supported across local GGUF checkpoints:
# - Gemma 4: `<|channel>thought\n...\n<channel|>`
# - Qwen3 / VibeThinker / DeepSeek: `<think>...</think>`
# - Generic XML-style: `<thought>...</thought>`
_OPEN_CLOSE_PAIRS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("<|channel>thought", ("<channel|>",), "gemma4_channel"),
    ("<think>", ("</think>",), "think_tags"),
    ("<thought>", ("</thought>",), "thought_tags"),
)
_ALL_OPEN_TAGS = tuple(pair[0] for pair in _OPEN_CLOSE_PAIRS)
_MAX_OPEN_LEN = max(len(t) for t in _ALL_OPEN_TAGS)
_MAX_CLOSE_LEN = max(len(c) for pair in _OPEN_CLOSE_PAIRS for c in pair[1])
_ORPHAN_MARKER_RE = re.compile(r"(?:</?(?:think|thought)>|<\|channel>thought|<channel\|>)")


class ReasoningStreamParser:
    """Stateful chunk-by-chunk parser separating model reasoning from final content.

    Handles delimiters split arbitrarily across SSE chunks, native `reasoning_content`
    fields, multiple reasoning blocks in a turn, and ignores tag literals inside
    Markdown fenced code blocks (``` ... ```).
    """

    def __init__(self, expected_format: str = "auto") -> None:
        self.expected_format = expected_format
        self._buf = ""
        self._in_think = False
        self._active_close_tags: tuple[str, ...] = ()
        self._in_fence = False
        self.detected_format: str | None = None

    def _longest_partial_suffix(self, text: str, candidates: tuple[str, ...]) -> int:
        max_k = 0
        for tag in candidates:
            # Check strict prefixes of `tag` against the tail of `text`
            for k in range(min(len(text), len(tag) - 1), 0, -1):
                if text.endswith(tag[:k]) and k > max_k:
                    max_k = k
                    break
        return max_k

    def _update_fence_state(self, emitted_content: str) -> None:
        if "```" not in emitted_content:
            return
        if emitted_content.count("```") % 2 == 1:
            self._in_fence = not self._in_fence

    def feed(self, content_chunk: str = "", native_reasoning_chunk: str = "") -> tuple[str, str]:
        """Consume a streaming chunk and return `(reasoning_delta, content_delta)`."""
        r_out: list[str] = []
        c_out: list[str] = []

        if native_reasoning_chunk:
            r_out.append(native_reasoning_chunk)
            if self.detected_format is None:
                self.detected_format = "native_field"

        if content_chunk:
            self._buf += content_chunk

        while self._buf:
            if self._in_think:
                # Find earliest closing delimiter inside current reasoning block
                best_idx = -1
                best_close = ""
                for ctag in self._active_close_tags:
                    idx = self._buf.find(ctag)
                    if idx != -1 and (best_idx == -1 or idx < best_idx):
                        best_idx = idx
                        best_close = ctag
                if best_idx != -1:
                    if best_idx > 0:
                        r_out.append(self._buf[:best_idx])
                    self._buf = self._buf[best_idx + len(best_close) :].lstrip("\r\n")
                    self._in_think = False
                    self._active_close_tags = ()
                    continue

                # Keep enough tail chars in case a closing delimiter spans chunk boundaries
                keep = self._longest_partial_suffix(self._buf, self._active_close_tags)
                if keep == 0:
                    # Also hold if trailing characters could start a fence? Not needed inside reasoning
                    r_out.append(self._buf)
                    self._buf = ""
                elif len(self._buf) > keep:
                    r_out.append(self._buf[:-keep])
                    self._buf = self._buf[-keep:]
                break

            # Not inside reasoning: scan for an opening reasoning delimiter outside code fences
            if not self._in_fence:
                best_idx = -1
                best_pair: tuple[str, tuple[str, ...], str] | None = None
                for pair in _OPEN_CLOSE_PAIRS:
                    idx = self._buf.find(pair[0])
                    if idx != -1 and (best_idx == -1 or idx < best_idx):
                        best_idx = idx
                        best_pair = pair
                # Check whether a fenced code block starts BEFORE that opening tag
                fence_idx = self._buf.find("```")
                if best_pair is not None and (fence_idx == -1 or best_idx < fence_idx):
                    pre = self._buf[:best_idx]
                    # Avoid leaving an extra leading newline/space artifact if Reasoning came right at start
                    if pre:
                        c_out.append(pre)
                        self._update_fence_state(pre)
                    self._buf = self._buf[best_idx + len(best_pair[0]) :]
                    if self._buf.startswith("\r\n"):
                        self._buf = self._buf[2:]
                    elif self._buf.startswith("\n"):
                        self._buf = self._buf[1:]
                    self._in_think = True
                    self._active_close_tags = best_pair[1]
                    self.detected_format = best_pair[2]
                    continue

                if fence_idx != -1:
                    chunk_pre = self._buf[: fence_idx + 3]
                    c_out.append(chunk_pre)
                    self._update_fence_state(chunk_pre)
                    self._buf = self._buf[fence_idx + 3 :]
                    continue

                # Hold back partial opening delimiter OR partial closing/fence marker if at end of buffer
                hold = max(
                    self._longest_partial_suffix(self._buf, _ALL_OPEN_TAGS),
                    self._longest_partial_suffix(self._buf, ("```",)),
                )
                if hold == 0:
                    c_out.append(self._buf)
                    self._update_fence_state(self._buf)
                    self._buf = ""
                elif len(self._buf) > hold:
                    emit = self._buf[:-hold]
                    c_out.append(emit)
                    self._update_fence_state(emit)
                    self._buf = self._buf[-hold:]
                break
            else:
                # Inside a Markdown code fence: look only for closing ``` before checking tags again
                fence_idx = self._buf.find("```")
                if fence_idx != -1:
                    emit = self._buf[: fence_idx + 3]
                    c_out.append(emit)
                    self._update_fence_state(emit)
                    self._buf = self._buf[fence_idx + 3 :]
                    continue
                hold = self._longest_partial_suffix(self._buf, ("```",))
                if hold == 0:
                    c_out.append(self._buf)
                    self._buf = ""
                elif len(self._buf) > hold:
                    c_out.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                break

        return "".join(r_out), "".join(c_out)

    def flush(self) -> tuple[str, str]:
        """Flush buffered tail once streaming finishes or cancels."""
        rem = self._buf
        self._buf = ""
        if self._in_think:
            return rem, ""
        # Strip an unmatched solitary closing marker if a backend started mid-block cleanly
        if rem in ("</think>", "</thought>", "<channel|>"):
            return "", ""
        return "", rem


def separate_reasoning_text(raw_content: str, existing_reasoning: str = "") -> tuple[str, str]:
    """Run stateful parser over a complete stored text to split reasoning vs final content."""
    parser = ReasoningStreamParser()
    r1, c1 = parser.feed(raw_content or "", existing_reasoning or "")
    r2, c2 = parser.flush()
    reasoning = (r1 + r2).strip()
    content = (c1 + c2).strip()
    return reasoning, content


def strip_stray_reasoning_markers(text: str) -> str:
    """Remove unmatched boundary reasoning markers without modifying code blocks."""
    if not text:
        return ""
    parts = re.split(r"(```.*?```)", text, flags=re.DOTALL)
    for i in range(0, len(parts), 2):
        parts[i] = _ORPHAN_MARKER_RE.sub("", parts[i])
    return "".join(parts).strip()
