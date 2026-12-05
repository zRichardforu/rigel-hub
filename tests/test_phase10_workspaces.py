"""Real persistent workspace, import/export, restore and editor concurrency checks."""
import hashlib
import io
from pathlib import Path
import tarfile
import zipfile

from fastapi.testclient import TestClient
import pytest
from backend.main import create_app


def setup(tmp_path):
    app = create_app(base_dir=tmp_path)
    client = TestClient(app)
    response = client.post('/api/auth/setup', json={'username':'rigel','password':'rigeltestpass123'})
    headers = {'X-CSRF-Token':response.json()['csrf_token']}
    project = client.post('/api/work/projects', json={'name':'Persistent'}, headers=headers).json()['project']
    return app, client, headers, project


def test_files_conflicts_snapshots_restore_and_verified_export(tmp_path):
    app, client, h, p = setup(tmp_path)
    base = '/api/work/projects/' + p['id']
    write = lambda path, text, expected: client.put(base+'/file', json={'path':path,'content':text,'expected_sha256':expected},headers=h)
    first = write('src/main.cpp','int main(){return 0;}\n','')
    assert first.status_code == 200, first.text
    ck = first.json()['checkpoint']['id']
    initial_hash = first.json()['file']['sha256']
    assert write('src/main.cpp','changed','').status_code == 409
    assert write('src/main.cpp','changed',initial_hash).status_code == 200
    assert client.get(base+'/file',params={'path':'src/main.cpp'}).json()['content']=='changed'
    restore = client.post(base+f'/checkpoints/{ck}/restore',json={'confirm':ck},headers=h)
    assert restore.status_code == 200, restore.text
    assert client.get(base+'/file',params={'path':'src/main.cpp'}).json()['sha256']==initial_hash
    assert client.post(base+'/file/diff',json={'path':'src/main.cpp','content':'replacement','expected_sha256':initial_hash},headers=h).json()['diff']
    moved = client.post(base+'/file/move',json={'path':'src/main.cpp','destination':'main.cpp','expected_sha256':initial_hash},headers=h)
    assert moved.status_code==200
    artifact=client.post(base+'/export',headers=h).json()['artifact']
    download=client.get(artifact['download_url'])
    assert hashlib.sha256(download.content).hexdigest()==artifact['sha256']
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert archive.namelist()==['main.cpp']
        assert archive.testzip() is None
    copied=client.post(base+'/duplicate',headers=h).json()['project']
    assert client.get('/api/work/projects/'+copied['id']+'/file',params={'path':'main.cpp'}).json()['sha256']==initial_hash
    assert client.request('DELETE',base,json={'confirm':'wrong'},headers=h).status_code==400
    assert client.request('DELETE',base,json={'confirm':p['id']},headers=h).status_code==200
    assert client.get(base).status_code==404
    client.close()


def test_safe_archive_directory_imports_and_traversal(tmp_path):
    app, client, h, p=setup(tmp_path)
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as archive:
        archive.writestr('folder/a.py','print(1)')
    result=client.post('/api/work/projects/import',files={'files':('code.zip',buf.getvalue())},headers=h)
    assert result.status_code==200,result.text
    pid=result.json()['project']['id']
    assert client.get(f'/api/work/projects/{pid}/files').json()['files'][0]['path']=='folder/a.py'
    directory=client.post('/api/work/projects/import',files=[('files',('nested/a.txt',b'a')),('files',('nested/deeper/b.txt',b'b'))],headers=h)
    assert directory.status_code==200,directory.text
    for name in ('../outside.txt','/etc/passwd','folder/../../escape'):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as archive: archive.writestr(name,'evil')
        assert client.post('/api/work/projects/import',files={'files':('evil.zip',buf.getvalue())},headers=h).status_code==400
    for member_type in (tarfile.SYMTYPE,tarfile.LNKTYPE,tarfile.FIFOTYPE):
        buf=io.BytesIO()
        with tarfile.open(fileobj=buf,mode='w:gz') as archive:
            info=tarfile.TarInfo('bad');info.type=member_type;info.linkname='/etc/passwd';archive.addfile(info)
        assert client.post('/api/work/projects/import',files={'files':('evil.tar.gz',buf.getvalue())},headers=h).status_code==400
    root=Path(p['root_path']);(root/'escape').symlink_to('/etc/passwd')
    assert client.get(f"/api/work/projects/{p['id']}/file",params={'path':'escape'}).status_code==400
    (root/'escape').unlink()
    for path in ('../outside','/etc/passwd','a/../../b'):
        assert client.put(f"/api/work/projects/{p['id']}/file",json={'path':path,'content':'x','expected_sha256':''},headers=h).status_code==400
    assert not (tmp_path/'outside').exists()
    client.close()


def test_checkpoint_integrity_and_blob_deduplication(tmp_path):
    app, client, h, p=setup(tmp_path);service=app.state.hub.work_runtime.workspaces
    service.write(p,'a.txt',b'one',expected='')
    a=service.snapshot(p);b=service.snapshot(p)
    assert len(list(service.store.blobs_root.iterdir()))==1
    assert a['manifest']['files']==b['manifest']['files']
    digest=a['manifest']['files']['a.txt']['sha256']
    (service.store.blobs_root/digest).write_bytes(b'tampered')
    with pytest.raises(ValueError,match='verification'):
        service.restore(p,a)
    assert service.read(p,'a.txt')==b'one'
    client.close()


