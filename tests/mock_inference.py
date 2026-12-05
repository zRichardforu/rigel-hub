"""Realistic mock llama-server for automated tests without requiring model weights."""

from __future__ import annotations

import json
import io
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
import httpx


class MockInferenceState:
    def __init__(self) -> None:
        self.healthy = True
        self.supports_tools = True
        self.vision = True
        self.audio = True
        self.n_ctx = 4096
        self.next_chunks: list[dict[str, Any]] = []
        self.delay_per_chunk_s: float = 0.0
        self.requests_seen: list[dict[str, Any]] = []
        self.next_timings: list[dict[str, Any]] = []


def _make_handler(state: MockInferenceState | None = None):
    st = state or MockInferenceState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, code: int, obj: Any) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/health":
                if st.healthy:
                    self._send_json(200, {"status": "ok"})
                else:
                    self._send_json(503, {"status": "loading"})
            elif self.path == "/props":
                self._send_json(
                    200,
                    {
                        "default_generation_settings": {"n_ctx": st.n_ctx},
                        "modalities": {"vision": st.vision, "audio": st.audio, "video": False},
                        "chat_template_caps": {"supports_tools": st.supports_tools},
                    },
                )
            elif self.path == "/slots":
                self._send_json(200, [{"id": 0, "is_processing": False}])
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")
            if self.path == "/tokenize":
                text = body.get("content") or ""
                tokens = list(range(max(1, len(text.split()))))
                self._send_json(200, {"tokens": tokens})
                return
            if self.path == "/v1/chat/completions/input_tokens":
                msgs = body.get("messages") or []
                total = sum(max(2, len(str(m.get("content", ""))) // 3) for m in msgs)
                self._send_json(200, {"input_tokens": total})
                return
            if self.path == "/v1/chat/completions":
                st.requests_seen.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                chunks = st.next_chunks.pop(0) if st.next_chunks else [
                    {"reasoning": "Checking request."},
                    {"content": "Hello from mock Rigel inference!"},
                ]
                if isinstance(chunks, dict):
                    chunks = [chunks]
                try:
                    for ch in chunks:
                        if st.delay_per_chunk_s > 0:
                            time.sleep(st.delay_per_chunk_s)
                        delta: dict[str, Any] = {}
                        if "content" in ch:
                            delta["content"] = ch["content"]
                        if "reasoning" in ch:
                            delta["reasoning_content"] = ch["reasoning"]
                        if "tool_calls" in ch:
                            delta["tool_calls"] = ch["tool_calls"]
                        ev = {
                            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                        }
                        if "timings" in ch:
                            ev["timings"] = ch["timings"]
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
                        self.wfile.flush()

                    fin = {
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "timings": st.next_timings.pop(0) if st.next_timings else {
                            "prompt_n": 24,
                            "predicted_n": 12,
                            "prompt_per_second": 180.0,
                            "predicted_per_second": 42.5,
                        },
                    }
                    self.wfile.write(f"data: {json.dumps(fin)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except BrokenPipeError:
                    return
                return
            self._send_json(404, {"error": "not found"})

    return Handler


_INPROCESS_HANDLERS = {}


def inprocess_mock_response(request: httpx.Request) -> httpx.Response | None:
    """Use exactly the socket server's handler for restricted CI environments."""
    cls = _INPROCESS_HANDLERS.get(request.url.host)
    if cls is None:
        return None
    handler = object.__new__(cls)
    handler.path = request.url.path
    handler.headers = {"Content-Length": str(len(request.content))}
    handler.rfile = io.BytesIO(request.content)
    handler.wfile = io.BytesIO()
    response_headers = {}
    status = [200]
    handler.send_response = lambda code: status.__setitem__(0, code)
    handler.send_header = lambda key, value: response_headers.__setitem__(key, value)
    handler.end_headers = lambda: None
    getattr(handler, "do_" + request.method)()
    return httpx.Response(status[0], headers=response_headers, content=handler.wfile.getvalue())


def start_mock_inference(state: MockInferenceState | None = None):
    st = state or MockInferenceState()
    handler = _make_handler(st)
    if os.environ.get("RIGEL_TEST_INPROCESS_INFERENCE") == "1":
        host = "rigel-mock-" + uuid.uuid4().hex
        _INPROCESS_HANDLERS[host] = handler
        class InProcessServer:
            def shutdown(self):
                _INPROCESS_HANDLERS.pop(host, None)
        return InProcessServer(), st, f"http://{host}"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    host, port = srv.server_address
    return srv, st, f"http://{host}:{port}"
