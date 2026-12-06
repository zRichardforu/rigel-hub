"""Functional retrieval, exact-version lifecycle, owner isolation and durable jobs."""
import asyncio
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
import pytest
from backend.database.db import Database
from backend.library.service import Library,LibraryError
from backend.rag.service import Retrieval,dumps
from backend.rag.chunking import chunk
from backend.rag.lexical import scores
from backend.notebook.service import NotebookService,validate_study
from tests.test_phase10_workspaces import setup

@pytest.fixture
def rag(tmp_path):return Retrieval(Library(Database(tmp_path/'db'),tmp_path/'library'))

def source(rag,text='Квантовый компьютер uses qubits. Alpha threshold is 42.',name='notes.md',owner='alice'):
    item=rag.library.import_stream(owner,name,io.BytesIO(text.encode()))
    return item,rag.register(owner,item['id'])

async def index(rag,s):
    with rag.db.connect() as c:r=c.execute('SELECT * FROM rag_indexes WHERE id=?',(s['index_id'],)).fetchone()
    await rag.index(dict(r))

@pytest.mark.asyncio
async def test_real_index_search_citation_versions_and_shared_storage(rag):
    item,s=source(rag);await index(rag,s)
    results=rag.search('alice','Квантовый qubits',[s['id']]);assert results['mode']=='lexical' and results['hits']
    h=results['hits'][0];assert h['version']==item['current_version']
    other=rag.library.import_stream('bob','other.md',io.BytesIO('Квантовый компьютер uses qubits. Alpha threshold is 42.'.encode()))
    shared=rag.register('bob',other['id']);assert shared['index_id']==s['index_id']
    with pytest.raises(LibraryError):rag.search('bob','qubits',[s['id']])
    with pytest.raises(LibraryError):rag.resolve('bob',s['id'],h['chunk_id'])
    newer=rag.library.import_stream('alice','notes.md',io.BytesIO(b'Alpha is now 100'),item=item['id'],expected=item['current_version'])
    assert rag.resolve('alice',s['id'],h['chunk_id'])['version']!=newer['current_version']
    rag.remove('alice',s['id']);assert not rag.search('alice','qubits',[])['hits']
    assert rag.resolve('alice',s['id'],h['chunk_id'])['excerpt']==h['excerpt']
    await index(rag,shared)
    with rag.db.connect() as c:
        assert c.execute('SELECT count(*) FROM rag_chunks').fetchone()[0]==c.execute('SELECT count(*) FROM rag_fts').fetchone()[0]

@pytest.mark.asyncio
async def test_cancel_retry_restart_and_lexical_survives_embedding_failure(rag):
    _,s=source(rag);rag.cancel('alice',s['id'])
    with pytest.raises(asyncio.CancelledError):await index(rag,s)
    rag.retry('alice',s['id']);await index(rag,s)
    assert rag.search('alice','threshold',[s['id']])['hits']
    rag.stage(s['index_id'],'extracting');await rag.start();await asyncio.sleep(.8);await rag.stop()
    state=rag.sources('alice')[0]['state'];assert state in {'pending','extracting','chunking','partially_ready','embedding','lexical_indexing'}

@pytest.mark.asyncio
async def test_phrase_context_and_citation_validation(rag):
    _,s=source(rag);await index(rag,s)
    result=rag.search('alice','Alpha threshold',[s['id']],phrase=True)
    assert result['hits']
    evidence=await rag.context(result,[{'role':'user','content':'question'}],1024,256,max_evidence=200)
    assert evidence['context_tokens']<=200
    val=rag.validate('Answer [E1, E999]',evidence)
    assert len(val['verified'])==1 and val['unsupported']==['E999']
    empty=await rag.context(result,[{'role':'user','content':'x'*10000}],512,256)
    assert not empty['hits']

def test_prototype_native_fallback_and_stable_chunks(monkeypatch):
    from backend.rag import lexical
    documents=['alpha alpha beta','beta gamma','Привет мир']
    native=scores(documents,'alpha Привет');monkeypatch.setattr(lexical,'native',lambda:None)
    assert scores(documents,'alpha Привет')==pytest.approx(native)
    segments=[{'text':'# Topic\n\n'+('Русский code.identifier = 42. '*200),'section':'Topic'}]
    first=chunk(segments,'index');assert first==chunk(segments,'index')
    assert len(first)>1 and all(c['metadata']['section']=='Topic' for c in first)
    assert chunk([{'text':'Short fact'}],'short')

