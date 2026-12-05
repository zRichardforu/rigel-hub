"""Authenticated persistent project files, imports, exports and restore APIs."""
import asyncio
import difflib
import hashlib
import shutil
import zipfile
import tarfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.routing import APIRoute
from fastapi.responses import Response, JSONResponse
from pydantic import BaseModel, Field

from .deps import get_state, require_auth
from .work_access import owned_project, owned_job, checkpoint_summary
from backend.work.workspaces import FileConflict


class ProjectRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def wrapped(request):
            try:
                return await handler(request)
            except FileConflict as exc:
                return JSONResponse({'detail': str(exc)}, status_code=409)
            except FileNotFoundError:
                return JSONResponse({'detail': 'File not found'}, status_code=404)
            except (ValueError, OSError, zipfile.BadZipFile, tarfile.TarError, EOFError, NotImplementedError) as exc:
                return JSONResponse({'detail': str(exc)}, status_code=400)
        return wrapped


router = APIRouter(prefix='/api/work', tags=['work_projects'], route_class=ProjectRoute)


class FileWrite(BaseModel):
    path: str
    content: str = Field(max_length=2_000_000)
    expected_sha256: str


class FileMove(BaseModel):
    path: str
    destination: str
    expected_sha256: str


class Confirmation(BaseModel):
    confirm: str


class CheckpointRequest(BaseModel):
    label: str = Field(default='Manual checkpoint', max_length=200)


def idle(state, project_id):
    active = [j for j in state.work_store.list_jobs(project_id=project_id, limit=500)
              if j['status'] not in ('paused', 'interrupted', 'completed', 'failed', 'cancelled')]
    if active:
        raise HTTPException(409, 'Pause or cancel the project job first')


@router.get('/projects/{project_id}')
async def inspect_project(project_id: str, request: Request, session=Depends(require_auth)):
    s = get_state(request)
    project = owned_project(s, project_id, session)
    s.work_store.update_project(project_id, touch_opened=True)
    return {'project': project, 'checkpoints': [checkpoint_summary(c) for c in s.work_store.list_checkpoints(project_id=project_id)],
            'artifacts': s.work_store.list_work_artifacts(project_id=project_id)}


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    development_profile: str | None = None


@router.patch('/projects/{project_id}')
async def update_project(project_id: str, body: ProjectUpdate, request: Request, session=Depends(require_auth)):
    s = get_state(request); project=owned_project(s, project_id, session)
    meta=None
    if body.development_profile is not None:
        from backend.work.development import PROFILES,image_for
        if body.development_profile not in PROFILES:raise HTTPException(422,'Unknown development profile')
        idle(s,project_id)
        meta=dict(project.get('meta') or {});meta['development_profile']=body.development_profile
        if not await asyncio.to_thread(s.work_runtime.image_exists,image_for(s.cfg,project|{'meta':meta})):raise HTTPException(409,'Provision this profile before selecting it')
        await s.work_runtime.stop_project_container(project_id)
    return {'project': s.work_store.update_project(project_id, name=body.name, description=body.description,meta=meta)}


@router.get('/projects/{project_id}/files')
async def list_files(project_id: str, request: Request, query: str = '', session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session)
    files = await asyncio.to_thread(s.work_runtime.workspaces.files, project)
    return {'files': [f for f in files if query.lower() in f['path'].lower()]}


@router.get('/projects/{project_id}/file')
async def read_file(project_id: str, request: Request, path: str, download: bool = False, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session)
    raw = await asyncio.to_thread(s.work_runtime.workspaces.read, project, path)
    digest = hashlib.sha256(raw).hexdigest()
    if download:
        from urllib.parse import quote
        return Response(raw, media_type='application/octet-stream', headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(Path(path).name), 'X-Content-Type-Options': 'nosniff'})
    if len(raw) > 2_000_000:
        raise HTTPException(413, 'File too large for the editor; download it instead')
    return {'path': path, 'content': raw.decode('utf-8'), 'sha256': digest}


@router.put('/projects/{project_id}/file')
async def write_file(project_id: str, body: FileWrite, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session)
    service = s.work_runtime.workspaces
    async with s.work_runtime.operation_lock(project_id):
        result = await asyncio.to_thread(service.write, project, body.path, body.content.encode(), expected=body.expected_sha256, actor='user')
        ck = await asyncio.to_thread(service.snapshot, project, label='User edit: ' + body.path, actor='user', trigger='user_edit')
    return {'file': result, 'checkpoint': checkpoint_summary(ck)}


@router.post('/projects/{project_id}/file/move')
async def move_file(project_id: str, body: FileMove, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session); service = s.work_runtime.workspaces
    async with s.work_runtime.operation_lock(project_id):
        raw = await asyncio.to_thread(service.read, project, body.path)
        if hashlib.sha256(raw).hexdigest() != body.expected_sha256:
            raise FileConflict('Source changed')
        await asyncio.to_thread(service.write, project, body.destination, raw, expected='', actor='user')
        with service.parent(project, body.path) as (fd, name):
            import os
            os.unlink(name, dir_fd=fd)
        ck = await asyncio.to_thread(service.snapshot, project, label='User move', actor='user', trigger='user_move')
    return {'checkpoint': checkpoint_summary(ck)}


