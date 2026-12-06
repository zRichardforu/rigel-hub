"""Actual Chromium UI checks; deterministic study fixtures are not model acceptance."""
import io,json,os,threading,time
from pathlib import Path
import pytest,uvicorn
from playwright.sync_api import sync_playwright,expect
from tests.test_phase10_workspaces import setup
from backend.rag.service import uid,dumps

@pytest.mark.skipif(os.environ.get('RIGEL_SKIP_BROWSER')=='1',reason='Browser explicitly disabled')
def test_notebook_responsive_study_and_memory(tmp_path):
    app,c,h,p=setup(tmp_path);s=app.state.hub;n=s.notebook_service.create('rigel','Physics','Bilingual sources')
    item=s.library.import_stream('rigel','lecture.md',io.BytesIO('# Alpha\n\nThreshold is 42. Порог равен 42.'.encode()))
    source=s.retrieval.register('rigel',item['id'],notebook=n['id'])
    evidence={'hits':[]}
    with s.db.connect(write=True) as db:
        db.execute('INSERT INTO notebook_outputs VALUES(?,?,?,?,?,?,?)',(uid(),n['id'],'flashcards','Alpha',dumps({'cards':[{'front':'Threshold?','back':'42','citations':[]}]}),dumps(evidence),time.time()))
        db.execute('INSERT INTO notebook_outputs VALUES(?,?,?,?,?,?,?)',(uid(),n['id'],'quiz','Alpha',dumps({'questions':[{'question':'Threshold?','options':['41','42'],'answer':1,'explanation':'The fixture says 42','citations':[]}]}),dumps(evidence),time.time()+1))
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning'));thread=threading.Thread(target=server.run,daemon=True);thread.start()
    deadline=time.monotonic()+15
    while not server.started and time.monotonic()<deadline:time.sleep(.05)
    assert server.started
    url='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1]);shots=Path('reports/ui/phase12');shots.mkdir(parents=True,exist_ok=True);errors=[]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True);page=browser.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(url,wait_until='networkidle');page.fill('#auth-pass','rigeltestpass123');page.click('#auth-submit');page.locator('.empty-hero').wait_for(state='visible')
            page.get_by_role('button',name='Notebook',exact=True).click();expect(page.locator('#notebook-view')).to_be_visible();expect(page.locator('.notebook-source strong')).to_have_text('lecture.md')
            for theme in ['light','dark','system']:
                page.evaluate('(theme)=>{document.documentElement.dataset.theme=theme;localStorage.setItem("rigel_theme",theme)}',theme)
                for width,height in [(360,780),(390,844),(412,915),(768,1024),(1280,820),(1920,1080)]:
                    page.set_viewport_size({'width':width,'height':height});page.screenshot(path=str(shots/f'notebook-{theme}-{width}x{height}.png'),full_page=True)
                    assert page.locator('#notebook-view').evaluate('(e)=>e.scrollWidth-e.clientWidth')<=1
            page.set_viewport_size({'width':1280,'height':820});page.locator('.notebook-study summary').filter(has_text='flashcards').click();page.get_by_role('button',name='Flip',exact=True).click();expect(page.locator('.notebook-card')).to_contain_text('42')
            page.locator('.notebook-study summary').filter(has_text='quiz').click();page.locator('input[name=q0][value="1"]').check();page.get_by_role('button',name='Submit answers').click();expect(page.locator('.notebook-study')).to_contain_text('Score 1 / 1')
            page.fill('#notebook-question','threshold');page.get_by_role('button',name='Search passages',exact=True).click();page.locator('.notebook-conversation button',has_text='lecture.md:').first.click();expect(page.get_by_role('dialog')).to_contain_text('Threshold is 42');page.get_by_role('dialog').get_by_role('button',name='Close',exact=True).click()
            page.get_by_role('button',name='Add from Library',exact=True).click();expect(page.locator('#library-view')).to_be_visible();page.click('#library-close')
            page.locator('#notebook-view').get_by_role('button',name='Memory',exact=True).click();expect(page.get_by_role('dialog')).to_contain_text('Explicit saved preferences');page.get_by_role('dialog').get_by_role('button',name='Close',exact=True).click()
            page.locator('#notebook-view').get_by_role('button',name='Close',exact=True).click();browser.close()
        assert errors==[]
    finally:server.should_exit=True;thread.join(15);c.close()
