"""Phase 6 Playwright UI tests: responsive mobile viewports (360/390/412/768), smart scroll, inspector drawer, load cancel."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from backend.main import create_app
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


@pytest.mark.skipif(
    os.environ.get("RIGEL_SKIP_BROWSER") == "1", reason="Browser tests explicitly skipped"
)
def test_phase6_responsive_scroll_and_artifact_inspector(tmp_path: Path):
    from playwright.sync_api import sync_playwright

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
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv_inf, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    uv_srv = uvicorn.Server(uv_cfg)
    t = threading.Thread(target=uv_srv.run, daemon=True)
    t.start()
    while not uv_srv.started:
        time.sleep(0.05)
    port = uv_srv.servers[0].sockets[0].getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    js_errors: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 820})
            page.on("pageerror", lambda err: js_errors.append(str(err)))

            page.goto(base_url, wait_until="networkidle")
            page.fill("#auth-pass", "rigeltestpass123")
            page.click("#auth-submit")
            page.locator(".empty-hero").wait_for(state="visible")

            # Generate CSV + Plot in one Python turn & test Right Inspector Drawer
            mstate.next_chunks = [
                [
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_csv_plot",
                                "type": "function",
                                "function": {
                                    "name": "python_execute",
                                    "arguments": (
                                        '{"code":"import pandas as pd, matplotlib.pyplot as plt\\n'
                                        'pd.DataFrame({\'x\':[1,2,3],\'y\':[1,4,9]}).to_csv(\'squares.csv\', index=False)\\n'
                                        'plt.plot([1,2,3],[1,4,9]); plt.title(\'Squares\'); plt.show()"}'
                                    ),
                                },
                            }
                        ]
                    }
                ],
                [{"content": "Generated `squares.csv` and the plot."}],
            ]
            page.fill("#prompt-input", "Plot x^2 and save squares.csv")
            page.click("#send-btn")
            page.locator(".file-artifact-card").first.wait_for(state="visible", timeout=20000)
            page.locator(".plot-card img").first.wait_for(state="visible", timeout=20000)
            page.locator("#drawer-toggle-btn").wait_for(state="visible")

            # Open CSV preview in right Artifact Inspector Drawer
            page.locator(".file-artifact-card button", has_text="Preview").click()
            page.locator("#inspector-drawer").wait_for(state="visible")
            page.locator("#inspector-body table").wait_for(state="visible", timeout=8000)
            assert "squares.csv" in page.locator("#inspector-title").inner_text()
            page.click("#drawer-close-btn")
            page.locator("#inspector-drawer").wait_for(state="hidden")

            # Test smart user-controlled scroll during & after streaming
            long_md = "\n\n".join(f"Paragraph {i}: detail item {i}." for i in range(1, 35))
            chunks = [{"content": long_md[i : i + 180]} for i in range(0, len(long_md), 180)]
            mstate.delay_per_chunk_s = 0.06
            mstate.next_chunks = [chunks]
            page.fill("#prompt-input", "Write a long structured list")
            page.click("#send-btn")
            page.wait_for_timeout(150)
            # Scroll near top manually during streaming; assert scroll stays near top both mid-stream & after done
            page.evaluate("document.getElementById('chat-scroll').scrollTop = 0; document.getElementById('chat-scroll').dispatchEvent(new Event('scroll'));")
            page.locator("#scroll-bottom-btn").wait_for(state="visible", timeout=5000)
            top_before = page.evaluate("document.getElementById('chat-scroll').scrollTop")
            page.locator("#send-btn").wait_for(state="visible", timeout=15000)
            top_after = page.evaluate("document.getElementById('chat-scroll').scrollTop")
            assert top_after <= top_before + 10
            mstate.delay_per_chunk_s = 0.0

            # Test mobile viewports (360px, 390px, 412px, 768px) for zero horizontal overflow
            for vw, vh in [(360, 780), (390, 844), (412, 915), (768, 1024)]:
                page.set_viewport_size({"width": vw, "height": vh})
                page.wait_for_timeout(120)
                overflow = page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                )
                assert overflow <= 1, f"Horizontal overflow {overflow}px at viewport {vw}x{vh}"
                box_prompt = page.locator("#prompt-input").bounding_box()
                assert box_prompt and box_prompt["width"] >= 200, f"Composer input too narrow at {vw}px: {box_prompt}"

            browser.close()
    finally:
        uv_srv.should_exit = True
        srv_inf.shutdown()

    assert js_errors == [], f"JS errors: {js_errors}"
