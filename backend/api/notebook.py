"""Owner-scoped Notebook and shared retrieval API."""
import asyncio
import io
import json
import time
from typing import Literal
from fastapi import APIRouter, Depends, Request, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from backend.library.service import LibraryError
from backend.rag.service import dumps
from .deps import get_state, require_auth
from .work_access import owned_project

router=APIRouter(prefix='/api/knowledge',tags=['notebook','retrieval'])
class Notebook(BaseModel):
    name:str=Field(min_length=1,max_length=120)
    description:str=Field(default='',max_length=2000)
class Source(BaseModel):
    item:str
    version:str|None=None
    notebook:str|None=None
    size:int=Field(default=384,ge=64,le=1024)
    overlap:int=Field(default=48,ge=0,le=341)
class Paste(BaseModel):
    name:str=Field(min_length=1,max_length=120)
    text:str=Field(min_length=1,max_length=1000000)
class Search(BaseModel):
    query:str=Field(min_length=1,max_length=2000)
    sources:list[str]|None=Field(default=None,max_length=100)
    notebook:str|None=None
    mode:Literal['lexical','semantic','hybrid']='hybrid'
    top_k:int=Field(default=6,ge=1,le=20)
    candidates:int=Field(default=60,ge=1,le=200)
    lexical_weight:float=Field(default=1,ge=0,le=10,allow_inf_nan=False)
    semantic_weight:float=Field(default=1,ge=0,le=10,allow_inf_nan=False)
    minimum:float=Field(default=0,ge=0,le=1,allow_inf_nan=False)
    phrase:bool=False
    adjacent:int=Field(default=0,ge=0,le=1)
class Generate(BaseModel):
    question:str=Field(min_length=1,max_length=4000)
    model_id:str
    kind:Literal['chat','study_guide','detailed_summary','brief_summary','glossary','outline','comparison','timeline','questions','qa','flashcards','quiz']='chat'
    sources:list[str]|None=Field(default=None,max_length=100)
    general_knowledge:bool=False
class Scope(BaseModel):
    sources:list[str]=Field(default_factory=list,max_length=100)
    notebook:str|None=None
    enabled:bool=False
    memory_enabled:bool=True
    excluded_memories:list[int]=Field(default_factory=list,max_length=1000)

def target(s,owner,component,identifier):
    if component=='chat':
        try:cid=int(identifier)
        except ValueError:raise LibraryError('conversation_not_found',404)
        if owner!=s.cfg.auth.username or not s.db.get_conversation(cid):raise LibraryError('conversation_not_found',404)
    elif component=='work':owned_project(s,identifier,{'username':owner})
    else:raise LibraryError('invalid_component')

@router.get('/notebooks')
async def listing(request:Request,session=Depends(require_auth)):
    return {'notebooks':get_state(request).notebook_service.list(session['username'])}
@router.post('/notebooks')
async def create(body:Notebook,request:Request,session=Depends(require_auth)):
    return get_state(request).notebook_service.create(session['username'],body.name,body.description)
@router.get('/notebooks/{nid}')
async def details(nid:str,request:Request,session=Depends(require_auth)):
    return get_state(request).notebook_service.details(session['username'],nid)
@router.patch('/notebooks/{nid}')
async def update(nid:str,body:Notebook,request:Request,session=Depends(require_auth)):
    s=get_state(request);s.retrieval.notebook(session['username'],nid)
    with s.db.connect(write=True) as c:c.execute('UPDATE notebooks SET name=?,description=?,modified=? WHERE id=?',(body.name,body.description,time.time(),nid))
    return s.retrieval.notebook(session['username'],nid)
@router.delete('/notebooks/{nid}')
async def delete(nid:str,request:Request,confirmation:str,session=Depends(require_auth)):
    get_state(request).notebook_service.delete(session['username'],nid,confirmation);return {'deleted':True}
@router.post('/notebooks/{nid}/duplicate')
async def duplicate(nid:str,request:Request,session=Depends(require_auth)):
    s=get_state(request);owner=session['username'];old=s.retrieval.notebook(owner,nid)
    new=s.notebook_service.create(owner,old['name']+' copy',old['description'])
    for src in s.retrieval.sources(owner,nid):
        ref=s.library.resolve(owner,src['reference']);s.retrieval.register(owner,ref['item'],ref['version'],new['id'],src['config'])
    return new
