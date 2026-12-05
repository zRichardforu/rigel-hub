"""Authenticated versioned Library API; public payloads never contain host paths."""
import asyncio
import difflib
import hashlib
import os
from pathlib import Path
import tempfile
import time
import zipfile
import tarfile

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, Query
from fastapi.routing import APIRoute
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from backend.library.service import LibraryError, filename
from .deps import get_state, require_auth
from .work_access import owned_project

class LibraryRoute(APIRoute):
    def get_route_handler(self):
        handler=super().get_route_handler()
        async def wrapped(request):
            try:return await handler(request)
            except LibraryError:raise
            except (ValueError,zipfile.BadZipFile,tarfile.TarError):
                return JSONResponse({'detail':{'code':'invalid_file_operation'}},status_code=409)
            except OSError:
                return JSONResponse({'detail':{'code':'source_unavailable'}},status_code=404)
        return wrapped

router=APIRouter(prefix='/api/library',tags=['library'],route_class=LibraryRoute)


def lib(request):return get_state(request).library

def owner(session):return session['username']


class Folder(BaseModel):
    name:str
    parent:str|None=None


class Update(BaseModel):
    name:str|None=None
    parent:str|None=None
    favourite:bool|None=None
    tags:list[str]|None=None
    trashed:bool|None=None


class Reference(BaseModel):
    item:str
    version:str|None=None
    component:str=Field(max_length=80)
    source:str=Field(max_length=200)


class Selection(BaseModel):
    items:list[str]=Field(min_length=1,max_length=200)


@router.get('/items')
async def listing(request:Request,parent:str|None=None,q:str=Query('',max_length=200),trash:bool=False,favourite:bool=False,tag:str='',origin:str='',mime:str='',verification:str='',sort:str='modified',offset:int=0,limit:int=100,extension:str='',category:str='',created_after:float|None=None,created_before:float|None=None,kind:str='',session=Depends(require_auth)):
    return {'items':await asyncio.to_thread(lib(request).list,owner(session),parent=parent,q=q,trash=trash,favourite=favourite,tag=tag,origin=origin,mime=mime,verification=verification,sort=sort,offset=offset,limit=limit,extension=extension,category=category,created_after=created_after,created_before=created_before,kind=kind)}


@router.post('/folders')
async def folder(body:Folder,request:Request,session=Depends(require_auth)):
    return await asyncio.to_thread(lib(request).folder,owner(session),body.name,body.parent)


@router.post('/upload')
async def upload(request:Request,file:UploadFile=File(...),parent:str|None=Form(None),item:str|None=Form(None),expected:str|None=Form(None),session=Depends(require_auth)):
    l=lib(request);fd,p=tempfile.mkstemp(dir=l.root/'staging');h=hashlib.sha256();size=0
    try:
        with os.fdopen(fd,'wb') as f:
            while chunk:=await file.read(256*1024):
                size+=len(chunk)
                if size>l.max_file:raise LibraryError('file_too_large',413)
                h.update(chunk);await asyncio.to_thread(f.write,chunk)
            await asyncio.to_thread(f.flush);os.fsync(f.fileno())
        return await asyncio.to_thread(l.finalize,owner(session),file.filename or 'file',Path(p),h.hexdigest(),size,parent=parent,item=item,expected=expected)
    finally:
        Path(p).unlink(missing_ok=True);await file.close()


@router.get('/stats')
async def stats(request:Request,session=Depends(require_auth)):
    return await asyncio.to_thread(lib(request).stats,owner(session))


@router.get('/items/{item}')
async def metadata(item:str,request:Request,session=Depends(require_auth)):
    return lib(request).get(owner(session),item)


@router.patch('/items/{item}')
async def update(item:str,body:Update,request:Request,session=Depends(require_auth)):
    changes=body.model_dump(exclude_unset=True)
    if 'trashed' in changes:changes['trashed']=time.time() if changes['trashed'] else None
    if changes.get('name',True) is None or changes.get('tags',True) is None:raise LibraryError('invalid_metadata')
    return await asyncio.to_thread(lib(request).update,owner(session),item,changes)


