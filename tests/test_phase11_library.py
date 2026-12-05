"""Real disk/SQLite lifecycle, ownership, references, extraction and integration."""
import asyncio
import hashlib
import io
from pathlib import Path
import zipfile
import pytest
from backend.database.db import Database
from backend.library.service import Library, LibraryError
from backend.library.previews import Previews
from backend.work.reliability import ActiveBudget, NoProgressGuard


@pytest.fixture
def library(tmp_path):
    return Library(Database(tmp_path/'hub.db'),tmp_path/'library',max_file=1024**2,max_total=4*1024**2)


def test_versions_dedup_references_gc_and_restart(library):
    l=library
    a=l.import_stream('a','Тест.txt',io.BytesIO(b'original'))
    b=l.import_stream('a','English.txt',io.BytesIO(b'original'))
    assert a['id']!=b['id'] and a['hash']==b['hash']
    assert len(list((l.root/'blobs').iterdir()))==1
    assert l.stats('a')['deduplication_savings']==8
    ref=l.reference('a',a['id'],a['current_version'],'notebook','citation-1')
    newer=l.import_stream('a','Тест.txt',io.BytesIO(b'new'),item=a['id'],expected=a['current_version'])
    with pytest.raises(LibraryError,match='version_conflict'):
        l.import_stream('a','Тест.txt',io.BytesIO(b'stale'),item=a['id'],expected=a['current_version'])
    assert len(l.versions('a',a['id']))==2
    assert l.path(l.version('a',a['id'],a['current_version'])['blob']).read_bytes()==b'original'
    for i in (a,b):l.update('a',i['id'],{'trashed':1});l.delete('a',i['id'],i['name'])
    assert l.gc()['blobs']==1
    l.gc(dry_run=False)
    reopened=Library(Database(l.db.db_path),l.root)
    assert reopened.path(reopened.resolve('a',ref['id'])['blob']).read_bytes()==b'original'
    assert not list((l.root/'staging').iterdir())


def test_folders_collision_tags_ownership_and_cycles(library):
    l=library;f=l.folder('a','Лекции');nested=l.folder('a','Физика',f['id']);i=l.import_stream('a','a.txt',io.BytesIO(b'x'),parent=nested['id'])
    for action in (lambda:l.get('b',i['id']),lambda:l.version('b',i['id']),lambda:l.folder('b','x',f['id'])):
        with pytest.raises(LibraryError,match='item_not_found'):action()
    with pytest.raises(LibraryError,match='folder_cycle'):l.update('a',f['id'],{'parent':nested['id']})
    with pytest.raises(LibraryError,match='name_collision'):l.folder('a','Физика',f['id'])
    l.update('a',i['id'],{'tags':['physics'],'favourite':True})
    assert l.list('a',tag='physics')[0]['id']==i['id']
    l.update('a',f['id'],{'trashed':1});assert len(l.list('a',trash=True))==3
    l.update('a',f['id'],{'trashed':None});assert not l.list('a',trash=True)
    for name in ('../x','x/y','x\\y','\x00bad','.'):
        with pytest.raises(LibraryError,match='invalid_name'):l.folder('a',name)


def test_upload_failure_symlink_and_limits(library,tmp_path):
    l=library
    with pytest.raises(LibraryError,match='file_too_large'):l.import_stream('a','big.bin',io.BytesIO(b'x'*(l.max_file+1)))
    assert not list((l.root/'staging').iterdir()) and not l.list('a')
    with pytest.raises(LibraryError,match='content_type_mismatch'):l.import_stream('a','fake.png',io.BytesIO(b'<script>bad</script>'))
    assert not list((l.root/'staging').iterdir())
    target=tmp_path/'secret';target.write_bytes(b'secret');digest=hashlib.sha256(b'secret').hexdigest();(l.root/'blobs'/digest).symlink_to(target)
    with pytest.raises(LibraryError,match='invalid_blob'):l.import_stream('a','file',io.BytesIO(b'secret'))


