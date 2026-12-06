"""Render persisted real-model study outputs in actual authenticated Chromium."""
import json,os,sys,threading,time
from pathlib import Path
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright,expect
from backend.main import create_app
root=Path('/tmp/rigel-phase12-live');report=json.loads(Path('reports/phase12_live.json').read_text());app=create_app(base_dir=root,config_path=root/'config.toml')
with TestClient(app) as client:
    setup=client.post('/api/auth/setup',json={'username':'rigel','password':'rigeltestpass123'})
    if setup.status_code not in (200,409,403):raise RuntimeError('Isolated auth setup failed')
app=create_app(base_dir=root,config_path=root/'config.toml')
server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='error'));thread=threading.Thread(target=server.run,daemon=True);thread.start();deadline=time.monotonic()+15
while not server.started and time.monotonic()<deadline:time.sleep(.05)
assert server.started
shots=Path('reports/ui/phase12');shots.mkdir(exist_ok=True,parents=True)
try:
 with sync_playwright() as pw:
    browser=pw.chromium.launch(headless=True);page=browser.new_page(viewport={'width':1280,'height':820});page.goto('http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1]),wait_until='networkidle');page.fill('#auth-pass','rigeltestpass123');page.click('#auth-submit');page.locator('.empty-hero').wait_for(state='visible');page.get_by_role('button',name='Notebook',exact=True).click()
    page.locator('.notebook-study summary').filter(has_text='flashcards').first.click();page.get_by_role('button',name='Flip',exact=True).click();page.screenshot(path=str(shots/'real-gemma-flashcards.png'),full_page=True)
    page.locator('.notebook-study summary').filter(has_text='quiz').first.click();page.locator('input[name=q0]').first.check();page.get_by_role('button',name='Submit answers',exact=True).click();expect(page.locator('.notebook-study')).to_contain_text('Score');page.screenshot(path=str(shots/'real-gemma-quiz.png'),full_page=True)
    browser.close()
finally:server.should_exit=True;thread.join(15)
print('Rendered actual persisted Gemma flashcards and quiz; answer correctness remains separate from UI scoring.')
