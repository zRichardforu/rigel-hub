"""Hardware resource admission fixture, no generation or autonomous model attempt."""
import asyncio,io,json,os,sys,tempfile,time
from pathlib import Path
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.main import create_app
async def main():
 with tempfile.TemporaryDirectory(prefix='rigel-library-lease-',dir='reports') as tmp:
  root=Path(tmp).resolve();(root/'config.toml').write_text(Path('config.toml').read_text());app=create_app(config_path=root/'config.toml',base_dir=root);s=app.state.hub;result={}
  async def runner(ctx):
   ctx.set_status('executing_tool','Controlled Library resource measurement; no generation')
   lease=s.resource_manager.get_status()['lease'];before=s.inference.get_status();start=time.monotonic()
   item=await asyncio.to_thread(s.library.import_stream,'rigel','fixture.bin',io.BytesIO(b'x'*(16*1024**2)))
   result.update(work_lease=lease,upload_seconds=time.monotonic()-start)
   start=time.monotonic();await asyncio.to_thread(s.library.list,'rigel');result['listing_seconds']=time.monotonic()-start
   text=await asyncio.to_thread(s.library.import_stream,'rigel','notes.txt',io.BytesIO(b'Physics lecture'))
   start=time.monotonic();preview=await s.library_previews.get('rigel',text['id']);result['preview_seconds']=time.monotonic()-start
   assert preview['text']=='Physics lecture'
   after=s.inference.get_status()
   assert before['state']==after['state'] and before['active_model']['id']==after['active_model']['id'] and before['active_context']==after['active_context'],'Library changed model admission'
   assert before['last_metrics']==after['last_metrics'],'Library triggered generation'
   assert s.library.path(item['hash']).stat().st_size==16*1024**2
   return 'Controlled Library operations completed under the actual Work resource lease; no inference request.'
  s.work_manager.set_runner(runner)
  async with app.router.lifespan_context(app):
   job=s.work_manager.submit_job(goal='Controlled Library resource admission fixture, no generation',model_id='gemma4-e4b-Q4_K_M.gguf',thinking_effort='off')
   deadline=time.monotonic()+120
   while s.work_store.get_job(job['id'])['status'] not in ('completed','failed','cancelled'):
    if time.monotonic()>deadline:raise TimeoutError('Resource admission fixture exceeded120s')
    await asyncio.sleep(.2)
   current=s.work_store.get_job(job['id']);assert current['status']=='completed',current.get('error_text')
   result.update(passed=True,scope='Actual Work model lease; model loaded solely for resource admission; zero generation calls; Library did not change inference state')
   Path('reports/phase11_library_work_lease.json').write_text(json.dumps(result,indent=2))
asyncio.run(main())