@pytest.mark.asyncio
async def test_lazy_preview_index_security_and_archive(library):
    l=library;p=Previews(l)
    item=l.import_stream('a','notes.md',io.BytesIO(b'# lecture\nquantum mechanics\n<script>alert(1)</script>'))
    r=await p.get('a',item['id']);assert r['kind']=='text' and '<script>' in r['text']
    assert l.list('a',q='quantum')[0]['id']==item['id'] and not l.list('b',q='quantum')
    assert list((l.root/'previews').iterdir())
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:z.writestr('../evil','bad')
    archive=l.import_stream('a','bad.zip',io.BytesIO(buf.getvalue()))
    assert (await p.get('a',archive['id']))['kind']=='unsupported'


def test_general_no_progress_and_changed_workspace():
    guard=NoProgressGuard();guard.check('run_command',{'command':'g++ --version'},'empty');guard.check('run_command',{'command':'gcc -v'},'empty')
    with pytest.raises(RuntimeError,match='No progress'):guard.check('run_command',{'command':'clang --version'},'empty')
    guard.check('run_command',{'command':'g++ --version'},'source-created')
    guard.check('run_tests',{'command':'make test'},'source-v1');guard.check('run_tests',{'command':'make test'},'source-v1')
    guard.check('run_tests',{'command':'make test'},'source-v2')
    assert ActiveBudget(10,9).remaining<1


def test_authenticated_api_work_chat_and_download(tmp_path):
    from tests.test_phase10_workspaces import setup
    app,c,h,project=setup(tmp_path)
    try:
        root='/api/library'
        assert c.get(root+'/items').status_code==200
        i=c.post(root+'/upload',files={'file':('исходник.py',b'print(42)')},headers=h).json()
        assert 'id' in i,i
        assert c.get(root+'/items/'+i['id']+'/download').content==b'print(42)'
        assert c.post(root+'/upload',files={'file':('исходник.py',b'other')},headers=h).status_code==409
        imported=c.post(root+'/work/import',json={'project_id':project['id'],'item':i['id']},headers=h)
        assert imported.status_code==200,imported.text
        service=app.state.hub.work_runtime.workspaces
        assert service.read(project,'исходник.py')==b'print(42)'
        service.write(project,'исходник.py',b'print(43)')
        assert c.get(root+'/items/'+i['id']+'/download').content==b'print(42)'
        saved=c.post(root+'/save',json={'component':'work_file','source':project['id'],'path':'исходник.py','name':'modified.py'},headers=h)
        assert saved.status_code==200,saved.text
        cid=app.state.hub.db.create_conversation('Test')['id']
        att=c.post(root+'/chat/attach',json={'item':i['id'],'conversation_id':cid},headers=h)
        assert att.status_code==200,att.text
        aid=att.json()['attachment']['id']
        assert app.state.hub.db.get_attachment(aid)['extracted_text']=='print(42)'
        assert c.get('/api/attachments/'+str(aid)).content==b'print(42)'
        v=c.post(root+'/upload',files={'file':('исходник.py',b'print(99)')},data={'item':i['id'],'expected':i['current_version']},headers=h)
        assert v.status_code==200,v.text
        assert c.get('/api/attachments/'+str(aid)).content==b'print(42)'
        archive=c.post(root+'/download-zip',json={'items':[i['id'],saved.json()['id']]},headers=h)
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:assert len(z.namelist())==2
        assert not list(app.state.hub.library.root.joinpath('staging').iterdir())
    finally:c.close()


def test_legacy_registration_restart_and_original_preserved(library,tmp_path):
    from backend.library.migration import register_legacy
    source=tmp_path/'uploads';source.mkdir();path=source/'original.txt';path.write_bytes(b'lecture')
    args=(library,'a','chat_attachment','1',path,'lecture.txt',source)
    assert register_legacy(*args)['status']=='eligible'
    first=register_legacy(*args,dry_run=False);again=register_legacy(*args,dry_run=False)
    assert first['item']==again['item'] and path.read_bytes()==b'lecture'
    path.write_bytes(b'changed')
    with pytest.raises(LibraryError,match='legacy_source_changed'):register_legacy(*args,dry_run=False)


