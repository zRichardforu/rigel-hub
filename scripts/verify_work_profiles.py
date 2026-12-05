"""Deterministic offline development profile inventory, no model required."""
import asyncio,json,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.config.schema import AppConfig
from backend.database.db import Database
from backend.work.store import WorkStore
from backend.work.container import PodmanWorkRuntime
from backend.work.environment import discover
async def main():
 with tempfile.TemporaryDirectory(prefix='work-profiles-') as tmp:
  root=Path(tmp);cfg=AppConfig();store=WorkStore(Database(root/'db'),root);rt=PodmanWorkRuntime(cfg,store);report={}
  try:
   for profile in ('core','gui'):
    p=store.create_project(profile,meta={'development_profile':profile})
    report[profile]={'manifest':await discover(rt,p)}
    report[profile]['documents']=await rt.run_command(p,"python3 -c \"import importlib.util,json; print(json.dumps({m:importlib.util.find_spec(m) is not None for m in ['docx','openpyxl','reportlab','odf','pptx']}))\"",timeout_s=10)
   assert report['gui']['manifest']['verified_toolchain']
   assert report['gui']['manifest']['executables']['pkg-config']
   assert all(json.loads(report['core']['documents']['stdout']).values()),report['core']['documents']
   Path('reports/phase11_development_profiles.json').write_text(json.dumps(report,indent=2));print('Development profiles verified')
  finally:await rt.stop_all_containers()
asyncio.run(main())
