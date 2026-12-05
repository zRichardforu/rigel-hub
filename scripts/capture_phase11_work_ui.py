"""Real browser/container fixture acceptance, explicitly not autonomous model evidence."""
import asyncio,io,json,os,sys,tempfile,threading,time
from pathlib import Path
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_phase10_workspaces import setup
from playwright.sync_api import sync_playwright,expect
import uvicorn

def main():
 with tempfile.TemporaryDirectory(prefix='rigel-work-ui-') as tmp:
  app,client,h,p=setup(Path(tmp));s=app.state.hub;ws=s.work_runtime.workspaces;shots=Path('reports/ui/phase11');shots.mkdir(parents=True,exist_ok=True)
  source=s.library.import_stream('rigel','lecture.txt',io.BytesIO(b'Acceptance source\n'))
  ref=s.library.reference('rigel',source['id'],source['current_version'],'work',p['id'])|{'filename':'lecture.txt'}
  job=s.work_store.create_job(project_id=p['id'],goal='Platform acceptance fixture: run Python and provide source',model_id='',thinking_effort='off',attachments=[ref])
  ws.write(p,'hello.py',b'print(42)\n');a=ws.snapshot(p,job_id=job['id'])
  async def execute():
   try:return await s.work_runtime.run_command(p,'python3 hello.py',job_id=job['id'])
   finally:await s.work_runtime.stop_all_containers()
  result=asyncio.run(execute());assert result['ok'] and result['stdout'].strip()=='42'
  artifact=ws.register(p,'hello.py',job_id=job['id']);ws.write(p,'hello.py',b'print(43)\n');ws.snapshot(p,job_id=job['id'])
  for kind,payload in [('tool_call',{'name':'run_tests','arguments':{'command':'python3 hello.py'}}),('tool_result',{'name':'run_tests','output':json.dumps(result),'exit_code':0,'duration_ms':result['duration_ms']}),('artifact',artifact),('done',{'summary':'Fixture command returned 42; immutable source artifact available.'})]:s.work_manager.publish_event(job['id'],kind,payload)
  s.work_store.update_job(job['id'],status='completed',result_summary='Fixture command returned 42.',state={'verified':True})
  actual_failure=json.loads(Path('reports/phase11_gui_live.json').read_text())
  original=actual_failure['job'];failed=s.work_store.create_job(project_id=p['id'],goal=original['goal'],model_id=original['model_id'],thinking_effort=original['thinking_effort'])
  s.work_store.update_job(failed['id'],status='failed',error_text=original['error_text'],state=original['state'])
  for event in actual_failure['events']:s.work_manager.publish_event(failed['id'],event['event_type'],event['payload'])
  server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='error'));thread=threading.Thread(target=server.run,daemon=True);thread.start()
  end=time.monotonic()+10
  while not server.started and time.monotonic()<end:time.sleep(.05)
  assert server.started;base='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1]);errors=[]
  try:
   with sync_playwright() as pw:
    browser=pw.chromium.launch(headless=True);page=browser.new_page(viewport={'width':1280,'height':820});page.on('pageerror',lambda e:errors.append(str(e)));page.goto(base);page.fill('#auth-pass','rigeltestpass123');page.click('#auth-submit');page.locator('.empty-hero').wait_for(state='visible');page.click('#mode-work-btn');expect(page.locator('#work-profile option')).to_have_count(7)
    page.locator('.work-recent-card',has_text='run Python').click();expect(page.locator('.work-user-message')).to_contain_text('Platform acceptance fixture')
    page.screenshot(path=str(shots/'work-completed-desktop.png'));page.locator('.work-action summary').click();assert 'log_id' not in page.locator('#work-events-list').inner_text();page.screenshot(path=str(shots/'work-expanded-activity.png'))
    for tab in ('results','sources','terminal','files','changes','diagnostics'):
     page.locator('.work-inspector-tabs [data-work-tab='+tab+']').click()
     if tab=='files':page.locator('.work-tree-file',has_text='hello.py').click();expect(page.locator('.cm-content')).to_be_visible()
     if tab=='diagnostics':assert 'format=ndjson' in page.locator('#work-full-activity').get_attribute('href')
     if tab=='changes':expect(page.locator('#work-panel-changes')).to_contain_text('hello.py')
     page.screenshot(path=str(shots/('work-panel-'+tab+'.png')))
    page.click('#work-inspector-close-btn');page.screenshot(path=str(shots/'work-inspector-closed.png'));page.click('#work-inspector-toggle-btn')
    page.set_viewport_size({'width':390,'height':844});page.locator('#work-mobile-tabs [data-work-tab=files]').click();expect(page.locator('.cm-content')).to_be_visible();page.screenshot(path=str(shots/'work-editor-mobile.png'));page.click('#work-inspector-close-btn');expect(page.locator('#work-activity-pane')).to_be_visible();page.locator('#work-mobile-tabs [data-work-tab=files]').click()
    page.locator('#work-mobile-tabs [data-work-tab=activity]').click();page.screenshot(path=str(shots/'work-conversation-mobile.png'));page.set_viewport_size({'width':1280,'height':820});page.click('#work-back-launch-btn');page.locator('.work-recent-card',has_text='Create me a calculator').click();page.screenshot(path=str(shots/'work-failed-task.png'))
    page.click('#work-back-launch-btn');page.locator('#work-model-select + .selector-popover .selector-trigger').click();page.screenshot(path=str(shots/'work-model-selector.png'));page.keyboard.press('Escape')
    box=page.locator('#theme-btn').bounding_box()
    if not box or box['x']<0:page.click('#sidebar-toggle-btn')
    page.click('#theme-btn');page.wait_for_timeout(250);page.screenshot(path=str(shots/'work-light-theme.png'));page.click('#settings-btn');page.select_option('#set-theme-pref','system');page.click('#close-settings');page.wait_for_timeout(250);page.screenshot(path=str(shots/'work-system-theme.png'));browser.close()
   assert not errors,errors
   Path('reports/phase11_work_browser.json').write_text(json.dumps({'passed':True,'scope':'Actual Chromium, real offline successful command fixture plus replay of the preserved failed autonomous GUI trial; fixture success is not autonomous capability','screenshots':[str(p) for p in shots.glob('work-*.png')],'page_errors':errors,'command_exit':result['exit_code']},indent=2))
  finally:server.should_exit=True;thread.join(timeout=10);client.close()
if __name__=='__main__':main()