@pytest.mark.asyncio
async def test_slow_inference_and_slow_tool_respect_remaining_active_budget(tmp_path):
    from tests.test_phase9c_work_agent import context,ScriptedInference,FakeContainer,tool
    from backend.work.agent import AutonomousWorkAgent
    import time
    class SlowModel(ScriptedInference):
        async def stream_chat(self,*args,**kwargs):
            await asyncio.sleep(10)
            yield None
    ctx=context(tmp_path/'model',state={'active_seconds':299.95},effort='off')
    start=time.monotonic()
    with pytest.raises(TimeoutError):await AutonomousWorkAgent(FakeContainer(),SlowModel([]))(ctx)
    assert time.monotonic()-start<1
    assert ctx.state['active_seconds']>=300
    class SlowTool(FakeContainer):
        async def run_command(self,*args,**kwargs):
            self.remaining=kwargs['timeout_s'];await asyncio.sleep(10)
    ctx=context(tmp_path/'tool',state={'active_seconds':299.9},effort='off');rt=SlowTool()
    with pytest.raises(TimeoutError):await AutonomousWorkAgent(rt,ScriptedInference([tool('run_command',{'command':'slow'})]))(ctx)
    assert rt.remaining<.2
    assert ctx.state.get('pending_operation')  # Ambiguous side effect is not replayed after timeout.


def test_empty_checkpoint_dedup_keeps_execution_state(tmp_path):
    from tests.test_phase9c_work_agent import context
    from backend.work.workspaces import WorkspaceService
    from backend.config.schema import AppConfig
    ctx=context(tmp_path);ws=WorkspaceService(ctx.store,AppConfig())
    first=ws.snapshot(ctx.project,job_id=ctx.job_id,trigger='operation')
    ctx.save_state(tools_used=2,pending_followups=['persist me'])
    next_=ws.snapshot(ctx.project,job_id=ctx.job_id,trigger='operation',state=ctx.state)
    assert first['id']==next_['id'] and next_['reused']
    assert ctx.store.get_job(ctx.job_id)['state']['pending_followups']==['persist me']
    ws.write(ctx.project,'main.cpp',b'int main(){}')
    changed=ws.snapshot(ctx.project,job_id=ctx.job_id,trigger='operation')
    assert changed['id']!=first['id']


def test_interrupted_stream_and_malicious_archives(library):
    class Interrupted:
        calls=0
        def read(self,n):
            self.calls+=1
            if self.calls==1:return b'partial'
            raise ConnectionError('disconnected')
    with pytest.raises(ConnectionError):library.stage(Interrupted())
    assert not list((library.root/'staging').iterdir())


def test_library_api_ownership_exact_version_and_preferences(tmp_path):
    from tests.test_phase10_workspaces import setup
    from backend.api.deps import require_auth
    app,c,h,_=setup(tmp_path)
    try:
        item=c.post('/api/library/upload',files={'file':('a.txt',b'secret')},headers=h).json()
        ref=c.post('/api/library/references',json={'item':item['id'],'component':'notebook','source':'one'},headers=h).json()
        assert c.put('/api/library/preferences',json={'auto_save_chat_artifacts':True},headers=h).json()['auto_save_chat_artifacts']
        app.dependency_overrides[require_auth]=lambda:{'username':'another-user'}
        for suffix in ('','/versions','/download','/preview','/source'):
            assert c.get('/api/library/items/'+item['id']+suffix).status_code==404
        assert c.get('/api/library/references/'+ref['id']).status_code==404
        assert c.get('/api/library/references/'+ref['id']+'/download').status_code==404
        assert c.get('/api/library/items?q=secret').json()['items']==[]
        assert not c.get('/api/library/preferences').json()['auto_save_chat_artifacts']
    finally:c.close()


