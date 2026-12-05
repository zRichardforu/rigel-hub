"""One bounded autonomous attempt. Does not write or repair model-created code."""
import asyncio,json,os,sys,time
from pathlib import Path
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.main import create_app
async def main():
    root=Path('/tmp/rigel-phase11-gui-live');root.mkdir(exist_ok=True)
    config=Path('config.toml').read_text()+'\n[work]\ncontainer_image="localhost/rigel-work-gui:v1"\n'
    (root/'config.toml').write_text(config)
    app=create_app(config_path=root/'config.toml',base_dir=root);s=app.state.hub
    s.db.save_model_profile('gemma4-e4b-Q4_K_M.gguf',{'context':6144});s.catalog.scan(s.db.get_model_profiles())
    async with app.router.lifespan_context(app):
        start=time.monotonic()
        job=s.work_manager.submit_job(goal='Create me a calculator with GUI in C++ and compile it for Linux. Provide the actual executable and source as downloadable files. Work is offline; use the known environment manifest. Verify the build and headless GUI initialization with the installed Xvfb without accessing a host display. Do not substitute a terminal application.',model_id='gemma4-e4b-Q4_K_M.gguf',thinking_effort='medium',budget={'seconds':300,'tools':24,'tokens':8192,'failures':3})
        while True:
            current=s.work_store.get_job(job['id'])
            if current['status'] in ('completed','failed','cancelled'):break
            if time.monotonic()-start>390:
                s.work_manager.cancel_job(job['id']);break
            await asyncio.sleep(.5)
        project=s.work_store.get_project(job['project_id']);files=s.work_runtime.workspaces.files(project)
        elf=[]
        for entry in files:
            with (Path(project['root_path'])/entry['path']).open('rb') as f:
                if f.read(4)==b'\x7fELF':elf.append(entry['path'])
        result={'job':s.work_store.get_job(job['id']),'elapsed_seconds':time.monotonic()-start,'files':files,'elf_files':elf,'events':s.work_store.list_events(job['id'],limit=1000),'artifacts':s.work_store.list_work_artifacts(job_id=job['id']),'scope':'One actual model-selected attempt; no manual source writing/repair. ELF existence alone does not establish calculator correctness.'}
        Path('reports/phase11_gui_live.json').write_text(json.dumps(result,indent=2));print(current['status'],elf,flush=True)
asyncio.run(main())
