"""Restartable explicit registration of legacy sources. Never removes originals."""
import hashlib
from pathlib import Path
import time
from .service import LibraryError


def register_legacy(library, owner, component, source, path, filename, managed_root, *, dry_run=True, expected_hash=None):
    path=Path(path);root=Path(managed_root).resolve()
    if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():raise LibraryError('source_not_found',404)
    with path.open('rb') as f:digest=hashlib.file_digest(f,'sha256').hexdigest()
    if expected_hash and digest!=expected_hash:raise LibraryError('source_integrity_error',409)
    with library.db.connect() as c:
        old=c.execute('SELECT item,hash FROM library_imports WHERE owner=? AND component=? AND source=?',(owner,component,str(source))).fetchone()
    if old:
        if old['hash']!=digest:raise LibraryError('legacy_source_changed',409)
        return {'status':'already_registered','item':old['item'],'hash':digest}
    if dry_run:return {'status':'eligible','hash':digest,'size':path.stat().st_size}
    # Hold the registration lock across finalization and record creation for restart safety.
    # A crash after finalize and before record creation is reconciled by its deterministic name.
    name=filename
    with library.lock:
        name_suffix=' [legacy-'+component+'-'+str(source)+']'
        name=Path(filename).stem[:100]+name_suffix+Path(filename).suffix
        existing=library.list(owner,q=name,limit=200)
        candidates=[i for i in existing if i['name']==name and i['hash']==digest]
        if candidates:item=candidates[0]
        else:
            with path.open('rb') as f:staged,actual,size=library.stage(f)
            if actual!=digest:
                staged.unlink(missing_ok=True)
                raise LibraryError('legacy_source_changed',409)
            item=library.finalize(owner,name,staged,actual,size,origin='imported_file')
        with library.transaction() as c:
            c.execute('INSERT OR IGNORE INTO library_imports VALUES(?,?,?,?,?,?)',(owner,component,str(source),item['id'],digest,time.time()))
        library.reference(owner,item['id'],item['current_version'],component,str(source))
        return {'status':'registered','item':item['id'],'hash':digest}