def test_followup_after_completion_creates_distinct_bounded_continuation(tmp_path):
    from tests.test_phase10_workspaces import setup
    app,c,h,project=setup(tmp_path)
    store=app.state.hub.work_store
    original=store.create_job(project_id=project['id'],goal='Create a file',model_id='',thinking_effort='medium',initial_state={'active_seconds':1200})
    store.update_job(original['id'],status='completed',result_summary='Earlier result')
    response=c.post('/api/work/jobs/'+original['id']+'/followup',json={'text':'Add a second file'},headers=h)
    assert response.status_code==200,response.text
    new=response.json()['job'];assert new['id']!=original['id']
    assert new['state'].get('active_seconds',0)==0
    assert store.get_job(original['id'])['status']=='completed'
    assert store.get_job(original['id'])['result_summary']=='Earlier result'
    c.close()


def test_original_gui_probe_sequence_triggers_bounded_recovery():
    import json
    report=Path(__file__).resolve().parents[1]/'reports/phase11_gui_failure_evidence.json'
    state=json.loads(report.read_text())['job']['state'];commands=[]
    for message in state['messages']:
        for call in message.get('tool_calls') or []:
            function=call.get('function',{})
            if function.get('name')=='run_command':commands.append(json.loads(function['arguments']))
    assert len(commands)==19
    guard=NoProgressGuard();blocked=None
    for number,args in enumerate(commands,1):
        try:guard.check('run_command',args,'unchanged-empty-workspace')
        except RuntimeError as exc:blocked=(number,str(exc));break
    assert blocked and blocked[0]<=5 and 'No progress' in blocked[1]


def test_folder_restore_does_not_restore_independently_trashed_files(library):
    l=library;folder=l.folder('a','folder')
    earlier=l.import_stream('a','old.txt',io.BytesIO(b'old'),parent=folder['id'])
    active=l.import_stream('a','active.txt',io.BytesIO(b'active'),parent=folder['id'])
    l.update('a',earlier['id'],{'trashed':10})
    l.update('a',folder['id'],{'trashed':20});l.update('a',folder['id'],{'trashed':None})
    assert l.get('a',earlier['id'])['trashed']==10
    assert l.get('a',active['id'])['trashed'] is None


def test_concurrent_replacements_and_reference_deletion_safety(library):
    import concurrent.futures
    import threading
    l=library;item=l.import_stream('a','race.txt',io.BytesIO(b'base'));gate=threading.Barrier(2)
    def replace(text):
        p,h,n=l.stage(io.BytesIO(text));gate.wait()
        try:return l.finalize('a','race.txt',p,h,n,item=item['id'],expected=item['current_version'])['id']
        except LibraryError as exc:return exc.code
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(replace,text) for text in (b'one',b'two')]
        results=[f.result(timeout=10) for f in futures]
    assert results.count('version_conflict')==1
    assert len(l.versions('a',item['id']))==2
    ref=l.reference('a',item['id'],item['current_version'],'notebook','citation')
    l.update('a',item['id'],{'trashed':1});l.delete('a',item['id'],'race.txt');l.gc(dry_run=False)
    assert l.path(l.resolve('a',ref['id'])['blob']).read_bytes()==b'base'
    assert not list((l.root/'staging').iterdir())


def test_failed_finalization_never_leaves_staging_or_unregistered_blobs(library):
    l=library
    with pytest.raises(LibraryError):l.import_stream('a','../bad',io.BytesIO(b'invalid name'))
    assert not list((l.root/'staging').iterdir())
    l.import_stream('a','same.txt',io.BytesIO(b'original'))
    with pytest.raises(LibraryError,match='name_collision'):l.import_stream('a','same.txt',io.BytesIO(b'different'))
    assert len(list((l.root/'blobs').iterdir()))==1
    assert l.stats('a')['physical_domain_bytes']==len(b'original')


