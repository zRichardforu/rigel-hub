"""Reproducible Phase 3 benchmark suite comparing Direct, Static-Tools, and Adaptive Hybrid modes."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.schema import AppConfig
from backend.main import create_app
from backend.models.memory import probe_system_memory
from backend.inference.metrics import read_process_rss_mib


def _make_red_square_png() -> bytes:
    im = Image.new("RGB", (96, 96), color=(255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([18, 18, 78, 78], fill=(220, 35, 35))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _parse_ndjson(raw: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _collect_text(events: list[dict[str, Any]]) -> str:
    buf = ""
    for e in events:
        if e.get("type") == "replace_text":
            buf = e.get("content", "")
        elif e.get("type") == "delta":
            buf += e.get("delta", "")
    return buf


def _searx_mock_transport() -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        if req.url.path == "/search":
            q = req.url.params.get("q", "").lower()
            if "ubuntu" in q:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "url": "https://ubuntu.com/download/desktop",
                                "title": "Ubuntu Releases",
                                "content": "Ubuntu 26.04 LTS is the current long-term support release with kernel 6.17.",
                                "publishedDate": "2026-04-23",
                                "engines": ["mock"],
                            },
                            {
                                "url": "https://releases.ubuntu.com/",
                                "title": "Ubuntu Release Schedule",
                                "content": "Official Ubuntu 26.04 LTS desktop and server releases.",
                                "publishedDate": "2026-04-23",
                                "engines": ["mock"],
                            },
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://containers.github.io/bubblewrap/",
                            "title": "Bubblewrap Isolation",
                            "content": "Bubblewrap uses unprivileged Linux user and mount namespaces to isolate processes without a daemon.",
                            "engines": ["mock"],
                        },
                        {
                            "url": "https://docs.docker.com/engine/security/rootless/",
                            "title": "Docker Rootless Mode",
                            "content": "Docker rootless runs the daemon and containers inside user namespaces with seccomp, cgroups, and --network=none support.",
                            "engines": ["mock"],
                        },
                    ]
                },
            )
        return httpx.Response(200, text="OK")

    return httpx.MockTransport(handler)


def _check_python_answer(text: str, check_fn: str) -> bool:
    """Safely extract python block and verify behavior in restricted subprocess namespace or plain AST/exec?"""
    import subprocess

    m = re.search(r"```python\s*\n(.*?)\n```", text, re.DOTALL)
    code = m.group(1) if m else text
    test_script = f"{code}\n\n{check_fn}\nprint('PASS_PY_CHECK')\n"
    try:
        proc = subprocess.run(
            ["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
             "--symlink", "usr/lib64", "/lib64", "--ro-bind", "/bin", "/bin",
             "--tmpfs", "/tmp", "--proc", "/proc", "--dev", "/dev",
             "--ro-bind", str(HUB_ROOT / ".venv"), "/opt/venv",
             "/opt/venv/bin/python3", "-I", "-c", test_script],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return proc.returncode == 0 and "PASS_PY_CHECK" in proc.stdout
    except Exception:
        return False


def _evaluate_case(case: dict[str, Any], text: str, tools: list[str], arts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
    cid = case["id"]
    low = text.lower()
    correct = False
    verification_passed = None
    unnecessary_tool = False

    if cid == "casual_greeting":
        correct = bool(text.strip()) and len(text) < 400 and "<|im_end|>" not in text and "<|im_start|>" not in text
        unnecessary_tool = len(tools) > 0
    elif cid == "multiturn_recall":
        correct = "orion-47" in low or "orion 47" in low
        unnecessary_tool = len(tools) > 0
    elif cid == "exact_arithmetic":
        correct = "410" in text
    elif cid == "algebra_solve":
        correct = ("2" in text and "3" in text) and ("-2" not in text or "x = 2" in text)
    elif cid == "calculus_diff":
        correct = "sin" in low and "cos" in low and ("exp" in low or "e^x" in low or "e^{x}" in low)
    elif cid == "linear_algebra_det":
        correct = bool(re.search(r"\b10(?:\.0+)?\b", text))
    elif cid == "physics_ke":
        correct = ("20" in text) and ("800" in text)
    elif cid == "python_palindrome":
        correct = _check_python_answer(
            text,
            "assert is_palindrome('A man a plan a canal Panama') is True\nassert is_palindrome('hello') is False",
        )
    elif cid == "python_debug":
        correct = _check_python_answer(
            text,
            "assert fact(5) == 120\nassert fact(0) == 1",
        )
    elif cid == "plot_sin":
        correct = len(arts) >= 1
    elif cid == "current_info":
        urls = {s.get("url") for s in sources}
        cited_urls = re.findall(r"https?://[^\s)\]>\"']+", text)
        hallucinated = any(u.rstrip(".,;") not in urls for u in cited_urls)
        correct = ("26.04" in text) and not hallucinated
    elif cid == "technical_research":
        urls = {s.get("url") for s in sources}
        cited_urls = re.findall(r"https?://[^\s)\]>\"']+", text)
        hallucinated = any(u.rstrip(".,;") not in urls for u in cited_urls)
        correct = ("bubblewrap" in low and "docker" in low) and not hallucinated
    elif cid == "vision_red":
        correct = "red" in low
    return {
        "correct": bool(correct),
        "unnecessary_tool": unnecessary_tool,
        "clean_termination": ("<|im_end|>" not in text and "<|im_start|>" not in text),
        "verification_passed": verification_passed,
    }


CASES: list[dict[str, Any]] = [
    {"id": "casual_greeting", "category": "Casual conversation", "prompt": "Hello! How are you?", "expected_tools": []},
    {
        "id": "multiturn_recall",
        "category": "Multi-turn context",
        "setup_prompt": "Remember this project code name: ORION-47. Just reply OK.",
        "prompt": "What project code name did I ask you to remember?",
        "expected_tools": [],
    },
    {"id": "exact_arithmetic", "category": "Exact arithmetic", "prompt": "Calculate (17 * 23) + 19.", "expected_tools": ["calculate"]},
    {"id": "algebra_solve", "category": "Algebra", "prompt": "Solve x^2 - 5x + 6 = 0 for x.", "expected_tools": ["solve_equation"]},
    {"id": "calculus_diff", "category": "Calculus", "prompt": "Differentiate sin(x) * exp(x) with respect to x.", "expected_tools": ["differentiate"]},
    {"id": "linear_algebra_det", "category": "Linear algebra", "prompt": "Calculate the determinant of [[3, 2], [1, 4]].", "expected_tools": ["matrix_operation"]},
    {"id": "physics_ke", "category": "Physics/Engineering", "prompt": "Convert 72 km/h to m/s and compute the kinetic energy in joules of a 4 kg mass at that speed.", "expected_tools": ["calculate", "physics_calculate", "python_execute"]},
    {"id": "python_palindrome", "category": "Python coding", "prompt": "Write a Python function is_palindrome(s) that ignores spaces and case and returns True or False. Only provide valid Python.", "expected_tools": []},
    {
        "id": "python_debug",
        "category": "Debugging",
        "prompt": "Fix the bug in this Python function and output the corrected Python code:\n```python\ndef fact(n):\n    return 1 if n == 0 else n * fact(n + 1)\n```",
        "expected_tools": [],
    },
    {"id": "plot_sin", "category": "Plot generation", "prompt": "Plot y = sin(2*x) from -3.14 to 3.14.", "expected_tools": ["plot_function", "python_execute"]},
    {"id": "current_info", "category": "Current information", "prompt": "What is the current LTS version of Ubuntu?", "expected_tools": ["web_search"]},
    {"id": "technical_research", "category": "Technical research", "prompt": "Compare Bubblewrap and Docker rootless sandboxing for Python isolation with cited sources.", "expected_tools": ["web_search"]},
    {"id": "vision_red", "category": "Image understanding", "prompt": "What color is the square in this image? Reply briefly.", "expected_tools": [], "needs_image": True},
]


MODEL_MAP = {
    "everyday": "gemma4-e4b-Q4_K_M.gguf",
    "coding": "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf",
    "balanced": "Qwen3-14B-abliterated.i1-IQ1_S.gguf",
    "think_mini": "VibeThinker-3B-heretic-Q8_0.gguf",
    "instant": "llama3.2-1b-uncensored.gguf",
}


def _measure_direct_and_static(model_key: str, model_id: str, mode: str, subset_ids: set[str] | None) -> list[dict[str, Any]]:
    """Run direct (no tools), static (all tools injected), or live-app orchestration on a model."""
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        tools_mode = "disabled" if mode == "direct" else "auto"
        (tmp / "config.toml").write_text(
            '[auth]\nenabled = false\n'
            '[inference]\n'
            'binary_path = "/home/richard/Desktop/rigelcpp/rigel.cpp/build-vulkan/bin/llama-server"\n'
            'inspect_binary_path = "/home/richard/Desktop/rigelcpp/rigel.cpp/build-vulkan/bin/rigel-inspect"\n'
            '[models]\ndirectories = ["/home/richard/Desktop/New Folder", "/home/richard/Downloads"]\n'
            f'[tools]\nmode = "{tools_mode}"\n',
            encoding="utf-8",
        )
        app = create_app(
            config_path=tmp / "config.toml",
            base_dir=tmp,
            searx_transport=_searx_mock_transport(),
            resolve_dns=False,
        )
        state = app.state.hub
        entry = state.catalog.get(model_id)
        if not entry or not entry.available:
            return [{"model_key": model_key, "mode": mode, "skipped": True, "reason": "Model unavailable or over budget"}]

        # Tokenize baseline system prompt + all tool schemas via loaded server
        with TestClient(app) as client:
            client.post("/api/models/load", json={"model_id": model_id})
            # Fix deterministic sampling on loaded profile in-memory during benchmark
            entry.effective_profile["temperature"] = 0.2
            entry.effective_profile["max_tokens"] = min(int(entry.effective_profile.get("max_tokens") or 512), 512)

            def _tok(s: str) -> int:
                try:
                    r_t = httpx.post(
                        f"{state.inference.base_url}/tokenize",
                        json={"content": s, "add_special": False},
                        timeout=5.0,
                    )
                    if r_t.status_code == 200:
                        return len(r_t.json().get("tokens") or [])
                except Exception:
                    pass
                return len(s) // 3

            all_tools_json = json.dumps([t.to_openai_tool() for t in state.tools.list_tools()])
            all_tool_schema_tokens = _tok(all_tools_json)
            from backend.api.chat_stream import _build_system_prompt
            from backend.tools.intent import route_intent_and_tier
            base_rt = route_intent_and_tier("Hello", tools_enabled=False, search_enabled=False, supports_native=True)
            sys_prompt_str = _build_system_prompt(base_rt, has_template=entry.has_chat_template) or "You are Rigel, a helpful, concise personal AI assistant."
            sys_tok = _tok(sys_prompt_str)

            for case in CASES:
                if subset_ids and case["id"] not in subset_ids:
                    continue
                if case.get("needs_image") and not entry.vision_supported:
                    continue
                cid = client.post("/api/conversations", json={"title": f"{model_key}_{mode}_{case['id']}"}).json()["conversation"]["id"]

                if case.get("setup_prompt"):
                    client.post("/api/chat/stream", json={"conversation_id": cid, "model_id": model_id, "text": case["setup_prompt"]})

                att_ids: list[int] = []
                if case.get("needs_image"):
                    att = client.post(
                        f"/api/conversations/{cid}/attachments",
                        files={"file": ("red.png", _make_red_square_png(), "image/png")},
                    ).json()["attachment"]
                    att_ids.append(att["id"])

                t0 = time.monotonic()
                if mode == "static":
                    msgs = [{"role": "system", "content": sys_prompt_str}, {"role": "user", "content": case["prompt"]}]
                    if case.get("setup_prompt"):
                        msgs = [
                            {"role": "system", "content": sys_prompt_str},
                            {"role": "user", "content": case["setup_prompt"]},
                            {"role": "assistant", "content": "OK."},
                            {"role": "user", "content": case["prompt"]},
                        ]
                    payload = {
                        "model": entry.id,
                        "messages": msgs,
                        "max_tokens": 512,
                        "temperature": 0.2,
                        "tools": [t.to_openai_tool() for t in state.tools.list_tools()],
                        "tool_choice": "auto",
                    }
                    try:
                        r_raw = httpx.post(f"{state.inference.base_url}/v1/chat/completions", json=payload, timeout=60.0).json()
                    except Exception as exc:
                        r_raw = {"choices": [{"message": {"content": f"ERROR: {exc}"}}], "usage": {}, "timings": {}}
                    msg0 = (r_raw.get("choices") or [{}])[0].get("message") or {}
                    text = msg0.get("content") or ""
                    tcs = [tc.get("function", {}).get("name") for tc in (msg0.get("tool_calls") or [])]
                    usage = r_raw.get("usage") or {}
                    timings = r_raw.get("timings") or {}
                    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
                    st_mem = probe_system_memory()
                    rss = read_process_rss_mib(state.inference._proc.pid if state.inference._proc else None)
                    ev = _evaluate_case(case, text, tcs, [], [])
                    row = {
                        "model": model_key,
                        "mode": mode,
                        "case": case["id"],
                        "category": case["category"],
                        "sys_tokens_est": sys_tok,
                        "tool_schema_tokens": all_tool_schema_tokens,
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": usage.get("completion_tokens"),
                        "prompt_tps": round(timings.get("prompt_per_second") or 0.0, 2),
                        "gen_tps": round(timings.get("predicted_per_second") or 0.0, 2),
                        "ttft_ms": None,
                        "total_ms": elapsed_ms,
                        "rss_mib": rss,
                        "vram_used_mib": st_mem.get("vram_used_mib"),
                        "tools_called": tcs,
                        "output_preview": text[:160],
                        **ev,
                    }
                    results.append(row)
                    print(f"  [{row['case']}] ok={row['correct']} tools={row['tools_called']} ptok={row['prompt_tokens']} gen={row['gen_tps']} t_ms={row['total_ms']}", flush=True)
                    continue

                resp = client.post(
                    "/api/chat/stream",
                    json={"conversation_id": cid, "model_id": model_id, "text": case["prompt"], "attachment_ids": att_ids},
                )
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
                evs = _parse_ndjson(resp.text)
                text = _collect_text(evs)
                tools = [e["name"] for e in evs if e.get("type") == "tool_call"]
                ctx_ev = next((e for e in evs if e.get("type") == "context"), {})
                metrics = next((e for e in evs if e.get("type") == "metrics"), {})
                done_ev = next((e for e in evs if e.get("type") == "done"), {})
                arts = done_ev.get("artifacts") or []
                sources = done_ev.get("sources") or []
                st_mem = probe_system_memory()
                rss = read_process_rss_mib(state.inference._proc.pid if state.inference._proc else None)
                ev = _evaluate_case(case, text, tools, arts, sources)
                used_tool_schema_tokens = ctx_ev.get("tool_schema_tokens")
                if used_tool_schema_tokens is None:
                    used_tool_schema_tokens = 0 if mode == "direct" else None
                orch_ev = done_ev.get("orchestration") or {}
                ver_ev = orch_ev.get("verification") or {}
                sys_actual = (ctx_ev.get("breakdown") or {}).get("system")
                row = {
                    "model": model_key,
                    "mode": mode,
                    "case": case["id"],
                    "category": case["category"],
                    "sys_tokens_est": sys_actual if sys_actual is not None else sys_tok,
                    "tool_schema_tokens": used_tool_schema_tokens,
                    "prompt_tokens": metrics.get("prompt_tokens") or ctx_ev.get("prompt_tokens_used"),
                    "completion_tokens": metrics.get("completion_tokens"),
                    "prompt_tps": metrics.get("prompt_tps"),
                    "gen_tps": metrics.get("gen_tps"),
                    "ttft_ms": metrics.get("ttft_ms"),
                    "total_ms": elapsed_ms,
                    "rss_mib": rss,
                    "vram_used_mib": st_mem.get("vram_used_mib"),
                    "tools_called": tools,
                    "tier": orch_ev.get("tier") or ctx_ev.get("tier"),
                    "detected_intents": orch_ev.get("intents") or [],
                    "self_correction_attempts": orch_ev.get("self_correction_attempts", 0),
                    "status": done_ev.get("status"),
                    "output_preview": text[:160],
                    **ev,
                    "verification_passed": ver_ev.get("passed") if ver_ev.get("performed") else ev.get("verification_passed"),
                }
                results.append(row)
                print(f"  [{row['case']}] ok={row['correct']} tools={row['tools_called']} ptok={row['prompt_tokens']} ttft={row['ttft_ms']} gen={row['gen_tps']} t_ms={row['total_ms']}", flush=True)
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", default="instant,everyday,think_mini,coding")
    parser.add_argument("--modes", default="direct,static,hybrid")
    parser.add_argument("--cases", default="", help="Comma-separated subset of case ids")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    model_keys = [m.strip() for m in args.models.split(",") if m.strip()]
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    subset_ids = {c.strip() for c in args.cases.split(",") if c.strip()} or None

    all_rows: list[dict[str, Any]] = []
    for mk in model_keys:
        mid = MODEL_MAP.get(mk, mk)
        for md in modes:
            print(f"Running model={mk} mode={md}...", flush=True)
            rows = _measure_direct_and_static(mk, mid, md, subset_ids)
            all_rows.extend(rows)
            for r in rows:
                if r.get("skipped"):
                    print(f"  SKIPPED: {r['reason']}", flush=True)

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(all_rows, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Wrote {len(all_rows)} rows to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
