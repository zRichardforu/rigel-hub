"""Host Chromium acceptance: actual Library API/storage, no fabricated screenshots."""
import os
from pathlib import Path
import threading
import time
import pytest
import uvicorn
from playwright.sync_api import sync_playwright,expect
from tests.test_phase10_workspaces import setup


@pytest.mark.skipif(os.environ.get('RIGEL_SKIP_BROWSER')=='1',reason='Browser explicitly disabled in restricted harness')
def test_phase11_browser_library_and_work_responsive(tmp_path):
    app,client,headers,project=setup(tmp_path)
    library=app.state.hub.library
    import io
    fixture=library.import_stream('rigel','lecture.py',io.BytesIO(b'print(42)\n'))
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning'))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    deadline=time.monotonic()+10
    while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.05)
    assert server.started,'Host server could not start; no browser verification claimed'
    base='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1]);errors=[]
    shots=Path(__file__).resolve().parents[1]/'reports/ui/phase11';shots.mkdir(parents=True,exist_ok=True)
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True);page=browser.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(base,wait_until='networkidle');page.fill('#auth-pass','rigeltestpass123');page.click('#auth-submit');page.locator('.empty-hero').wait_for(state='visible')
            for width,height in [(360,780),(390,844),(412,915),(768,1024),(1280,820),(1920,1080)]:
                page.set_viewport_size({'width':width,'height':height});page.click('#mode-work-btn');expect(page.locator('#work-profile option')).to_have_count(7);expect(page.locator('#work-prompt-input')).to_be_visible()
                page.screenshot(path=str(shots/f'work-launcher-{width}x{height}.png'))
                page.click('#mode-library-btn');expect(page.locator('#library-view')).to_be_visible();page.fill('#library-search','lecture');expect(page.locator('.library-file-name')).to_contain_text('lecture.py')
                page.locator('.library-file-name').click();expect(page.locator('#library-preview pre').first).to_contain_text('print(42)')
                assert page.evaluate('document.documentElement.scrollWidth-document.documentElement.clientWidth')<=1
                page.screenshot(path=str(shots/f'library-preview-{width}x{height}.png'))
                page.locator('#library-preview button',has_text='Close preview').click();page.click('#library-close')
            page.click('#mode-chat-btn');page.locator('.composer-main button',has_text='Library').click();page.fill('#library-search','lecture');page.locator('.library-file input[type=checkbox]').check();page.locator('#library-selection button',has_text='Use selected files').click();expect(page.locator('#att-strip')).to_contain_text('lecture.py')
            browser.close()
        assert errors==[]
    finally:server.should_exit=True;thread.join(timeout=10);client.close()
