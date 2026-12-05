"""Real Playwright Chromium E2E tests and visual screenshot capture for Rigel AI Hub."""

from __future__ import annotations

import io
import math
import os
import struct
import threading
import time
import wave
from pathlib import Path

import httpx
import pytest
import uvicorn
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from backend.main import create_app
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


SCREENSHOT_DIR = Path(
    os.environ.get(
        "RIGEL_SCREENSHOT_DIR",
        "/home/richard/.gemini/antigravity/brain/a60f0c03-478a-499a-ab6e-96bcac699195/scratch/screenshots",
    )
)


def _make_png_bytes() -> bytes:
    im = Image.new("RGB", (64, 64), color=(240, 240, 240))
    d = ImageDraw.Draw(im)
    d.rectangle([12, 12, 52, 52], fill=(45, 110, 230))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_wav_bytes(duration_s: float = 0.35, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    nframes = int(duration_s * sample_rate)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        frames = bytearray()
        for i in range(nframes):
            frames.extend(struct.pack("<h", int(10000 * math.sin(2 * math.pi * 440.0 * i / sample_rate))))
        w.writeframes(bytes(frames))
    return buf.getvalue()


def _find_free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(
    os.environ.get("RIGEL_SKIP_BROWSER") == "1", reason="Browser tests explicitly skipped"
)
def test_real_browser_e2e_and_screenshots(tmp_path: Path):
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    mdir = tmp_path / "models"
    write_synthetic_gguf(
        mdir / "gemma4-e4b-Q4_K_M.gguf",
        {
            "general.architecture": "gemma4",
            "general.name": "Gemma E4B",
            "general.file_type": 15,
            "tokenizer.chat_template": "{% if enable_thinking %}<|channel>thought\n<channel|>{% endif %}",
        },
    )
    write_synthetic_gguf(
        mdir / "gemma4-e4b-mmproj-f16.gguf",
        {
            "general.architecture": "clip",
            "general.type": "mmproj",
            "general.name": "Gemma E4B",
            "general.file_type": 1,
            "clip.has_vision_encoder": True,
            "clip.has_audio_encoder": True,
            "clip.audio.projector_type": "gemma4a",
        },
    )
    write_synthetic_gguf(
        mdir / "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
        {"general.architecture": "qwen2", "general.name": "Qwen2.5 Coder 7B", "general.size_label": "7B", "general.file_type": 15, "tokenizer.chat_template": "{{ messages }}"},
    )
    write_synthetic_gguf(
        mdir / "llama3.2-1b-uncensored.gguf",
        {"general.architecture": "llama", "general.name": "Llama 3.2 1B", "general.size_label": "1B", "general.file_type": 7},
    )

    (tmp_path / "config.toml").write_text(
        f'[models]\ndirectories = ["{mdir}"]\n',
        encoding="utf-8",
    )

    mstate = MockInferenceState()
    srv_inf, _, inf_url = start_mock_inference(mstate)

    def searx_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://ubuntu.com/download/desktop",
                            "title": "Ubuntu Releases",
                            "content": "Ubuntu 26.04 LTS is the latest long-term support release.",
                        },
                        {
                            "url": "https://releases.ubuntu.com/",
                            "title": "Ubuntu Release Index",
                            "content": "Official Ubuntu release schedule and images.",
                        },
                    ]
                },
            )
        return httpx.Response(200, text="OK")

    app = create_app(
        config_path=tmp_path / "config.toml",
        base_dir=tmp_path,
        external_inference_url=inf_url,
        searx_transport=httpx.MockTransport(searx_handler),
        resolve_dns=False,
    )
    port = _find_free_port()
    uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    uv_srv = uvicorn.Server(uv_cfg)
    th = threading.Thread(target=uv_srv.run, daemon=True)
    th.start()
    for _ in range(50):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", trust_env=False, timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    base_url = f"http://127.0.0.1:{port}"
    js_errors: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 840})
            page = context.new_page()
            page.on("pageerror", lambda err: js_errors.append(str(err)))

            # 1. Initial load & localhost setup/login
            page.goto(base_url, wait_until="networkidle")
            page.locator("#auth-modal").wait_for(state="visible")
            page.fill("#auth-pass", "rigeltestpass123")
            page.click("#auth-submit")
            page.locator("#auth-modal").wait_for(state="hidden")

            # Empty conversation screenshot
            page.locator(".empty-hero").wait_for(state="visible")
            assert page.locator("#model-trigger-label").inner_text().strip() == "Everyday"
            page.screenshot(path=str(SCREENSHOT_DIR / "01_empty_conversation.png"))

            # 2. Model selection menu screenshot (verify curated profiles & no technical clutter)
            page.click("#model-trigger")
            page.locator("#model-menu").wait_for(state="visible")
            menu_text = page.locator("#model-menu").inner_text()
            assert "Everyday" in menu_text and "Coding" in menu_text and "Instant" in menu_text
            assert "Q4_K_M" not in menu_text and "GB" not in menu_text
            page.screenshot(path=str(SCREENSHOT_DIR / "02_model_menu.png"))
            page.click("#model-trigger")

            # 3. Normal multi-turn message + active conversation screenshot
            mstate.next_chunks = [[{"content": "Bubblewrap isolates tool execution using Linux namespaces with no network access and a read-only filesystem."}]]
            page.fill("#prompt-input", "What does bubblewrap do?")
            page.click("#send-btn")
            page.locator(".assistant-body").first.wait_for(state="visible", timeout=10000)
            page.locator("#send-btn").wait_for(state="visible", timeout=10000)
            page.screenshot(path=str(SCREENSHOT_DIR / "03_active_conversation.png"))

            # 4. Streaming Markdown + LaTeX mathematical response
            mstate.next_chunks = [
                [
                    {"reasoning": "Solving quadratic x^2 - 5x + 6 = 0 cleanly."},
                    {
                        "content": (
                            "To solve $x^2 - 5x + 6 = 0$, factor the quadratic:\n\n"
                            "$$(x - 2)(x - 3) = 0$$\n\n"
                            "The roots are $x = 2$ and $x = 3$.\n\n"
                            "```python\nprint([2, 3])\n```"
                        )
                    },
                ]
            ]
            page.fill("#prompt-input", "Solve x^2 - 5x + 6 = 0")
            page.click("#send-btn")
            page.locator(".assistant-body .katex").first.wait_for(state="visible", timeout=10000)
            page.locator("#send-btn").wait_for(state="visible", timeout=10000)
            page.screenshot(path=str(SCREENSHOT_DIR / "04_math_latex.png"))

            # 5. Automatic Python plot generation (native tool call -> sandbox bwrap -> inline PNG)
            mstate.next_chunks = [
                [
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_plot_1",
                                "function": {
                                    "name": "plot_function",
                                    "arguments": '{"expression": "cos(x)", "domain": [-6.28, 6.28], "title": "d/dx sin(x) = cos(x)"}',
                                },
                            }
                        ]
                    }
                ],
                [{"content": "Here is the plot of $\\frac{d}{dx}\\sin(x) = \\cos(x)$."}],
            ]
            page.fill("#prompt-input", "Plot the derivative of sin(x)")
            page.click("#send-btn")
            page.locator(".plot-card img").first.wait_for(state="visible", timeout=20000)
            page.locator("#send-btn").wait_for(state="visible", timeout=10000)
            page.screenshot(path=str(SCREENSHOT_DIR / "05_generated_plot.png"))

            # 6. Autonomous Web Research with citations
            mstate.next_chunks = [
                [
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_web_1",
                                "function": {"name": "web_search", "arguments": '{"query": "current version of Ubuntu"}'},
                            }
                        ]
                    }
                ],
                [
                    {
                        "content": "According to [Ubuntu Releases](https://ubuntu.com/download/desktop), the current LTS release is Ubuntu 26.04 LTS."
                    }
                ],
            ]
            page.fill("#prompt-input", "What is the current version of Ubuntu?")
            page.click("#send-btn")
            page.locator(".sources-row .source-chip").first.wait_for(state="visible", timeout=10000)
            page.locator("#send-btn").wait_for(state="visible", timeout=10000)
            page.screenshot(path=str(SCREENSHOT_DIR / "06_web_research.png"))

            # 6. Image upload + persistence check across reload + regenerate + cancellation
            png_path = tmp_path / "sample.png"
            png_path.write_bytes(_make_png_bytes())
            page.set_input_files("#attach-input", str(png_path))
            page.locator(".att-pill img").wait_for(state="visible")
            mstate.next_chunks = [[{"content": "The uploaded image shows a blue square."}]]
            page.fill("#prompt-input", "Describe this uploaded image.")
            page.click("#send-btn")
            page.wait_for_timeout(800)

            # Cancel slow generation mid-stream
            mstate.delay_per_chunk_s = 0.4
            mstate.next_chunks = [
                [{"content": "Part one "}, {"content": "Part two "}, {"content": "Part three"}]
            ]
            page.fill("#prompt-input", "Write a slow story")
            page.click("#send-btn")
            page.locator("#stop-btn").wait_for(state="visible")
            page.wait_for_timeout(300)
            page.click("#stop-btn")
            page.locator("#send-btn").wait_for(state="visible", timeout=5000)
            mstate.delay_per_chunk_s = 0.0

            # Regenerate last response
            mstate.next_chunks = [[{"content": "Regenerated concise response."}]]
            page.locator("button[title='Regenerate']").last.click()
            page.wait_for_timeout(700)
            assert "Regenerated concise response." in page.locator("#messages-col").inner_text()

            # Conversation switching + persistence across page reload
            page.click("#new-chat-btn")
            page.locator(".empty-hero").wait_for(state="visible")
            page.reload(wait_until="networkidle")
            assert page.locator(".chat-item").count() >= 2
            page.locator(".chat-item").nth(1).click()
            page.locator(".plot-card img").first.wait_for(state="visible", timeout=10000)

            # Performance diagnostics modal (Phase 3 breakdown) & Memory/Orchestration settings tab
            page.click("#menu-dots-btn")
            page.click("#ctx-diag")
            page.locator("#diag-modal").wait_for(state="visible")
            diag_txt = page.locator("#diag-grid").inner_text()
            assert "Execution Tier" in diag_txt and "Detected Intents" in diag_txt
            page.click("#close-diag")
            page.locator("#diag-modal").wait_for(state="hidden")

            page.click("#settings-btn")
            page.locator("#settings-modal").wait_for(state="visible")
            page.click('.tab-btn[data-tab="memory"]')
            page.locator("#tab-memory").wait_for(state="visible")
            page.fill("#memory-input", "Use metric SI units")
            page.click("#memory-add-btn")
            page.locator("#memory-list").get_by_text("Use metric SI units").wait_for(state="visible")
            page.click("#close-settings")
            page.locator("#settings-modal").wait_for(state="hidden")

            # 7. Reasoning controls, expandable box persistence, duplicate lock & audio upload
            mstate.audio = True
            page.locator("#mic-btn").wait_for(state="visible")
            page.select_option("#reasoning-mode", "thinking")
            reqs_before = len(mstate.requests_seen)
            mstate.delay_per_chunk_s = 0.05
            mstate.next_chunks = [
                [
                    {"reasoning": "Step 1: Verify reasoning box UI.\nStep 2: Emit answer."},
                    {"content": "Expanded reasoning verified cleanly."},
                ]
            ]
            page.fill("#prompt-input", "Test expandable reasoning")
            page.click("#send-btn")
            page.evaluate("document.getElementById('send-btn').click()")  # Duplicate rapid submit must be ignored
            page.locator("#prompt-input").press("Enter")  # Enter mid-stream must also be ignored
            page.locator("#send-btn").wait_for(state="visible", timeout=10000)
            mstate.delay_per_chunk_s = 0.0
            assert len(mstate.requests_seen) == reqs_before + 1

            rbox = page.locator("details.reasoning-box").last
            rbox.wait_for(state="visible")
            assert not rbox.get_attribute("open")  # Collapsed by default
            rbox.locator("summary").click()
            assert rbox.get_attribute("open") is not None
            page.screenshot(path=str(SCREENSHOT_DIR / "08_reasoning_expanded.png"))

            # Switching to Coding hides mic & disables Thinking option; switching back restores both
            page.click("#model-trigger")
            page.locator(".model-option", has_text="Coding").click()
            page.locator("#mic-btn").wait_for(state="hidden")
            assert page.locator('#reasoning-mode option[value="thinking"]').is_disabled()
            page.click("#model-trigger")
            page.locator(".model-option", has_text="Everyday").click()
            page.locator("#mic-btn").wait_for(state="visible")

            # Global reasoning visibility toggle -> hidden hides box cleanly without erasing data
            page.click("#settings-btn")
            page.locator("#settings-modal").wait_for(state="visible")
            page.select_option("#set-reasoning-visibility", "hidden")
            page.click("#save-settings")
            page.locator("#settings-modal").wait_for(state="hidden")
            assert page.locator("details.reasoning-box").count() == 0

            page.click("#settings-btn")
            page.select_option("#set-reasoning-visibility", "collapsed")
            page.click("#save-settings")
            page.locator("details.reasoning-box").first.wait_for(state="visible")

            # Reload preserves reasoning separation cleanly
            page.reload(wait_until="networkidle")
            page.locator("details.reasoning-box").first.wait_for(state="visible")

            # Audio file upload + optional empty text submission + inline <audio controls>
            wav_path = tmp_path / "voice_note.wav"
            wav_path.write_bytes(_make_wav_bytes(0.4))
            page.set_input_files("#attach-input", str(wav_path))
            page.locator("#att-strip .audio-card audio").wait_for(state="visible")
            mstate.next_chunks = [[{"content": "Heard your uploaded WAV audio cleanly."}]]
            page.click("#send-btn")
            page.locator("#messages-col .audio-card audio").first.wait_for(state="visible", timeout=10000)
            page.locator("#send-btn").wait_for(state="visible", timeout=10000)

            # Mocked getUserMedia + MediaRecorder end-to-end mic recording bar flow
            wav_b64 = __import__("base64").b64encode(_make_wav_bytes(0.3)).decode("ascii")
            page.evaluate(
                """(b64) => {
                  const raw = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                  Object.defineProperty(navigator, 'mediaDevices', {
                    configurable: true,
                    value: {
                      getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] })
                    }
                  });
                  window.MediaRecorder = class {
                    constructor(stream) { this.state = 'inactive'; this.mimeType = 'audio/wav'; }
                    static isTypeSupported() { return true; }
                    start() {
                      this.state = 'recording';
                      setTimeout(() => {
                        this.ondataavailable?.({ data: new Blob([raw], { type: 'audio/wav' }) });
                      }, 30);
                    }
                    stop() {
                      if (this.state === 'inactive') return;
                      this.ondataavailable?.({ data: new Blob([raw], { type: 'audio/wav' }) });
                      this.state = 'inactive';
                      this.onstop?.();
                    }
                  };
                }""",
                wav_b64,
            )
            page.click("#mic-btn")
            page.locator("#rec-bar").wait_for(state="visible")
            page.wait_for_timeout(120)
            page.click("#rec-stop-btn")
            page.locator("#att-strip .audio-card audio").wait_for(state="visible", timeout=5000)
            page.screenshot(path=str(SCREENSHOT_DIR / "09_audio_composer.png"))

            # Seed legacy malformed ChatML turn in DB -> verify banner + Regenerate cleanup
            leg_conv = app.state.hub.db.create_conversation("Legacy Chat", "gemma4-e4b-Q4_K_M.gguf")
            app.state.hub.db.add_message(leg_conv["id"], "user", "Say hi", status="completed")
            app.state.hub.db.add_message(
                leg_conv["id"],
                "assistant",
                "hi<|im_end|>\n<|im_start|>system\nhi<|im_end|>\n<|im_start|>bot\nloop",
                status="completed",
            )
            page.reload(wait_until="networkidle")
            page.locator(".chat-item", has_text="Legacy Chat").click()
            page.locator(".legacy-banner").wait_for(state="visible")
            mstate.next_chunks = [[{"content": "Clean regenerated answer."}]]
            page.locator(".legacy-banner button", has_text="Regenerate").click()
            page.wait_for_timeout(600)
            assert page.locator(".legacy-banner").count() == 0
            assert "Clean regenerated answer." in page.locator("#messages-col").inner_text()

            # Theme toggle & mobile viewport screenshot
            page.click("#theme-btn")
            assert page.evaluate("document.documentElement.getAttribute('data-theme')") == "light"
            page.click("#theme-btn")
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            page.screenshot(path=str(SCREENSHOT_DIR / "07_mobile_layout.png"))

            browser.close()
    finally:
        uv_srv.should_exit = True
        srv_inf.shutdown()

    assert js_errors == [], f"Unexpected JS errors in browser: {js_errors}"