@pytest.mark.parametrize('kind,data',[('flashcards',{'cards':[{'front':'What?','back':'42','citations':['E1']}]}),('quiz',{'questions':[{'question':'What?','options':['41','42'],'answer':1,'explanation':'Evidence','citations':['E1']}]})])
def test_structured_study_validation(kind,data):
    assert validate_study(kind,data,{'hits':[{}]})==data
    entry=data.get('cards',data.get('questions'))[0];entry['citations']=['E2']
    with pytest.raises(ValueError):validate_study(kind,data,{'hits':[{}]})

@pytest.mark.parametrize('extension', ['.pdf','.docx','.xlsx','.md','.cpp','.csv','.odt','.ods','.pptx'])
def test_real_extraction_metadata(tmp_path,extension):
    p=tmp_path/('fixture'+extension)
    if extension=='.pdf':
        from reportlab.pdfgen.canvas import Canvas
        c=Canvas(str(p));c.drawString(40,700,'Alpha threshold 42');c.showPage();c.save()
    elif extension=='.docx':
        from docx import Document
        d=Document();d.add_heading('Alpha',1);d.add_paragraph('Threshold 42');d.save(p)
    elif extension=='.xlsx':
        from openpyxl import Workbook
        d=Workbook();d.active.title='Physics';d.active.append(['Alpha',42]);d.save(p)
    elif extension in {'.odt','.ods','.pptx'}:
        import zipfile
        content={'odt':('<document><p>Alpha threshold 42</p></document>','content.xml'),'ods':('<document><table name="Physics"><table-row><table-cell><p>Alpha 42</p></table-cell></table-row></table></document>','content.xml'),'pptx':('<slide><p><t>Alpha threshold 42</t></p></slide>','ppt/slides/slide1.xml')}[extension[1:]]
        with zipfile.ZipFile(p,'w') as z:z.writestr(content[1],content[0])
    else:p.write_text('# Alpha\n\nПорог threshold = 42\n',encoding='utf-8')
    proc=subprocess.run([sys.executable,'-m','backend.rag.extract_worker',str(p),'text/plain',p.name],capture_output=True,timeout=20)
    result=json.loads(proc.stdout);assert result['status']=='success',result
    assert '42' in dumps(result['segments'])
    if extension=='.pdf':assert result['segments'][0]['page']==1
    if extension=='.xlsx':assert result['segments'][0]['sheet']=='Physics' and result['segments'][0]['cell_range']=='A1:B1'
    if extension=='.cpp':assert result['segments'][0]['line_start']==1


def test_notebook_api_memory_ownership_and_scopes(tmp_path):
    app,c,h,p=setup(tmp_path);s=app.state.hub
    n=c.post('/api/knowledge/notebooks',json={'name':'Physics'},headers=h);assert n.status_code==200,n.text
    nid=n.json()['id'];pasted=c.post(f'/api/knowledge/notebooks/{nid}/text',json={'name':'lecture','text':'Alpha is 42'},headers=h);assert pasted.status_code==200,pasted.text
    sid=pasted.json()['id']
    assert c.get('/api/knowledge/notebooks/'+nid).json()['sources'][0]['id']==sid
    assert c.put('/api/knowledge/scopes/work/'+p['id'],json={'enabled':True,'notebook':nid},headers=h).status_code==200
    assert c.post('/api/knowledge/work/'+p['id']+'/search',json={'query':'Alpha'},headers=h).status_code==200
    m=c.post('/api/memories',json={'content':'Use Python for Alpha projects'},headers=h).json()['memory']
    assert m['owner']=='rigel'
    from backend.context.memory import relevant
    assert relevant(s,'rigel','Alpha') and not relevant(s,'other','Alpha')
    s.db.add_memory('private Alice fact',owner='alice')
    assert 'private Alice' not in dumps(c.get('/api/memories').json())
    assert c.patch('/api/memories/'+str(m['id']),json={'content':'Alpha uses C++'},headers=h).status_code==200
    assert c.put('/api/memories/control/global',json={'enabled':False},headers=h).status_code==200
    assert not relevant(s,'rigel','Alpha')
    assert c.delete('/api/memories/'+str(m['id']),headers=h).status_code==200
    assert c.delete('/api/knowledge/notebooks/'+nid,params={'confirmation':'wrong'},headers=h).status_code==409
    assert c.delete('/api/knowledge/notebooks/'+nid,params={'confirmation':'Physics'},headers=h).status_code==200
    assert c.get('/api/knowledge/notebooks/'+nid).status_code==404
    c.close()

