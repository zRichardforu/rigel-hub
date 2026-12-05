"""Bounded real loopback HTTP streaming measurements on isolated fixture data."""
import hashlib,json,os,resource,sys,tempfile,threading,time
from pathlib import Path
os.environ['RIGEL_HUB_SKIP_DEFAULT_APP']='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tests.test_phase10_workspaces import setup
import httpx,uvicorn
with tempfile.TemporaryDirectory(prefix='library-http-',dir='reports') as tmp:
 app,c,h,_=setup(Path(tmp));server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='error'));thread=threading.Thread(target=server.run,daemon=True);thread.start();deadline=time.monotonic()+10
 while not server.started and time.monotonic()<deadline:time.sleep(.02)
 assert server.started
 base='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1]);source=Path(tmp)/'fixture.bin'
 with source.open('wb') as f:
  for _ in range(64):f.write(b'0123456789abcdef'*16384)
 with source.open('rb') as f:original=hashlib.file_digest(f,'sha256').hexdigest()
 try:
  with httpx.Client(base_url=base,cookies=dict(c.cookies),headers=h,timeout=30) as client:
   rss_before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss;t=time.perf_counter()
   with source.open('rb') as f:response=client.post('/api/library/upload',files={'file':('fixture.bin',f)})
   response.raise_for_status();elapsed=time.perf_counter()-t;item=response.json();rss_after=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
   t=time.perf_counter();digest=hashlib.sha256();size=0
   with client.stream('GET',item['download_url']) as download:
    download.raise_for_status()
    for block in download.iter_bytes(65536):size+=len(block);digest.update(block)
   download_seconds=time.perf_counter()-t
   assert digest.hexdigest()==original and size==source.stat().st_size
   t=time.perf_counter();listing=client.get('/api/library/items');listing.raise_for_status();listing_ms=(time.perf_counter()-t)*1000
   report={'scope':'real authenticated HTTP loopback streaming on ext4 workspace, warm cache, isolated temporary DB; run alongside regression workload','bytes':size,'upload_mib_s':size/1048576/elapsed,'download_mib_s':size/1048576/download_seconds,'listing_ms':listing_ms,'hub_process_idle_peak_rss_kib':rss_before,'peak_rss_growth_during_upload_kib':rss_after-rss_before,'download_sha256_verified':True,'library_only_idle_increment':'not isolated from Hub process'}
   Path('reports/phase11_library_http_performance.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
 finally:server.should_exit=True;thread.join(timeout=10);c.close()