@router.delete('/projects/{project_id}/file')
async def delete_file(project_id: str, request: Request, path: str, expected_sha256: str, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session); service = s.work_runtime.workspaces
    async with s.work_runtime.operation_lock(project_id):
        raw = await asyncio.to_thread(service.read, project, path)
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise FileConflict('File changed')
        with service.parent(project, path) as (fd, name):
            import os
            os.unlink(name, dir_fd=fd)
        ck = await asyncio.to_thread(service.snapshot, project, label='User delete: ' + path, actor='user', trigger='user_delete')
    return {'checkpoint': checkpoint_summary(ck)}


@router.post('/projects/{project_id}/file/diff')
async def preview_diff(project_id: str, body: FileWrite, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session)
    try:
        original = (await asyncio.to_thread(s.work_runtime.workspaces.read, project, body.path)).decode()
    except FileNotFoundError:
        original = ''
    return {'diff': ''.join(difflib.unified_diff(original.splitlines(True), body.content.splitlines(True), fromfile=body.path, tofile='unsaved/' + body.path))}


@router.post('/projects/import')
async def import_project(request: Request, session=Depends(require_auth)):
    s = get_state(request); service = s.work_runtime.workspaces
    form = await request.form()
    project = s.work_store.create_project(str(form.get('name') or 'Imported project'), meta={'owner': session['username']})
    total = 0
    try:
        uploads = form.getlist('files')
        if not uploads or len(uploads) > service.max_files:
            raise ValueError('Provide a bounded set of files')
        contents = []
        for upload in uploads:
            if not hasattr(upload, 'read'):
                raise ValueError('Invalid upload')
            raw = await upload.read(s.cfg.server.max_upload_bytes + 1)
            total += len(raw)
            if total > s.cfg.server.max_upload_bytes:
                raise ValueError('Upload size budget exceeded')
            contents.append((upload.filename, raw))
        if len(contents) == 1 and contents[0][0].lower().endswith(('.zip', '.tar.gz', '.tgz')):
            await asyncio.to_thread(service.import_archive, project, contents[0][1], contents[0][0])
        else:
            paths = [name for name, _ in contents]
            if len(set(paths)) != len(paths):
                raise ValueError('Duplicate upload paths')
            for name, raw in contents:
                await asyncio.to_thread(service.write, project, name, raw, expected='', actor='user_import')
        await asyncio.to_thread(service.snapshot, project, label='Imported project', actor='user', trigger='import')
        return {'project': s.work_store.get_project(project['id'])}
    except BaseException:
        s.work_store.delete_project(project['id'])
        shutil.rmtree(service.root(project), ignore_errors=True)
        raise


@router.post('/projects/{project_id}/upload')
async def upload_files(project_id: str, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session); service = s.work_runtime.workspaces
    form = await request.form(); contents = []; total = 0
    for upload in form.getlist('files'):
        service.parts(upload.filename)
        raw = await upload.read(s.cfg.server.max_upload_bytes + 1); total += len(raw)
        if total > s.cfg.server.max_upload_bytes:
            raise ValueError('Upload size budget exceeded')
        contents.append((upload.filename, raw))
    async with s.work_runtime.operation_lock(project_id):
        existing = {f['path'] for f in service.files(project)}
        paths = [name for name, _ in contents]
        if len(set(paths)) != len(paths) or existing.intersection(paths):
            raise FileConflict('Upload would overwrite a file')
        for name, raw in contents:
            await asyncio.to_thread(service.write, project, name, raw, expected='', actor='user_import')
        ck = await asyncio.to_thread(service.snapshot, project, label='Uploaded files', actor='user', trigger='upload')
    return {'checkpoint': checkpoint_summary(ck)}


@router.post('/projects/{project_id}/export')
async def export_project(project_id: str, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session)
    async with s.work_runtime.operation_lock(project_id):
        artifact = await asyncio.to_thread(s.work_runtime.workspaces.export, project)
    return {'artifact': artifact}


@router.post('/projects/{project_id}/duplicate')
async def duplicate_project(project_id: str, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session); service = s.work_runtime.workspaces
    async with s.work_runtime.operation_lock(project_id):
        ck = await asyncio.to_thread(service.snapshot, project, label='Duplication source', actor='user')
    duplicate = s.work_store.create_project(project['name'] + ' copy', description=project['description'], meta={'owner': session['username']})
    copied = dict(ck, project_id=duplicate['id'])
    await asyncio.to_thread(service.restore, duplicate, copied)
    await asyncio.to_thread(service.snapshot, duplicate, label='Duplicated project', actor='user', trigger='duplicate')
    return {'project': s.work_store.get_project(duplicate['id'])}