@router.post('/notebooks/{nid}/text')
async def paste(nid:str,body:Paste,request:Request,session=Depends(require_auth)):
    s=get_state(request);owner=session['username'];s.retrieval.notebook(owner,nid)
    item=await asyncio.to_thread(s.library.import_stream,owner,body.name if body.name.endswith('.txt') else body.name+'.txt',io.BytesIO(body.text.encode()),origin='imported_file')
    return s.retrieval.register(owner,item['id'],item['current_version'],nid)
@router.post('/sources')
async def register(body:Source,request:Request,session=Depends(require_auth)):
    return await asyncio.to_thread(get_state(request).retrieval.register,session['username'],body.item,body.version,body.notebook,{'size':body.size,'overlap':body.overlap})
@router.get('/sources')
async def sources(request:Request,notebook:str|None=None,session=Depends(require_auth)):
    s=get_state(request)
    if notebook:s.retrieval.notebook(session['username'],notebook)
    return {'sources':s.retrieval.sources(session['username'],notebook)}
@router.delete('/sources/{sid}')
async def remove(sid:str,request:Request,session=Depends(require_auth)):
    get_state(request).retrieval.remove(session['username'],sid);return {'removed':True}
@router.post('/sources/{sid}/{action}')
async def source_action(sid:str,action:Literal['retry','cancel'],request:Request,session=Depends(require_auth)):
    getattr(get_state(request).retrieval,action)(session['username'],sid);return {'ok':True}
@router.post('/search')
async def search(body:Search,request:Request,session=Depends(require_auth)):
    parameters=body.model_dump();parameters['source_ids']=parameters.pop('sources')
    return await asyncio.to_thread(get_state(request).retrieval.search,session['username'],**parameters)
@router.get('/citations/{sid}/{cid}')
async def citation(sid:str,cid:str,request:Request,session=Depends(require_auth)):
    return get_state(request).retrieval.resolve(session['username'],sid,cid)
@router.post('/notebooks/{nid}/generate')
async def generate(nid:str,body:Generate,request:Request,session=Depends(require_auth)):
    return get_state(request).notebook_service.enqueue(session['username'],nid,body.model_dump())
@router.get('/jobs/{jid}')
async def job(jid:str,request:Request,session=Depends(require_auth)):
    return get_state(request).notebook_service.job(session['username'],jid)
@router.post('/jobs/{jid}/cancel')
async def cancel(jid:str,request:Request,session=Depends(require_auth)):
    get_state(request).notebook_service.cancel(session['username'],jid);return {'ok':True}
@router.get('/notebooks/{nid}/outputs/{oid}/export')
async def export(nid:str,oid:str,request:Request,format:Literal['md','pdf','docx','csv']='md',session=Depends(require_auth)):
    s=get_state(request);s.retrieval.notebook(session['username'],nid)
    with s.db.connect() as c:r=c.execute('SELECT * FROM notebook_outputs WHERE id=? AND notebook=?',(oid,nid)).fetchone()
    if not r:raise LibraryError('output_not_found',404)
    data=json.loads(r['data']);evidence=json.loads(r['evidence'])
    text=data.get('text',json.dumps(data,ensure_ascii=False,indent=2))+'\n\nSources:\n'
    for i,h in enumerate(evidence['hits']):text+=f"\n[E{i+1}] {h['filename']} version {h['version']} chunk {h['chunk_id']}\n{h['excerpt']}\n"
    if format=='csv':
        import csv
        out=io.StringIO();writer=csv.writer(out)
        entries=data.get('cards',data.get('questions',[{'text':data.get('text','')}]))
        keys=list(entries[0]);writer.writerow(keys)
        for entry in entries:writer.writerow([str(entry.get(k,'')) if not str(entry.get(k,'')).startswith(('=','+','-','@')) else "'"+str(entry.get(k,'')) for k in keys])
        text=out.getvalue()
    if format in {'pdf','docx'}:
        from backend.files.formats import generate_file
        raw,mime=await asyncio.to_thread(generate_file,'notebook-output.'+format,text)
    else:raw=text.encode();mime='text/markdown' if format=='md' else 'text/csv'
    return Response(raw,media_type=mime,headers={'Content-Disposition':'attachment; filename="notebook-output.'+format+'"'})