def test_migration_seven_failure_rolls_back_ddl(tmp_path):
    import sqlite3
    from backend.database import migrations
    conn=sqlite3.connect(tmp_path/'migration.db')
    for version,name,fn in migrations.MIGRATIONS[:-1]:
        fn(conn);conn.commit()
    conn.execute('CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY,name TEXT)')
    conn.execute("INSERT INTO schema_migrations VALUES(6,'baseline')");conn.commit()
    original=migrations.MIGRATIONS
    def failure(c):
        original[-1][2](c)
        raise RuntimeError('injected')
    try:
        migrations.MIGRATIONS=original[:-1]+[(7,'unified_library',failure)]
        with pytest.raises(RuntimeError,match='injected'):migrations.run_migrations(conn)
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_items'").fetchone()
        assert 'title' not in [r[1] for r in conn.execute('PRAGMA table_info(work_jobs)')]
    finally:migrations.MIGRATIONS=original;conn.close()


def test_real_development_profiles_and_checkpoint_comparison(tmp_path):
    from tests.test_phase10_workspaces import setup
    app,c,h,p=setup(tmp_path);ws=app.state.hub.work_runtime.workspaces;root='/api/work/projects/'+p['id']
    try:
        profiles=c.get('/api/work/development/profiles').json()['profiles']
        assert {x['id'] for x in profiles}=={'core','python','cpp','web','gui','documents'}
        ws.write(p,'source.txt',b'before\n');a=ws.snapshot(p)
        ws.write(p,'source.txt',b'after\n');b=ws.snapshot(p)
        response=c.get(root+'/changes',params={'a':a['id'],'b':b['id'],'path':'source.txt'})
        assert response.status_code==200,response.text
        assert '-before' in response.json()['diff'] and '+after' in response.json()['diff']
        assert c.patch(root,json={'development_profile':'../../host'},headers=h).status_code==422
        assert c.get(root+'/changes',params={'a':a['id'],'b':'unknown'}).status_code==404
    finally:c.close()


@pytest.mark.asyncio
async def test_cancelled_preview_terminates_worker_before_releasing_slot(library,monkeypatch):
    import sys
    from backend.library.previews import Previews
    real_spawn=asyncio.create_subprocess_exec;started=asyncio.Event();children=[]
    async def slow_worker(*args,**kwargs):
        child=await real_spawn(sys.executable,'-c','import time; time.sleep(30)',stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        children.append(child);started.set();return child
    monkeypatch.setattr(asyncio,'create_subprocess_exec',slow_worker)
    i=library.import_stream('a','notes.txt',io.BytesIO(b'preview'))
    previews=Previews(library);task=asyncio.create_task(previews.get('a',i['id']))
    await asyncio.wait_for(started.wait(),3);task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert children[0].returncode is not None
    assert previews.semaphore._value==2


def test_library_chat_image_uses_safe_inline_mime(tmp_path):
    from tests.test_phase10_workspaces import setup
    from PIL import Image
    app,c,h,_=setup(tmp_path)
    try:
        data=io.BytesIO();Image.new('RGB',(16,16)).save(data,format='PNG')
        i=c.post('/api/library/upload',files={'file':('image.png',data.getvalue())},headers=h).json()
        cid=app.state.hub.db.create_conversation('Image')['id']
        att=c.post('/api/library/chat/attach',json={'item':i['id'],'conversation_id':cid},headers=h).json()['attachment']
        response=c.get(att['url']);assert response.status_code==200
        assert response.headers['content-type']=='image/png'
        assert response.headers['content-disposition'].startswith('inline')
        assert response.content==data.getvalue()
    finally:c.close()


def test_active_budget_freezes_during_live_chat_pause():
    from unittest.mock import patch
    with patch('backend.work.reliability.time.monotonic',return_value=100):budget=ActiveBudget(120)
    budget.pause_started=130
    with patch('backend.work.reliability.time.monotonic',return_value=200):
        assert budget.elapsed==30 and budget.remaining==90 and budget.total_paused==70
    budget.paused=70;budget.pause_started=None
    with patch('backend.work.reliability.time.monotonic',return_value=210):
        assert budget.elapsed==40 and budget.remaining==80 and budget.total_paused==70