@router.get('/items/{item}/versions')
async def versions(item:str,request:Request,session=Depends(require_auth)):
    return {'versions':lib(request).versions(owner(session),item)}


@router.get('/items/{item}/download')
async def download(item:str,request:Request,version:str|None=None,inline:bool=False,session=Depends(require_auth)):
    l=lib(request);v=l.version(owner(session),item,version)
    safe_inline=v['mime'] in ('application/pdf','image/png','image/jpeg','image/webp','image/gif','image/bmp','audio/mpeg','audio/wav','audio/ogg','video/mp4','video/webm')
    return FileResponse(l.path(v['blob']),filename=v['name'],media_type=v['mime'] if safe_inline else 'application/octet-stream',content_disposition_type='inline' if inline and safe_inline else 'attachment',headers={'X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'; sandbox",'Cache-Control':'private, no-store'})


@router.get('/items/{item}/preview')
async def preview(item:str,request:Request,version:str|None=None,session=Depends(require_auth)):
    return await get_state(request).library_previews.get(owner(session),item,version)


@router.post('/items/{item}/restore-version/{version}')
async def restore_version(item:str,version:str,request:Request,expected:str,session=Depends(require_auth)):
    l=lib(request);v=l.version(owner(session),item,version)
    def restore():
        with l.path(v['blob']).open('rb') as f:return l.import_stream(owner(session),v['name'],f,item=item,expected=expected)
    return await asyncio.to_thread(restore)


@router.get('/items/{item}/diff')
async def diff(item:str,request:Request,a:str,b:str,session=Depends(require_auth)):
    l=lib(request)
    def compare():
        versions=[l.version(owner(session),item,v) for v in (a,b)]
        if any(v['size']>1024*1024 for v in versions):raise LibraryError('diff_too_large')
        try:texts=[l.path(v['blob']).read_text().splitlines(True) for v in versions]
        except UnicodeError:raise LibraryError('diff_unsupported')
        return {'diff':''.join(difflib.unified_diff(*texts,fromfile=a,tofile=b))[:200000]}
    return await asyncio.to_thread(compare)


@router.post('/items/{item}/copy')
async def copy(item:str,body:Folder,request:Request,session=Depends(require_auth)):
    l=lib(request);v=l.version(owner(session),item)
    def perform():
        with l.path(v['blob']).open('rb') as f:return l.import_stream(owner(session),body.name,f,parent=body.parent,origin='imported_file')
    return await asyncio.to_thread(perform)


@router.delete('/items/{item}')
async def delete(item:str,request:Request,confirmation:str,session=Depends(require_auth)):
    await asyncio.to_thread(lib(request).delete,owner(session),item,confirmation)
    return {'deleted':True}


@router.post('/references')
async def reference(body:Reference,request:Request,session=Depends(require_auth)):
    return await asyncio.to_thread(lib(request).reference,owner(session),body.item,body.version,body.component,body.source)


@router.get('/references/{ref}')
async def resolve(ref:str,request:Request,session=Depends(require_auth)):
    return lib(request).resolve(owner(session),ref)


@router.get('/references/{ref}/download')
async def resolve_download(ref:str,request:Request,session=Depends(require_auth)):
    l=lib(request);r=l.resolve(owner(session),ref)
    return FileResponse(l.path(r['blob']),filename=r['metadata'].get('filename','source-'+r['version']),media_type='application/octet-stream',headers={'X-Content-Type-Options':'nosniff'})


@router.post('/download-zip')
async def download_zip(body:Selection,request:Request,session=Depends(require_auth)):
    l=lib(request)
    def build():
        entries={};total=0
        def visit(item,prefix='',ancestors=None):
            nonlocal total
            i=l.get(owner(session),item);name=prefix+i['name']
            if name in entries:raise LibraryError('archive_name_collision',409)
            if i['kind']=='folder':
                entries[name+'/']=None
                offset=0
                while True:
                    children=l.list(owner(session),parent=item,offset=offset,limit=200)
                    for child in children:visit(child['id'],name+'/')
                    if len(children)<200:break
                    offset+=200
            else:
                v=l.version(owner(session),item);total+=v['size'];entries[name]=v
            if len(entries)>10000 or total>l.max_total:raise LibraryError('archive_limit',413)
        for i in dict.fromkeys(body.items):visit(i)
        fd,p=tempfile.mkstemp(suffix='.zip',dir=l.root/'staging');os.close(fd)
        try:
            with zipfile.ZipFile(p,'w',compression=zipfile.ZIP_STORED) as z:
                for name,v in entries.items():
                    if v:z.write(l.path(v['blob']),name)
                    else:z.writestr(name,b'')
            return p
        except BaseException:Path(p).unlink(missing_ok=True);raise
    p=await asyncio.to_thread(build)
    return FileResponse(p,filename='library.zip',media_type='application/zip',background=BackgroundTask(Path(p).unlink,missing_ok=True))


@router.post('/gc')
async def gc(request:Request,dry_run:bool=True,session=Depends(require_auth)):
    if owner(session)!=get_state(request).cfg.auth.username:raise LibraryError('administrator_required',403)
    return await asyncio.to_thread(lib(request).gc,dry_run=dry_run)

class ChatAttach(BaseModel):
    item:str
    version:str|None=None
    conversation_id:int


@router.post('/chat/attach')
async def chat_attach(body:ChatAttach,request:Request,session=Depends(require_auth)):
    s=get_state(request);l=s.library;who=owner(session)
    # Legacy Chat is a single configured-user domain; never share its global IDs across users.
    if who!=s.cfg.auth.username or not s.db.get_conversation(body.conversation_id):raise LibraryError('conversation_not_found',404)
    v=l.version(who,body.item,body.version)
    if v['size']>s.cfg.server.max_upload_bytes:raise LibraryError('chat_attachment_limit',413)
    preview=await s.library_previews.get(who,body.item,v['id'])
    kind='image' if preview['kind']=='image' else 'document'
    ref=l.reference(who,body.item,v['id'],'chat',str(body.conversation_id),{'filename':v['name']})
    meta={'library_reference':ref['id'],'library_item':body.item,'library_version':v['id']}
    aid=s.db.add_attachment(conversation_id=body.conversation_id,message_id=None,kind=kind,filename=v['name'],mime_type=v['mime'],byte_size=v['size'],sha256=v['blob'],storage_path=str(l.path(v['blob'])),extracted_text=preview.get('text','')[:32000],meta=meta)
    if kind=='document':
        from backend.context.documents import chunk_text
        s.db.add_document_chunks(aid,body.conversation_id,chunk_text(preview.get('text','')))
    return {'attachment':{'id':aid,'kind':kind,'filename':v['name'],'mime_type':v['mime'],'byte_size':v['size'],'meta':meta,'url':f'/api/attachments/{aid}'}}


class WorkImport(BaseModel):
    project_id:str
    item:str
    version:str|None=None
    path:str|None=None
    archive:bool=False
    job_id:str|None=None


@router.post('/work/import')
async def work_import(body:WorkImport,request:Request,session=Depends(require_auth)):
    s=get_state(request);p=owned_project(s,body.project_id,session);l=s.library;v=l.version(owner(session),body.item,body.version);ws=s.work_runtime.workspaces
    if body.job_id:
        from .work_access import owned_job
        job=owned_job(s,body.job_id,session)
        if job['project_id']!=p['id']:raise LibraryError('source_project_mismatch',409)
        if job['status'] in ('failed','cancelled','interrupted','paused') and job['state'].get('pending_operation'):raise LibraryError('ambiguous_work_operation',409)
    if v['size']>ws.max_file:raise LibraryError('work_import_limit',413)
    async with s.work_runtime.operation_lock(p['id']):
        raw=await asyncio.to_thread(l.path(v['blob']).read_bytes)
        if body.archive:
            await asyncio.to_thread(ws.import_archive,p,raw,v['name'])
        else:
            await asyncio.to_thread(ws.write,p,body.path or v['name'],raw,expected='',actor='library_import')
    ref=l.reference(owner(session),body.item,v['id'],'work',p['id'],{'filename':body.path or v['name']})
    continuation_id=None
    if body.job_id:
        from .work_access import owned_job
        import json
        job=owned_job(s,body.job_id,session)
        if job['project_id']!=p['id']:raise LibraryError('source_project_mismatch',409)
        with s.db.connect(write=True) as c:
            row=c.execute('SELECT attachments_json FROM work_jobs WHERE id=?',(body.job_id,)).fetchone()
            attachments=json.loads(row[0]);attachments.append(ref|{'filename':v['name']})
            c.execute('UPDATE work_jobs SET attachments_json=? WHERE id=?',(json.dumps(attachments),body.job_id))
        event=s.work_manager.append_followup(body.job_id,'Selected Library file is now available in the workspace: '+(body.path or v['name']))
        continuation_id=event['payload'].get('continuation_job_id')
    return {'reference':ref,'independent_copy':True,'continuation_job_id':continuation_id}


class SaveSource(BaseModel):
    component:str
    source:str
    name:str|None=None
    parent:str|None=None
    path:str|None=None


@router.post('/save')
async def save(body:SaveSource,request:Request,session=Depends(require_auth)):
    s=get_state(request);l=s.library;who=owner(session)
    verification='unverified'
    if body.component in ('chat_artifact','chat_attachment'):
        if who!=s.cfg.auth.username:raise LibraryError('source_not_found',404)
        try:source_id=int(body.source)
        except ValueError:raise LibraryError('source_not_found',404)
        row=s.db.get_artifact(source_id) if body.component=='chat_artifact' else s.db.get_attachment(source_id)
        root=s.paths['artifacts_dir'] if body.component=='chat_artifact' else s.paths['uploads_dir']
        if not row:raise LibraryError('source_not_found',404)
        path=Path(row['storage_path'])
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():raise LibraryError('source_not_found',404)
        name=body.name or row['filename'];expected=row['sha256']
        origin='chat_generated_artifact' if body.component=='chat_artifact' else 'chat_attachment'
    elif body.component=='work_artifact':
        row=s.work_store.get_work_artifact(body.source)
        if not row:raise LibraryError('source_not_found',404)
        owned_project(s,row['project_id'],session)
        path=Path(row['storage_path'])
        if path.is_symlink() or not path.resolve().is_relative_to(s.work_store.work_artifacts_root.resolve()):raise LibraryError('source_not_found',404)
        name=body.name or row['filename'];expected=row['sha256'];origin='work_project_export' if not row.get('rel_path') and row['mime_type']=='application/zip' else 'work_generated_artifact'
    elif body.component in ('work_file','work_export'):
        p=owned_project(s,body.source,session);ws=s.work_runtime.workspaces
        async with s.work_runtime.operation_lock(p['id']):
            if body.component=='work_file':
                import io
                raw=await asyncio.to_thread(ws.read,p,body.path or '')
                item=await asyncio.to_thread(l.import_stream,who,body.name or Path(body.path).name,io.BytesIO(raw),parent=body.parent,origin='work_generated_artifact')
                l.reference(who,item['id'],item['current_version'],'work',p['id'],{'path':body.path})
                return item
            row=await asyncio.to_thread(ws.export,p)
        path=Path(row['storage_path']);name=body.name or row['filename'];expected=row['sha256'];origin='work_project_export'
    else:raise LibraryError('unsupported_source')
    def perform():
        with l.lock:
            with l.db.connect() as c:
                registered=c.execute('SELECT item FROM library_imports WHERE owner=? AND component=? AND source=?',(who,body.component,body.source)).fetchone()
            if registered:
                try:return l.get(who,registered['item'])
                except LibraryError:raise LibraryError('saved_source_in_trash_or_deleted',409)
        with path.open('rb') as f:
            staged,h,n=l.stage(f)
        if h!=expected:
            staged.unlink(missing_ok=True);raise LibraryError('source_integrity_error',409)
        item=l.finalize(who,name,staged,h,n,parent=body.parent,origin=origin,verification=verification)
        l.reference(who,item['id'],item['current_version'],body.component,body.source)
        with l.transaction() as c:c.execute('INSERT OR IGNORE INTO library_imports VALUES(?,?,?,?,?,?)',(who,body.component,body.source,item['id'],h,time.time()))
        return item
    return await asyncio.to_thread(perform)


@router.delete('/items/{item}/versions/{version}')
async def delete_version(item:str,version:str,request:Request,confirmation:str,session=Depends(require_auth)):
    l=lib(request)
    with l.transaction() as c:
        i=l.get(owner(session),item,c)
        if confirmation!=version or version==i['current_version']:raise LibraryError('version_deletion_not_allowed',409)
        if c.execute('SELECT 1 FROM library_references WHERE version=?',(version,)).fetchone():raise LibraryError('version_is_referenced',409)
        c.execute('DELETE FROM library_versions WHERE item=? AND id=?',(item,version))
    return {'deleted':True}

@router.post('/migration/register')
async def register_legacy_source(body:SaveSource,request:Request,dry_run:bool=True,session=Depends(require_auth)):
    from backend.library.migration import register_legacy
    s=get_state(request)
    if owner(session)!=s.cfg.auth.username:raise LibraryError('administrator_required',403)
    if body.component not in ('chat_attachment','chat_artifact'):raise LibraryError('unsupported_source')
    try:aid=int(body.source)
    except ValueError:raise LibraryError('source_not_found',404)
    row=s.db.get_attachment(aid) if body.component=='chat_attachment' else s.db.get_artifact(aid)
    if not row:raise LibraryError('source_not_found',404)
    root=s.paths['uploads_dir'] if body.component=='chat_attachment' else s.paths['artifacts_dir']
    return await asyncio.to_thread(register_legacy,s.library,owner(session),body.component,body.source,row['storage_path'],row['filename'],root,dry_run=dry_run,expected_hash=row['sha256'])


@router.get('/preferences')
async def preferences(request:Request,session=Depends(require_auth)):
    return {'auto_save_chat_artifacts':get_state(request).db.get_preferences().get('library_auto_save:'+owner(session),False)}


class Preferences(BaseModel):
    auto_save_chat_artifacts:bool


@router.put('/preferences')
async def set_preferences(body:Preferences,request:Request,session=Depends(require_auth)):
    get_state(request).db.set_preference('library_auto_save:'+owner(session),body.auto_save_chat_artifacts)
    return body

@router.get('/items/{item}/source')
async def source_descriptor(item:str,request:Request,version:str|None=None,session=Depends(require_auth)):
    s=get_state(request);v=s.library.version(owner(session),item,version)
    extracted=await s.library_previews.get(owner(session),item,v['id'])
    return {'schema_version':1,'item':item,'version':v['id'],'blob':v['blob'],'mime':v['mime'],'filename':v['name'],
        'extraction_config':'preview-v1-20mb-100k','text':extracted.get('text',''),'sections':extracted.get('sections',[]),
        'index_key':v['blob']+':preview-v1-20mb-100k:'+v['mime']+':'+Path(v['name']).suffix.lower(),'authorization':'owner_required_on_every_resolution',
        'citation_fields':['item','version','blob','page','section','chunk_id'],'extraction_kind':extracted['kind']}


@router.get('/capabilities')
async def library_capabilities(request:Request,session=Depends(require_auth)):
    cfg=get_state(request).cfg.library
    return {'schema_version':1,'max_file_bytes':cfg.max_file_bytes,'max_batch_bytes':cfg.max_batch_bytes,'max_total_bytes':cfg.max_total_bytes,
        'preview_input_bytes':20*1024**2,'extraction_workers':2,'auto_save_default':False,'collision_policy':'reject',
        'origins':['user_upload','chat_attachment','chat_generated_artifact','work_generated_artifact','work_project_export','imported_file','notebook_artifact','whiteboard_artifact','generated_image']}
