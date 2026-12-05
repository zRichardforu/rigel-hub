"""One bounded live Python task; other release smoke evidence comes from regression/recovery reports."""
import asyncio,json,sys,zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.main import create_app
async def main():
    root=Path('/tmp/rigel-alpha-smoke');root.mkdir(exist_ok=True)
    (root/'config.toml').write_text(Path('config.toml').read_text())
    app=create_app(config_path=root/'config.toml',base_dir=root)
    async with app.router.lifespan_context(app):
        s=app.state.hub
        job=s.work_manager.submit_job(goal='Create greet.py that prints the integer result of 169**2. Run it with run_tests using python3 greet.py, observe the output and export a ZIP. Execute real tools.',model_id='gemma4-e4b-Q4_K_M.gguf',thinking_effort='low',budget={'tools':8,'tokens':4096,'seconds':180,'failures':2})
        while True:
            j=s.work_store.get_job(job['id'])
            if j['status'] in ('completed','failed','cancelled'):break
            await asyncio.sleep(.5)
        project=s.work_store.get_project(j['project_id']);files=s.work_runtime.workspaces.files(project)
        artifacts=s.work_store.list_work_artifacts(job_id=j['id']);archives=[]
        for a in artifacts:
            with zipfile.ZipFile(a['storage_path']) as z:archives.append(z.testzip() is None and 'greet.py' in z.namelist())
        passed=j['status']=='completed' and any(t.get('ok') and t.get('stdout','').strip()=='28561' for t in j['state'].get('test_results',[])) and bool(archives) and all(archives)
        report={'passed':passed,'job':j,'files':files,'artifacts':artifacts,'events':s.work_store.list_events(j['id']),'scope':'One bounded actual model-selected Python task; no C++ acceptance or broad model certification'}
        Path('reports/alpha_live_smoke.json').write_text(json.dumps(report,indent=2));print('ALPHA LIVE SMOKE',passed,flush=True)
asyncio.run(main())
