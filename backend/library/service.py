"""SQLite logical files and immutable SHA-256 blobs, independent of inference."""
from contextlib import contextmanager
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import uuid


class LibraryError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.code, self.status = code, status


def uid():
    return uuid.uuid4().hex


def filename(value):
    if not isinstance(value, str) or not value.strip() or value in ('.','..') or len(value.encode()) > 240 or any(c in value for c in '/\\:') or any(ord(c)<32 or ord(c)==127 for c in value):
        raise LibraryError('invalid_name')
    return value


class Library:
    def __init__(self, db, root, *, max_file=100*1024**2, max_total=10*1024**3):
        self.db, self.root = db, Path(root)
        self.max_file, self.max_total = max_file, max_total
        self.lock = threading.RLock()
        if self.root.is_symlink():raise LibraryError('invalid_storage_root')
        for name in ('blobs','staging','previews'):
            (self.root/name).mkdir(parents=True, exist_ok=True, mode=0o700)
            if (self.root/name).is_symlink():
                raise LibraryError('invalid_storage_root')

    def path(self, digest):
        if not re.fullmatch('[a-f0-9]{64}', digest):
            raise LibraryError('invalid_hash')
        p = self.root/'blobs'/digest
        if p.is_symlink():
            raise LibraryError('invalid_blob')
        return p

    @contextmanager
    def transaction(self):
        # Serializes reference creation, finalization and GC in the supported single-process Hub.
        with self.lock, self.db.connect(write=True) as conn:
            conn.execute('BEGIN IMMEDIATE')
            yield conn

    def get(self, owner, item, conn=None, *, trash=True):
        if conn is None:
            with self.db.connect() as c:
                return self.get(owner,item,c,trash=trash)
        row=conn.execute('SELECT i.*,b.size,b.hash FROM library_items i LEFT JOIN library_versions v ON v.id=i.current_version LEFT JOIN library_blobs b ON b.hash=v.blob WHERE i.id=? AND i.owner=?',(item,owner)).fetchone()
        if not row or (not trash and row['trashed'] is not None):
            raise LibraryError('item_not_found',404)
        result=dict(row)
        result['tags']=[r[0] for r in conn.execute('SELECT tag FROM library_item_tags WHERE item=? ORDER BY tag',(item,))]
        result['source_references']=[dict(r) for r in conn.execute('SELECT id,version,component,source FROM library_references WHERE owner=? AND item=?',(owner,item))]
        if result['kind']=='file':
            result['preview_url']='/api/library/items/'+item+'/preview?version='+result['current_version']
            result['download_url']='/api/library/items/'+item+'/download?version='+result['current_version']
            result['preview_status']='lazy'
        return result

    def parent(self, owner, parent, conn):
        if parent is not None:
            p=self.get(owner,parent,conn,trash=False)
            if p['kind']!='folder': raise LibraryError('not_a_folder')
            depth=0
            while p['parent']:
                depth+=1
                if depth>=64:raise LibraryError('folder_depth_limit')
                p=self.get(owner,p['parent'],conn,trash=False)

    def folder(self, owner, name, parent=None):
        filename(name)
        with self.transaction() as c:
            self.parent(owner,parent,c)
            item=uid(); now=time.time()
            try:
                c.execute("INSERT INTO library_items(id,owner,kind,name,original_name,parent,origin,created,modified) VALUES(?,?,'folder',?,?,?,'user_upload',?,?)",(item,owner,name,name,parent,now,now))
            except sqlite3.IntegrityError: raise LibraryError('name_collision',409)
        return self.get(owner,item)

    def stage(self, source):
        """Sync bounded stream import. HTTP uses the same staging/finalization boundary."""
        fd,p=tempfile.mkstemp(dir=self.root/'staging'); total=0; h=hashlib.sha256()
        try:
            with os.fdopen(fd,'wb') as f:
                while chunk:=source.read(256*1024):
                    total+=len(chunk)
                    if total>self.max_file: raise LibraryError('file_too_large',413)
                    h.update(chunk);f.write(chunk)
                f.flush();os.fsync(f.fileno())
            return Path(p),h.hexdigest(),total
        except BaseException:
            Path(p).unlink(missing_ok=True);raise

    def finalize(self, owner, name, staged, digest, size, *, parent=None, item=None, expected=None, origin='user_upload', verification='unverified'):
        published = None
        self.lock.acquire()
        try:
            filename(name)
            with self.transaction() as c:
                self.parent(owner,parent,c)
                if item:
                    old=self.get(owner,item,c,trash=False)
                    if old['kind']!='file': raise LibraryError('not_a_file')
                    if expected is None or old['current_version']!=expected: raise LibraryError('version_conflict',409)
                logical=c.execute('SELECT coalesce(sum(b.size),0) FROM library_versions v JOIN library_items i ON i.id=v.item JOIN library_blobs b ON b.hash=v.blob WHERE i.owner=?',(owner,)).fetchone()[0]
                retained=c.execute('SELECT coalesce(sum(size),0) FROM library_blobs b WHERE hash IN (SELECT blob FROM library_references WHERE owner=?) AND hash NOT IN (SELECT blob FROM library_versions v JOIN library_items i ON i.id=v.item WHERE i.owner=?)',(owner,owner)).fetchone()[0]
                if logical+retained+size>self.max_total: raise LibraryError('storage_limit',413)
                mime=mimetypes.guess_type(name)[0] or 'application/octet-stream'
                # Actual signatures override misleading browser MIME and extensions.
                with Path(staged).open('rb') as f: magic=f.read(512)
                for signature,actual in ((b'%PDF-','application/pdf'),(b'\x89PNG\r\n\x1a\n','image/png'),(b'\xff\xd8\xff','image/jpeg'),(b'GIF8','image/gif')):
                    if magic.startswith(signature): mime=actual;break
                if mime in ('image/png','image/jpeg','image/gif','application/pdf') and not any(magic.startswith(x) for x in (b'%PDF-',b'\x89PNG\r\n\x1a\n',b'\xff\xd8\xff',b'GIF8')):
                    raise LibraryError('content_type_mismatch')
                now=time.time(); version=uid()
                if not item:
                    item=uid()
                    try:
                        c.execute("INSERT INTO library_items(id,owner,kind,name,original_name,parent,mime,extension,origin,verification,created,modified) VALUES(?,?,'file',?,?,?,?,?,?,?,?,?)",(item,owner,name,name,parent,mime,Path(name).suffix.lower(),origin,verification,now,now))
                    except sqlite3.IntegrityError: raise LibraryError('name_collision',409)
                dest=self.path(digest)
                if dest.exists():
                    with dest.open('rb') as f:
                        if hashlib.file_digest(f,'sha256').hexdigest()!=digest: raise LibraryError('blob_integrity_error',500)
                else:
                    os.replace(staged,dest);published=dest;os.chmod(dest,0o600)
                c.execute('INSERT OR IGNORE INTO library_blobs VALUES(?,?,?)',(digest,size,now))
                c.execute('INSERT INTO library_versions VALUES(?,?,?,?,?,?,?)',(version,item,digest,now,owner,mime,name))
                c.execute('UPDATE library_items SET current_version=?,modified=?,mime=? WHERE id=?',(version,now,mime,item))
                c.execute('DELETE FROM library_fts WHERE item=?',(item,))
            return self.get(owner,item)
        except BaseException:
            if published is not None:
                with self.db.connect() as c:
                    registered=c.execute('SELECT 1 FROM library_blobs WHERE hash=?',(digest,)).fetchone()
                if not registered:published.unlink(missing_ok=True)
            raise
        finally:
            Path(staged).unlink(missing_ok=True)
            self.lock.release()

    def import_stream(self, owner, name, stream, **kwargs):
        p,h,n=self.stage(stream)
        return self.finalize(owner,name,p,h,n,**kwargs)

    def version(self, owner, item, version=None):
        i=self.get(owner,item)
        with self.db.connect() as c:
            v=c.execute('SELECT v.*,b.size FROM library_versions v JOIN library_blobs b ON b.hash=v.blob WHERE v.id=? AND v.item=?',(version or i['current_version'],item)).fetchone()
        if not v: raise LibraryError('version_not_found',404)
        return dict(v)|{'name':v['filename'],'mime':v['mime']}

    def versions(self, owner, item):
        self.get(owner,item)
        with self.db.connect() as c:
            return [dict(r) for r in c.execute('SELECT v.*,b.size FROM library_versions v JOIN library_blobs b ON b.hash=v.blob WHERE item=? ORDER BY created DESC',(item,))]

    def list(self, owner, *, parent=None, q='', trash=False, favourite=False, tag='', origin='', mime='', verification='', sort='modified', offset=0, limit=100, extension='',category='',created_after=None,created_before=None,kind=''):
        columns={'name':'i.name COLLATE NOCASE','created':'i.created','modified':'i.modified','size':'b.size','type':'i.mime'}
        order=columns.get(sort,'i.modified')
        where=['i.owner=?','i.trashed IS '+('NOT NULL' if trash else 'NULL')];args=[owner]
        if parent == '':where.append('i.parent IS NULL')
        elif parent is not None:where.append('i.parent=?');args.append(parent)
        if kind in ('file','folder'):where.append('i.kind=?');args.append(kind)
        if q:
            terms=re.findall(r'\w+',q,flags=re.UNICODE)[:12]
            match=' OR '.join('"'+t+'"' for t in terms) or '""'
            where.append('(i.name LIKE ? OR EXISTS(SELECT 1 FROM library_item_tags t WHERE t.item=i.id AND t.tag LIKE ?) OR i.id IN (SELECT item FROM library_fts WHERE owner=? AND library_fts MATCH ?))');args += ['%'+q+'%','%'+q+'%',owner,match]
        for col,val in (('origin',origin),('mime',mime),('verification',verification)):
            if val:where.append('i.'+col+'=?');args.append(val)
        if extension:where.append('i.extension=?');args.append(extension.lower())
        if category in ('image','audio','video','text'):where.append('i.mime LIKE ?');args.append(category+'/%')
        if category=='document':where.append("i.extension IN ('.pdf','.docx','.odt','.rtf','.txt','.md')")
        if category=='spreadsheet':where.append("i.extension IN ('.xlsx','.ods','.csv','.tsv')")
        if category=='archive':where.append("i.extension IN ('.zip','.gz','.tgz')")
        if created_after is not None:where.append('i.created>=?');args.append(created_after)
        if created_before is not None:where.append('i.created<=?');args.append(created_before)
        if favourite:where.append('i.favourite=1')
        if tag:where.append('EXISTS(SELECT 1 FROM library_item_tags t WHERE t.item=i.id AND t.tag=?)');args.append(tag)
        with self.db.connect() as c:
            rows=c.execute('SELECT i.*,b.size,b.hash FROM library_items i LEFT JOIN library_versions v ON v.id=i.current_version LEFT JOIN library_blobs b ON b.hash=v.blob WHERE '+' AND '.join(where)+' ORDER BY '+order+(' ASC' if sort in ('name','type') else ' DESC')+',i.id LIMIT ? OFFSET ?',args+[max(1,min(200,limit)),max(0,offset)]).fetchall()
            return [dict(r)|{'tags':[t[0] for t in c.execute('SELECT tag FROM library_item_tags WHERE item=?',(r['id'],))]} for r in rows]

    def update(self, owner, item, changes):
        with self.transaction() as c:
            old=self.get(owner,item,c)
            if 'name' in changes:
                filename(changes['name'])
                if old['kind']=='file':c.execute('UPDATE library_items SET extension=? WHERE id=?',(Path(changes['name']).suffix.lower(),item))
            if 'parent' in changes:
                self.parent(owner,changes['parent'],c)
                p=changes['parent']; seen={item}
                while p:
                    if p in seen: raise LibraryError('folder_cycle')
                    seen.add(p);p=self.get(owner,p,c)['parent']
            for k in ('name','parent','favourite','trashed'):
                if k in changes:
                    try:c.execute('UPDATE library_items SET '+k+'=?,modified=? WHERE id=?',(changes[k],time.time(),item))
                    except sqlite3.IntegrityError: raise LibraryError('name_collision',409)
            if 'tags' in changes:
                tags=changes['tags']
                if not isinstance(tags,list) or len(tags)>30: raise LibraryError('invalid_tags')
                c.execute('DELETE FROM library_item_tags WHERE item=?',(item,))
                for t in set(tags):
                    filename(t);c.execute('INSERT OR IGNORE INTO library_tags VALUES(?,?)',(owner,t));c.execute('INSERT INTO library_item_tags VALUES(?,?)',(item,t))
            if 'trashed' in changes and old['kind']=='folder':
                c.execute('WITH RECURSIVE children(id) AS (SELECT id FROM library_items WHERE parent=? UNION ALL SELECT i.id FROM library_items i JOIN children d ON i.parent=d.id) UPDATE library_items SET trashed=? WHERE id IN (SELECT id FROM children) AND trashed IS ?', (item,changes['trashed'],old['trashed']))
        return self.get(owner,item)

    def reference(self, owner, item, version, component, source, metadata=None):
        with self.transaction() as c:
            v=self.version(owner,item,version)
            ref=uid()
            c.execute('INSERT INTO library_references VALUES(?,?,?,?,?,?,?,?,?)',(ref,owner,item,v['id'],v['blob'],component,str(source),json.dumps({'filename':v['name'],'mime':v['mime'],'size':v['size']} | (metadata or {})),time.time()))
        return {'id':ref,'item':item,'version':v['id'],'blob':v['blob'],'component':component,'source':str(source)}

    def resolve(self, owner, ref):
        with self.db.connect() as c:
            row=c.execute('SELECT * FROM library_references WHERE id=? AND owner=?',(ref,owner)).fetchone()
        if not row:raise LibraryError('reference_not_found',404)
        result=dict(row);result['metadata']=json.loads(result['metadata']);return result

    def delete(self, owner, item, confirmation):
        with self.transaction() as c:
            i=self.get(owner,item,c)
            if i['trashed'] is None or confirmation!=i['name']: raise LibraryError('confirmation_required',409)
            descendants=[item]
            for current in descendants:
                descendants.extend(r[0] for r in c.execute('SELECT id FROM library_items WHERE parent=? AND owner=?',(current,owner)))
                if len(descendants)>100000:raise LibraryError('deletion_limit',413)
            for current in reversed(descendants):
                c.execute('DELETE FROM library_fts WHERE item=?',(current,))
                c.execute('DELETE FROM library_items WHERE id=?',(current,))

    def stats(self, owner):
        with self.db.connect() as c:
            logical=c.execute('SELECT coalesce(sum(b.size),0),count(*) FROM library_items i JOIN library_versions v ON v.id=i.current_version JOIN library_blobs b ON b.hash=v.blob WHERE owner=?',(owner,)).fetchone()
            versions=c.execute('SELECT count(*),coalesce(sum(b.size),0) FROM library_versions v JOIN library_items i ON i.id=v.item JOIN library_blobs b ON b.hash=v.blob WHERE i.owner=?',(owner,)).fetchone()
            physical=c.execute('SELECT coalesce(sum(size),0) FROM library_blobs WHERE hash IN (SELECT blob FROM library_versions v JOIN library_items i ON i.id=v.item WHERE i.owner=? UNION SELECT blob FROM library_references WHERE owner=?)',(owner,owner)).fetchone()[0]
            trash=c.execute('SELECT coalesce(sum(b.size),0) FROM library_items i JOIN library_versions v ON v.id=i.current_version JOIN library_blobs b ON b.hash=v.blob WHERE i.owner=? AND i.trashed IS NOT NULL',(owner,)).fetchone()[0]
        domain_bytes=sum(p.stat().st_size for p in (self.root/'blobs').iterdir() if p.is_file() and not p.is_symlink())
        return dict(physical_domain_bytes=domain_bytes,logical_bytes=logical[0],files=logical[1],versions=versions[0],version_bytes=versions[1],physical_bytes=physical,deduplication_savings=max(0,versions[1]-physical),trash_bytes=trash,preview_cache_bytes=sum(p.stat().st_size for p in (self.root/'previews').iterdir() if p.is_file()),temporary_bytes=sum(p.stat().st_size for p in (self.root/'staging').iterdir() if p.is_file()),limit_bytes=self.max_total,quota_type='application_enforced')

    def gc(self, *, dry_run=True):
        with self.transaction() as c:
            rows=c.execute('SELECT hash,size FROM library_blobs b WHERE NOT EXISTS(SELECT 1 FROM library_versions v WHERE v.blob=b.hash) AND NOT EXISTS(SELECT 1 FROM library_references r WHERE r.blob=b.hash)').fetchall()
            if not dry_run:
                for r in rows:
                    self.path(r['hash']).unlink(missing_ok=True);c.execute('DELETE FROM library_blobs WHERE hash=?',(r['hash'],))
            return {'dry_run':dry_run,'blobs':len(rows),'bytes':sum(r['size'] for r in rows)}
