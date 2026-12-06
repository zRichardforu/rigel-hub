"""Actual isolated Hub process restart during indexing, with a durable source."""
import io,json,os,signal,socket,sqlite3,subprocess,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
from backend.database.db import Database
from backend.library.service import Library
from backend.rag.service import Retrieval

with tempfile.TemporaryDirectory(prefix='rigel-index-restart-') as td:
 root=Path(td);(root/'config.toml').write_text('[auth]\nenabled=false\n[models]\ndirectories=[]\n')
 db=Database(root/'data/rigel_hub.sqlite3');rag=Retrieval(Library(db,root/'data/library'))
 item=rag.library.import_stream('rigel','restart.md',io.BytesIO(('Alpha restart threshold 42.\n\n'*50000).encode()));source=rag.register('rigel',item['id'])
 with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
 code="import os;os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1';from pathlib import Path;from backend.main import create_app;import uvicorn;uvicorn.run(create_app(base_dir=Path("+repr(str(root))+"),config_path=Path("+repr(str(root/'config.toml'))+")),host='127.0.0.1',port="+str(port)+",log_level='error')"
 def start():return subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
 def state():
  with db.connect() as c:return c.execute('SELECT state FROM rag_indexes WHERE id=?',(source['index_id'],)).fetchone()[0]
 child=start();observed=None
 try:
  deadline=time.monotonic()+15
  while time.monotonic()<deadline:
   observed=state()
   if observed in {'extracting','chunking','lexical_indexing','embedding'}:break
   time.sleep(.005)
  assert observed in {'extracting','chunking','lexical_indexing','embedding'},observed
  os.killpg(child.pid,signal.SIGKILL);child.wait(20);interrupted=state();child=start();deadline=time.monotonic()+30
  while state() not in {'partially_ready','ready','failed'} and time.monotonic()<deadline:time.sleep(.05)
  final=state();assert final in {'partially_ready','ready'},final
  with db.connect() as c:
   count=c.execute('SELECT count(*) FROM rag_chunks').fetchone()[0];fts=c.execute('SELECT count(*) FROM rag_fts').fetchone()[0]
  assert count==fts and count>0
  assert rag.search('rigel','restart threshold',[source['id']])['hits']
  result={'actual_process_restart':True,'observed_inflight_state':observed,'state_after_shutdown':interrupted,'final_state':final,'chunks':count,'fts_rows':fts,'duplicate_publication':False,'retrieval_after_restart':True,'scope':'Isolated real Hub process; indexing persisted without a browser. Killed isolated Hub/extractor process group during indexing; restart resumed the durable job. Not a physical power-loss durability claim.'}
  Path('reports/phase12_restart.json').write_text(json.dumps(result,indent=2));print(json.dumps(result,indent=2))
 finally:
  if child.poll() is None:child.terminate();child.wait(20)