@router.get('/scopes/{component}/{identifier}')
async def scope(component:str,identifier:str,request:Request,session=Depends(require_auth)):
    s=get_state(request);target(s,session['username'],component,identifier)
    return s.retrieval.scope(session['username'],component,identifier)
@router.put('/scopes/{component}/{identifier}')
async def set_scope(component:str,identifier:str,body:Scope,request:Request,session=Depends(require_auth)):
    s=get_state(request);target(s,session['username'],component,identifier)
    return s.retrieval.set_scope(session['username'],component,identifier,body.model_dump())
@router.post('/work/{project}/search')
async def work_search(project:str,body:Search,request:Request,session=Depends(require_auth)):
    s=get_state(request);owner=session['username'];target(s,owner,'work',project);scope=s.retrieval.scope(owner,'work',project)
    if not scope['enabled']:raise LibraryError('retrieval_disabled',409)
    return await asyncio.to_thread(s.retrieval.search,owner,body.query,scope['sources'] or None,scope['notebook'],top_k=body.top_k)

class FolderSources(BaseModel):
    item:str
    notebook:str

@router.post('/folders')
async def folder_sources(body:FolderSources,request:Request,session=Depends(require_auth)):
    s=get_state(request);owner=session['username'];s.retrieval.notebook(owner,body.notebook)
    selected=[];visited=set()
    def visit(identifier):
        if identifier in visited or len(visited)>500:raise LibraryError('folder_source_limit',413)
        visited.add(identifier);item=s.library.get(owner,identifier)
        if item['kind']=='file':selected.append(item);return
        offset=0
        while True:
            children=s.library.list(owner,parent=identifier,offset=offset,limit=200)
            for child in children:visit(child['id'])
            if len(children)<200:break
            offset+=200
    await asyncio.to_thread(visit,body.item)
    if len(selected)>100:raise LibraryError('folder_source_limit',413)
    return {'sources':[s.retrieval.register(owner,item['id'],item['current_version'],body.notebook) for item in selected]}

class RetrievalSettings(BaseModel):
    mode:Literal['lexical','hybrid','semantic']='hybrid'
    top_k:int=Field(default=6,ge=1,le=20)
    adjacent:int=Field(default=0,ge=0,le=1)
    max_evidence:int=Field(default=2400,ge=128,le=8000)

@router.put('/notebooks/{nid}/settings')
async def settings(nid:str,body:RetrievalSettings,request:Request,session=Depends(require_auth)):
    s=get_state(request);s.retrieval.notebook(session['username'],nid)
    with s.db.connect(write=True) as c:c.execute('UPDATE notebooks SET config=?,modified=? WHERE id=?',(dumps(body.model_dump()),time.time(),nid))
    return body

@router.delete('/sources/{sid}/index')
async def delete_index(sid:str,request:Request,confirmation:str,session=Depends(require_auth)):
    if sid!=confirmation:raise LibraryError('confirmation_required',409)
    return await asyncio.to_thread(get_state(request).retrieval.delete_index,session['username'],sid)

class SaveOutput(BaseModel):
    name:str=Field(min_length=1,max_length=120)

@router.post('/notebooks/{nid}/outputs/{oid}/library')
async def save_output(nid:str,oid:str,body:SaveOutput,request:Request,session=Depends(require_auth)):
    s=get_state(request);s.retrieval.notebook(session['username'],nid)
    with s.db.connect() as c:r=c.execute('SELECT * FROM notebook_outputs WHERE id=? AND notebook=?',(oid,nid)).fetchone()
    if not r:raise LibraryError('output_not_found',404)
    data=json.loads(r['data']);text=data.get('text',json.dumps(data,ensure_ascii=False,indent=2))+'\n\nEvidence:\n'+r['evidence']
    return await asyncio.to_thread(s.library.import_stream,session['username'],body.name if body.name.endswith('.md') else body.name+'.md',io.BytesIO(text.encode()),origin='notebook_artifact')