@pytest.mark.asyncio
async def test_token_limit_recovery_never_executes_incomplete_arguments(tmp_path):
    from tests.test_phase9c_work_agent import context,FakeContainer,ScriptedInference,tool
    from backend.work.agent import AutonomousWorkAgent
    from backend.inference.client import StreamChunk
    class Truncated(ScriptedInference):
        def __init__(self):self.client=self;self.calls=0
        async def stream_chat(self,payload,**kwargs):
            self.calls+=1
            if self.calls==1:
                yield StreamChunk(content='<rigel_tool>{"name":"run_command","arguments":{"command":"never',finish_reason='length')
            elif self.calls==2:
                assert 'Previous generation ended at the token limit' in str(payload['messages'])
                yield StreamChunk(content=tool('run_tests',{'command':'verify'}),finish_reason='stop')
            else:yield StreamChunk(content='Verified.',finish_reason='stop')
    ctx=context(tmp_path);rt=FakeContainer();await AutonomousWorkAgent(rt,Truncated())(ctx)
    assert rt.commands==['verify']
    assert any(e['event_type']=='generation_limit' for e in ctx.store.list_events(ctx.job_id))

@pytest.mark.asyncio
async def test_notebook_queue_preserves_work_lease_and_cancels_waiter(tmp_path):
    from backend.main import create_app
    from tests.conftest import write_synthetic_gguf
    from tests.mock_inference import MockInferenceState,start_mock_inference
    from backend.inference.resource_manager import ConsumerKind
    model=write_synthetic_gguf(tmp_path/'models'/'llama3.2-1b-uncensored.gguf',{'general.architecture':'llama','general.name':'Llama 3.2 1B','general.file_type':15,'tokenizer.chat_template':'{{ messages }}'})
    (tmp_path/'config.toml').write_text('[models]\ndirectories=["'+str(model.parent)+'"]\n')
    server,_,url=start_mock_inference(MockInferenceState());app=create_app(base_dir=tmp_path,config_path=tmp_path/'config.toml',external_inference_url=url);s=app.state.hub;rm=s.resource_manager
    try:
        entry=s.catalog.entries[0];work=await rm.acquire_lease(ConsumerKind.WORK,entry,owner_id='work')
        waiting=asyncio.create_task(rm.acquire_lease(ConsumerKind.NOTEBOOK,entry,owner_id='notebook'))
        await asyncio.sleep(.25);assert not waiting.done() and rm.active_lease.lease_id==work.lease_id
        waiting.cancel();await asyncio.gather(waiting,return_exceptions=True)
        assert rm.active_lease.lease_id==work.lease_id
        await rm.release_lease(work.lease_id,allow_grace=False)
        notebook=await rm.acquire_lease(ConsumerKind.NOTEBOOK,entry,owner_id='notebook')
        assert notebook.consumer==ConsumerKind.NOTEBOOK
        await rm.release_lease(notebook.lease_id,allow_grace=False)
    finally:await rm.shutdown();await s.inference.unload();server.shutdown()

def test_chat_explicit_retrieval_and_memory_evidence_persist(tmp_path):
    from backend.main import create_app
    from tests.conftest import write_synthetic_gguf
    from tests.mock_inference import MockInferenceState,start_mock_inference
    from fastapi.testclient import TestClient
    path=write_synthetic_gguf(tmp_path/'models'/'llama3.2-1b-uncensored.gguf',{'general.architecture':'llama','general.name':'Llama 3.2 1B','general.file_type':7})
    (tmp_path/'config.toml').write_text('[auth]\nenabled=false\n[models]\ndirectories=["'+str(path.parent)+'"]\n')
    mock=MockInferenceState();mock.next_chunks=[[{'content':'Alpha threshold is 42 [E1].'}]]
    server,_,url=start_mock_inference(mock)
    try:
        app=create_app(base_dir=tmp_path,config_path=tmp_path/'config.toml',external_inference_url=url);s=app.state.hub
        item=s.library.import_stream('rigel','alpha.md',io.BytesIO(b'Alpha threshold is 42.'));src=s.retrieval.register('rigel',item['id'])
        asyncio.run(index(s.retrieval,src))
        with TestClient(app) as c:
            cid=c.post('/api/conversations',json={'title':'Alpha'}).json()['conversation']['id']
            c.put('/api/knowledge/scopes/chat/'+str(cid),json={'enabled':True,'sources':[src['id']]})
            response=c.post('/api/chat/stream',json={'conversation_id':cid,'text':'What is the Alpha threshold?','model_id':path.name,'tools_mode':'off'})
            assert response.status_code==200,response.text
            events=[json.loads(line) for line in response.text.splitlines()]
            retrieved=[e for e in events if e['type']=='retrieval'];assert retrieved and retrieved[0]['hits']
            with s.db.connect() as db:
                rows=db.execute("SELECT orchestration_meta_json FROM messages WHERE role='assistant' AND conversation_id=?",(cid,)).fetchall()
            assert any('retrieval' in r[0] for r in rows)
    finally:server.shutdown()

