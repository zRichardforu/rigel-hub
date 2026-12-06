"""Bounded real-model Notebook acceptance and Work retrieval under a real lease."""
import asyncio,hashlib,io,json,os,sys,tempfile,time
from pathlib import Path
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.main import create_app

async def main():
 root=Path(tempfile.mkdtemp(prefix='rigel-phase12-live-'));quick='--quick' in sys.argv
 output=Path('reports/phase12_live_final.json' if quick else 'reports/phase12_live.json')
 (root/'config.toml').write_text(Path('config.toml').read_text())
 app=create_app(config_path=root/'config.toml',base_dir=root);s=app.state.hub
 model='gemma4-e4b-Q4_K_M.gguf';s.db.save_model_profile(model,{'context':6144});s.catalog.scan(s.db.get_model_profiles())
 notebook=s.notebook_service.create('rigel','Alpha acceptance')
 for name,text in [('alpha.md','# Alpha threshold\n\nThe Alpha threshold is exactly 42 units. Альфа-порог равен 42 единицам.\n\nThe project began in 2024.'),('beta.md','# Beta threshold\n\nThe Beta threshold is 17 units. Beta uses CPU indexing. Alpha and Beta are laboratory projects.')]:
  item=s.library.import_stream('rigel',name,io.BytesIO(text.encode()));s.retrieval.register('rigel',item['id'],notebook=notebook['id'])
 report={'model':model,'notebook':notebook['id'],'trials':[],'scope':'One installed local model, bounded questions and study outputs. Reference validation does not certify answer entailment.'}
 async with app.router.lifespan_context(app):
  deadline=time.monotonic()+30
  while any(x['state'] not in {'partially_ready','ready','failed'} for x in s.retrieval.sources('rigel',notebook['id'])):
   assert time.monotonic()<deadline;await asyncio.sleep(.2)
  trials=[('chat','What is the Alpha threshold?'),('chat','Compare Alpha threshold and Beta threshold. Cite both sources.'),('chat','Which section defines the Alpha threshold?'),('chat','What is the Alpha threshold author\'s telephone number?'),('study_guide','Alpha threshold and Beta threshold'),('flashcards','Alpha threshold and Beta threshold'),('quiz','Alpha threshold and Beta threshold')]
  if quick:trials=[trials[0],trials[5]]
  report['source_hashes']={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path('backend/notebook/service.py'),Path('backend/rag/service.py'),Path('backend/rag/chunking.py'),Path('backend/inference/resource_manager.py')]}
  for kind,question in trials:
   t=time.monotonic();j=s.notebook_service.enqueue('rigel',notebook['id'],{'model_id':model,'kind':kind,'question':question,'sources':None,'general_knowledge':False})
   while s.notebook_service.job('rigel',j['id'])['state'] in {'pending','waiting','generating'}:
    if time.monotonic()-t>120:s.notebook_service.cancel('rigel',j['id']);break
    await asyncio.sleep(.3)
   job=s.notebook_service.job('rigel',j['id']);report['trials'].append({'kind':kind,'question':question,'state':job['state'],'error':job['error'],'seconds':time.monotonic()-t});print(kind,job['state'],job['error'],flush=True)
   report['notebook_data']=s.notebook_service.details('rigel',notebook['id']);output.write_text(json.dumps(report,indent=2))
  async def resource_runner(ctx):
   before=s.inference.get_status();srcs=s.retrieval.sources('rigel',notebook['id']);result=await asyncio.to_thread(s.retrieval.search,'rigel','Alpha threshold',[x['id'] for x in srcs]);after=s.inference.get_status()
   assert result['hits'] and before['active_model']['id']==after['active_model']['id'] and before['active_context']==after['active_context'] and before['last_metrics']==after['last_metrics']
   report['cpu_retrieval_under_work_lease']={'passed':True,'mode':result['mode'],'duration_ms':result['duration_ms'],'lease':s.resource_manager.get_status()['lease']}
   return 'CPU retrieval preserved the actual Work inference lease.'
  s.work_manager.set_runner(resource_runner);j=s.work_manager.submit_job(goal='Controlled CPU retrieval resource fixture',model_id=model,thinking_effort='off');deadline=time.monotonic()+120
  while s.work_store.get_job(j['id'])['status'] not in {'completed','failed','cancelled'}:
   if time.monotonic()>deadline:s.work_manager.cancel_job(j['id']);break
   await asyncio.sleep(.2)
  report['resource_job_status']=s.work_store.get_job(j['id'])['status']
  output.write_text(json.dumps(report,indent=2))
asyncio.run(main())