@router.delete('/projects/{project_id}')
async def delete_project(project_id: str, body: Confirmation, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session); idle(s, project_id)
    if body.confirm != project_id:
        raise HTTPException(400, 'Confirm with the project ID')
    await s.work_runtime.stop_project_container(project_id)
    async with s.work_runtime.operation_lock(project_id):
        with s.db.connect(write=True) as conn:
            conn.execute('DELETE FROM work_jobs WHERE project_id = ?', (project_id,)); conn.commit()
        artifacts = s.work_store.list_work_artifacts(project_id=project_id, limit=500)
        s.work_store.delete_project(project_id)
        for artifact in artifacts:
            path = Path(artifact['storage_path'])
            if path.parent == s.work_store.work_artifacts_root:
                path.unlink(missing_ok=True)
        await asyncio.to_thread(shutil.rmtree, s.work_runtime.workspaces.root(project))
    return {'deleted': project_id}


@router.get('/projects/{project_id}/checkpoints')
async def list_checkpoints(project_id: str, request: Request, session=Depends(require_auth)):
    s = get_state(request); owned_project(s, project_id, session)
    return {'checkpoints': [checkpoint_summary(c) for c in s.work_store.list_checkpoints(project_id=project_id)]}


@router.post('/projects/{project_id}/checkpoints')
async def create_checkpoint(project_id: str, body: CheckpointRequest, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session)
    async with s.work_runtime.operation_lock(project_id):
        ck = await asyncio.to_thread(s.work_runtime.workspaces.snapshot, project, label=body.label, actor='user')
    return {'checkpoint': checkpoint_summary(ck)}


@router.post('/projects/{project_id}/checkpoints/{checkpoint_id}/restore')
async def restore_checkpoint(project_id: str, checkpoint_id: str, body: Confirmation, request: Request, session=Depends(require_auth)):
    s = get_state(request); project = owned_project(s, project_id, session); idle(s, project_id)
    ck = s.work_store.get_checkpoint(checkpoint_id)
    if not ck or ck['project_id'] != project_id:
        raise HTTPException(404, 'Checkpoint not found')
    if body.confirm != checkpoint_id:
        raise HTTPException(400, 'Confirm with the checkpoint ID')
    await s.work_runtime.stop_project_container(project_id)
    async with s.work_runtime.operation_lock(project_id):
        await asyncio.to_thread(s.work_runtime.workspaces.snapshot, project, label='Before restore', actor='user', trigger='before_restore')
        result = await asyncio.to_thread(s.work_runtime.workspaces.restore, project, ck)
        if ck.get('job_id'):
            job = owned_job(s, ck['job_id'], session)
            s.work_store.update_job(job['id'], status='paused', state=ck['job_state'], clear_finished=True)
    return result


@router.get('/development/profiles')
async def development_profiles(request:Request,session=Depends(require_auth)):
    from backend.work.development import PROFILES,image_for
    s=get_state(request);result=[]
    for key,value in PROFILES.items():
        image=image_for(s.cfg,{'meta':{'development_profile':key}})
        result.append({'id':key,'label':value['label'],'available':await asyncio.to_thread(s.work_runtime.image_exists,image),'image':image})
    return {'profiles':result}

@router.get('/projects/{project_id}/changes')
async def checkpoint_changes(project_id:str,request:Request,a:str,b:str,path:str|None=None,session=Depends(require_auth)):
    s=get_state(request);owned_project(s,project_id,session)
    snapshots=[]
    for key in (a,b):
        ck=s.work_store.get_checkpoint(key)
        if not ck or ck['project_id']!=project_id:raise HTTPException(404,'Checkpoint not found')
        if ck['manifest'].get('kind')!='workspace_cas_v1':raise HTTPException(422,'Checkpoint has no filesystem snapshot')
        snapshots.append(ck['manifest']['files'])
    before,after=snapshots
    changes=[{'path':name,'operation':'created' if name not in before else 'deleted' if name not in after else 'modified'} for name in sorted(before.keys()|after.keys()) if before.get(name)!=after.get(name)]
    if path is None:return {'changes':changes,'from':a,'to':b}
    s.work_runtime.workspaces.parts(path)
    def text(manifest):
        entry=manifest.get(path)
        if not entry:return ''
        if entry['size']>1024*1024:raise HTTPException(413,'Diff limited to 1 MiB per file')
        import re,os
        if not re.fullmatch('[a-f0-9]{64}',entry['sha256']):raise HTTPException(409,'Invalid checkpoint hash')
        fd=os.open(s.work_store.blobs_root/entry['sha256'],os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,'rb') as stream:raw=stream.read(1024*1024+1)
        if len(raw)!=entry['size'] or hashlib.sha256(raw).hexdigest()!=entry['sha256']:raise HTTPException(409,'Checkpoint integrity error')
        try:return raw.decode('utf-8')
        except UnicodeError:raise HTTPException(422,'Binary diff unavailable')
    old,new=await asyncio.to_thread(lambda:(text(before),text(after)))
    return {'diff':''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile=a+'/'+path,tofile=b+'/'+path))[:200000]}