def test_real_browser_project_editor_at_required_sizes(tmp_path):
    import threading
    import time
    import uvicorn
    from playwright.sync_api import sync_playwright, expect
    app, client, h, project=setup(tmp_path)
    service=app.state.hub.work_runtime.workspaces
    service.write(project,'hello.py',b'print(169**2)\n',expected='')
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning'))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    while not server.started: time.sleep(.05)
    base='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
    errors=[]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            page=browser.new_page(viewport={'width':1280,'height':820})
            page.on('pageerror',lambda e: errors.append(str(e)))
            page.goto(base,wait_until='networkidle')
            page.fill('#auth-pass','rigeltestpass123');page.click('#auth-submit')
            page.locator('.empty-hero').wait_for(state='visible')
            page.click('#mode-work-btn')
            page.locator('#work-project-select option',has_text='Persistent').wait_for(state='attached')
            page.select_option('#work-project-select',project['id'])
            page.click('#work-files-shortcut-btn')
            expect(page.locator('#work-job-state-pill')).to_have_text('idle')
            page.locator('.work-tree-file',has_text='hello.py').click()
            page.locator('.cm-content').wait_for(state='visible')
            for width,height in [(360,780),(390,844),(412,915),(768,1024),(1280,820)]:
                page.set_viewport_size({'width':width,'height':height})
                if width<=900: page.locator('#work-mobile-tabs button[data-work-tab=files]').click()
                assert page.evaluate('document.documentElement.scrollWidth-document.documentElement.clientWidth')<=1
                assert page.locator('.cm-content').is_visible()
                shots = Path(__file__).resolve().parents[1] / 'reports' / 'ui'
                shots.mkdir(exist_ok=True)
                page.screenshot(path=str(shots / f'work-editor-{width}x{height}.png'))
            page.locator('.cm-content').click();page.keyboard.press('Control+End');page.keyboard.type('# persisted browser edit')
            page.click('#work-file-save-btn')
            expect(page.locator('#work-file-status')).to_contain_text('saved by you')
            assert b'persisted browser edit' in service.read(project,'hello.py')
            # External agent change must cause a real optimistic-concurrency conflict.
            page.locator('.cm-content').click();page.keyboard.press('Control+End');page.keyboard.type(' unsaved')
            service.write(project,'hello.py',b'print("agent change")\n')
            page.click('#work-file-save-btn')
            expect(page.locator('#work-file-status')).to_contain_text('File changed')
            assert service.read(project,'hello.py')==b'print("agent change")\n'
            browser.close()
        assert errors==[]
    finally:
        server.should_exit=True;thread.join(timeout=10);client.close()


def test_zip_bombs_duplicates_links_and_upload_conflicts(tmp_path):
    app, client, h, p=setup(tmp_path)
    archives=[]
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',compression=zipfile.ZIP_DEFLATED) as archive: archive.writestr('bomb',b'0'*1000000)
    archives.append(buf.getvalue())
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as archive:
        archive.writestr('a','1')
        with pytest.warns(UserWarning, match='Duplicate name'):
            archive.writestr('a','2')
    archives.append(buf.getvalue())
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as archive:
        info=zipfile.ZipInfo('link');info.external_attr=(0o120777<<16);archive.writestr(info,'/etc/passwd')
    archives.append(buf.getvalue())
    for raw in archives:
        assert client.post('/api/work/projects/import',files={'files':('unsafe.zip',raw)},headers=h).status_code==400
    base='/api/work/projects/'+p['id']
    assert client.post(base+'/upload',files={'files':('a.txt',b'original')},headers=h).status_code==200
    assert client.post(base+'/upload',files={'files':('a.txt',b'overwrite')},headers=h).status_code==409
    assert client.get(base+'/file',params={'path':'a.txt'}).json()['content']=='original'
    artifact=client.post(base+'/export',headers=h).json()['artifact']
    Path(artifact['storage_path']).write_bytes(b'tampered')
    assert client.get(artifact['download_url']).status_code==409
    client.close()


@pytest.mark.asyncio
async def test_real_container_memory_and_file_limits(tmp_path):
    from backend.config.schema import AppConfig
    from backend.database.db import Database
    from backend.work.store import WorkStore
    from backend.work.container import PodmanWorkRuntime
    cfg=AppConfig();cfg.work.memory_mb=256;cfg.work.max_file_mb=1
    store=WorkStore(Database(tmp_path/'limits.db'),tmp_path);rt=PodmanWorkRuntime(cfg,store)
    if not rt.image_exists(): pytest.skip('Work image unavailable')
    project=store.create_project('Controlled resource containment')
    try:
        memory=await rt.run_command(project,"python3 -c 'a=bytearray(512*1024*1024)'",timeout_s=15)
        assert not memory['ok'] and memory['exit_code']!=0
        disk=await rt.run_command(project,'head -c 2097152 /dev/zero > bounded.bin',timeout_s=10)
        assert not disk['ok']
        assert (Path(project['root_path'])/'bounded.bin').stat().st_size<=1024*1024
    finally:
        await rt.stop_all_containers()


def test_tar_extended_metadata_budget_and_regular_import(tmp_path):
    import gzip
    app, client, headers, project = setup(tmp_path)
    info = tarfile.TarInfo('metadata')
    info.type = tarfile.XHDTYPE
    info.size = 65537
    payload = gzip.compress(info.tobuf() + b'\0' * (65537 + 511))
    rejected = client.post('/api/work/projects/import', files={'files':('metadata.tar.gz',payload)}, headers=headers)
    assert rejected.status_code == 400
    assert 'metadata budget' in rejected.json()['detail']
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz', format=tarfile.PAX_FORMAT) as tar:
        raw = b'print(42)\n'
        member = tarfile.TarInfo('nested/main.py'); member.size = len(raw)
        tar.addfile(member, io.BytesIO(raw))
    response = client.post('/api/work/projects/import', files={'files':('project.tar.gz',archive.getvalue())}, headers=headers)
    assert response.status_code == 200
    imported = response.json()['project']
    assert app.state.hub.work_runtime.workspaces.read(imported,'nested/main.py') == raw
    client.close()
