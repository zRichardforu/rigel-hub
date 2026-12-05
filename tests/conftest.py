"""Shared pytest helpers for synthetic GGUFs, temporary hub dirs, and mocks."""

from __future__ import annotations

import os
import asyncio
import struct
import sys
from pathlib import Path
from typing import Any

import pytest
import httpx

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

os.environ.setdefault("RIGEL_HUB_SKIP_DEFAULT_APP", "1")


@pytest.fixture(scope="session")
def event_loop_policy():
    class TestPolicy(asyncio.DefaultEventLoopPolicy):
        def new_event_loop(self):
            loop = super().new_event_loop()
            if os.environ.get("RIGEL_TEST_INPROCESS_INFERENCE") == "1":
                # Restricted runners can block the self-pipe used for thread wakeups.
                # A bounded polling tick keeps test portal/executor shutdown responsive.
                def pulse():
                    if not loop.is_closed():
                        loop.call_later(0.01, pulse)
                loop.call_soon(pulse)
            return loop
    return TestPolicy()


@pytest.fixture(autouse=True)
def inprocess_inference_transport(monkeypatch):
    """Opt-in socket-free execution of the existing mock server, with identical SSE bytes."""
    if os.environ.get("RIGEL_TEST_INPROCESS_INFERENCE") != "1":
        return
    from tests.mock_inference import inprocess_mock_response
    original = httpx.AsyncClient.__init__

    def init(client, *args, **kwargs):
        if "transport" not in kwargs:
            async def respond(request):
                response = inprocess_mock_response(request)
                if response is None:
                    raise httpx.ConnectError("No in-process test endpoint", request=request)
                return response
            kwargs["transport"] = httpx.MockTransport(respond)
        original(client, *args, **kwargs)
    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)


def write_synthetic_gguf(path: Path, kv: dict[str, Any], *, tensor_count: int = 1) -> Path:
    """Create a minimal valid GGUF v3 binary file for deterministic metadata tests."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray()
    buf.extend(b"GGUF")
    buf.extend(struct.pack("<IQQ", 3, tensor_count, len(kv)))

    def pack_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    for k, v in kv.items():
        buf.extend(pack_str(k))
        if isinstance(v, str):
            buf.extend(struct.pack("<I", 8))
            buf.extend(pack_str(v))
        elif isinstance(v, bool):
            buf.extend(struct.pack("<I?", 7, v))
        elif isinstance(v, int):
            buf.extend(struct.pack("<II", 4, v))
        elif isinstance(v, list):
            buf.extend(struct.pack("<IIQ", 9, 4, len(v)))
            for item in v:
                buf.extend(struct.pack("<I", int(item)))
        else:
            raise TypeError(f"Unsupported synthetic KV type: {type(v)}")

    # Pad to make file non-empty
    buf.extend(b"\x00" * 1024)
    path.write_bytes(bytes(buf))
    return path


@pytest.fixture
def tmp_hub_dir(tmp_path: Path) -> Path:
    """Provide an isolated temporary hub workspace directory."""
    (tmp_path / "models").mkdir(parents=True, exist_ok=True)
    return tmp_path
