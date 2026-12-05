"""Async HTTP client for Rigel.cpp / llama-server endpoints."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx


@dataclass
class StreamChunk:
    """Normalized SSE delta chunk from llama-server."""

    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    timings: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None


class InferenceClient:
    """Async HTTP client wrapping llama-server OpenAI & native endpoints."""

    def __init__(self, base_url: str, timeout_s: float = 600.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._health_timeout = httpx.Timeout(connect=1.0, read=2.5, write=2.0, pool=1.0)
        self._meta_timeout = httpx.Timeout(connect=1.5, read=4.0, write=3.0, pool=1.5)

    async def health(self) -> bool:
        async with httpx.AsyncClient(timeout=self._health_timeout, trust_env=False) as client:
            try:
                r = await client.get(f"{self.base_url}/health")
                return r.status_code == 200
            except httpx.HTTPError:
                return False

    async def props(self) -> dict[str, Any] | None:
        async with httpx.AsyncClient(timeout=self._meta_timeout, trust_env=False) as client:
            try:
                r = await client.get(f"{self.base_url}/props")
                if r.status_code == 200:
                    return r.json()
            except Exception:
                pass
            return None

    async def slots(self) -> list[dict[str, Any]] | None:
        async with httpx.AsyncClient(timeout=self._meta_timeout, trust_env=False) as client:
            try:
                r = await client.get(f"{self.base_url}/slots")
                if r.status_code == 200:
                    data = r.json()
                    return data if isinstance(data, list) else None
            except Exception:
                pass
            return None

    async def metrics_text(self) -> str | None:
        async with httpx.AsyncClient(timeout=self._meta_timeout, trust_env=False) as client:
            try:
                r = await client.get(f"{self.base_url}/metrics")
                if r.status_code == 200:
                    return r.text
            except Exception:
                pass
            return None

    async def tokenize_count(self, text: str) -> int | None:
        async with httpx.AsyncClient(timeout=self._meta_timeout, trust_env=False) as client:
            try:
                r = await client.post(
                    f"{self.base_url}/tokenize",
                    json={"content": text, "add_special": False},
                )
                if r.status_code == 200:
                    tokens = r.json().get("tokens")
                    if isinstance(tokens, list):
                        return len(tokens)
            except Exception:
                pass
            return None

    async def count_chat_tokens(self, messages: list[dict[str, Any]]) -> int | None:
        async with httpx.AsyncClient(timeout=self._meta_timeout, trust_env=False) as client:
            try:
                r = await client.post(
                    f"{self.base_url}/v1/chat/completions/input_tokens",
                    json={"messages": messages},
                )
                if r.status_code == 200:
                    data = r.json()
                    for key in ("input_tokens", "count", "n_tokens"):
                        if isinstance(data.get(key), int):
                            return int(data[key])
            except Exception:
                pass
            return None

    async def stream_chat(
        self,
        payload: dict[str, Any],
        *,
        cancel_event: Any = None,
    ) -> AsyncIterator[StreamChunk]:
        body = dict(payload)
        body["stream"] = True
        body.setdefault("stream_options", {"include_usage": True})
        start_t = time.monotonic()
        first_token_seen = False

        async with httpx.AsyncClient(timeout=self.timeout_s, trust_env=False) as client:
            async with client.stream(
                "POST",
                f"{self.base_url}/v1/chat/completions",
                json=body,
            ) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise RuntimeError(f"Inference HTTP {resp.status_code}: {err_body}")

                async for line in _cancellable_lines(resp, cancel_event):
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    data = json.loads(raw)
                    choices = data.get("choices") or []
                    delta = choices[0].get("delta", {}) if choices else {}
                    finish_reason = choices[0].get("finish_reason") if choices else None
                    timings = data.get("timings")
                    usage = data.get("usage")
                    content = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    tool_calls = delta.get("tool_calls") or []

                    if (content or reasoning or tool_calls) and not first_token_seen:
                        first_token_seen = True
                        if timings is None:
                            timings = {}
                        timings.setdefault("_ttft_ms", round((time.monotonic() - start_t) * 1000.0, 2))

                    yield StreamChunk(
                        content=content,
                        reasoning=reasoning,
                        tool_calls=tool_calls,
                        finish_reason=finish_reason,
                        timings=timings,
                        usage=usage,
                    )


async def _cancellable_lines(response: httpx.Response, cancel_event: Any) -> AsyncIterator[str]:
    """Close a stalled HTTP stream on cancellation even before its next token arrives."""
    if cancel_event is None:
        async for line in response.aiter_lines():
            yield line
        return
    lines = response.aiter_lines().__aiter__()
    cancelled = asyncio.create_task(cancel_event.wait())
    pending = None
    try:
        while not cancel_event.is_set():
            pending = asyncio.create_task(anext(lines))
            done, _ = await asyncio.wait({pending, cancelled}, return_when=asyncio.FIRST_COMPLETED)
            if cancelled in done:
                break
            try:
                yield pending.result()
            except StopAsyncIteration:
                break
    finally:
        for task in (pending, cancelled):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in (pending, cancelled) if t is not None), return_exceptions=True)
        await lines.aclose()