@pytest.mark.asyncio
async def test_index_deletion_protects_evidence_and_shared_owners(rag):
    item,s=source(rag);await index(rag,s)
    other=rag.library.import_stream('bob','other.md',io.BytesIO('Квантовый компьютер uses qubits. Alpha threshold is 42.'.encode()))
    shared=rag.register('bob',other['id']);rag.remove('alice',s['id'])
    assert rag.delete_index('alice',s['id'])['physical_index_deleted'] is False
    assert rag.search('bob','qubits',[shared['id']])['hits']
    rag.remove('bob',shared['id']);assert rag.delete_index('bob',shared['id'])['physical_index_deleted']
    with rag.db.connect() as c:assert c.execute('SELECT count(*) FROM rag_chunks').fetchone()[0]==0


def test_api_cross_owner_notebooks_sources_and_memory(tmp_path):
    from backend.api.deps import require_auth
    app,c,h,p=setup(tmp_path);s=app.state.hub;n=s.notebook_service.create('rigel','Private')
    item=s.library.import_stream('rigel','private.txt',io.BytesIO(b'secret 42'));src=s.retrieval.register('rigel',item['id'],notebook=n['id'])
    m=s.db.add_memory('private preference',owner='rigel')
    app.dependency_overrides[require_auth]=lambda:{'username':'outsider'}
    try:
        assert c.get('/api/knowledge/notebooks').json()['notebooks']==[]
        assert c.get('/api/knowledge/notebooks/'+n['id']).status_code==404
        assert c.post('/api/knowledge/search',json={'query':'secret','sources':[src['id']]}).status_code==404
        assert c.get('/api/knowledge/citations/'+src['id']+'/unknown').status_code==404
        assert c.get('/api/memories').json()['memories']==[]
        assert c.patch('/api/memories/'+str(m['id']),json={'content':'overwrite'}).status_code==404
        assert c.delete('/api/memories/'+str(m['id'])).status_code==404
    finally:app.dependency_overrides.clear();c.close()

@pytest.mark.asyncio
async def test_optional_embedding_protocol_and_hybrid_ranks_synthetic_only(rag):
    import numpy as np
    class Synthetic:
        identity='synthetic-test-vectors';dimensions=2;max_tokens=512
        def encode(self,texts):
            return np.asarray([[1.,0.] if 'qubit' in t.casefold() else [0.,1.] for t in texts],dtype='<f4')
    rag.embedding=Synthetic();_,s=source(rag);await index(rag,s)
    results=rag.search('alice','qubits',[s['id']]);assert results['mode']=='hybrid'
    assert results['hits'][0]['semantic_score']==pytest.approx(1)
    rag.embedding.identity='incompatible-provider'
    fallback=rag.search('alice','qubits',[s['id']]);assert fallback['mode']=='lexical'


def test_saved_material_exports_and_library_pipeline(tmp_path):
    app,c,h,p=setup(tmp_path);s=app.state.hub;n=s.notebook_service.create('rigel','Outputs');oid='fixture_output'
    with s.db.connect(write=True) as db:db.execute('INSERT INTO notebook_outputs VALUES(?,?,?,?,?,?,?)',(oid,n['id'],'study_guide','Guide',dumps({'text':'Threshold is 42.'}),dumps({'hits':[]}),time.time()))
    base=f"/api/knowledge/notebooks/{n['id']}/outputs/{oid}"
    try:
        for fmt,signature in [('md',b'Threshold'),('pdf',b'%PDF'),('docx',b'PK'),('csv',b'text')]:
            response=c.get(base+'/export',params={'format':fmt});assert response.status_code==200,response.text
            assert response.content.startswith(signature)
        saved=c.post(base+'/library',json={'name':'guide.md'},headers=h);assert saved.status_code==200,saved.text
        item=saved.json();assert s.library.path(s.library.version('rigel',item['id'])['blob']).read_bytes().startswith(b'Threshold')
    finally:c.close()
