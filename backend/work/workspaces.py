"""Bounded project files, content addressed snapshots and verified imports/exports.

All workspace opens use directory descriptors and O_NOFOLLOW. No project code
executes on the host. Callers quiesce containers before destructive operations.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tarfile
import tempfile
import time
import uuid
import zipfile


class FileConflict(ValueError):
    pass


class WorkspaceService:
    def __init__(self, store, cfg):
        self.store = store
        self.cfg = cfg
        self.max_bytes = cfg.work.max_project_mb * 1024 * 1024
        self.max_file = cfg.work.max_file_mb * 1024 * 1024
        self.max_files = cfg.work.max_files

    @staticmethod
    def parts(path):
        if not path or '\\' in path or '\x00' in path:
            raise ValueError("Invalid relative file path")
        p = PurePosixPath(path)
        if p.is_absolute() or p.parts[0].endswith(':') or any(x in ("", ".", "..") for x in path.split('/')) or len(path) > 1024:
            raise ValueError("Path must be relative without traversal")
        return p.parts

    def root(self, project):
        root = self.store.projects_root / project['id']
        if Path(project['root_path']) != root or root.is_symlink():
            raise ValueError("Invalid managed project root")
        return root

    @contextmanager
    def parent(self, project, path, *, create=False):
        parts = self.parts(path)
        fd = os.open(self.root(project), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in parts[:-1]:
                if create:
                    try:
                        os.mkdir(name, dir_fd=fd)
                    except FileExistsError:
                        pass
                next_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            yield fd, parts[-1]
        finally:
            os.close(fd)

    def read(self, project, path):
        with self.parent(project, path) as (parent, name):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, 'rb') as f:
                before = os.fstat(f.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > self.max_file:
                    raise ValueError("Only bounded regular files without links are allowed")
                raw = f.read(self.max_file + 1)
                after = os.fstat(f.fileno())
                if len(raw) > self.max_file or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                    raise FileConflict("File changed while reading")
        return raw

    def files(self, project):
        result = []
        total = 0
        root = self.root(project)
        # os.fwalk holds a descriptor for each visited directory and never follows links.
        for directory, dirs, names, fd in os.fwalk(root, follow_symlinks=False):
            for name in dirs + names:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    raise ValueError("Workspace contains a link or special file")
                if stat.S_ISDIR(info.st_mode):
                    continue
                if info.st_nlink != 1:
                    raise ValueError('Workspace hard links are rejected')
                path = (Path(directory) / name).relative_to(root).as_posix()
                self.parts(path)
                total += info.st_size
                if len(result) >= self.max_files or total > self.max_bytes or info.st_size > self.max_file:
                    raise ValueError("Workspace storage budget exceeded")
                result.append({'path': path, 'size': info.st_size, 'mtime_ns': info.st_mtime_ns, 'executable': bool(info.st_mode & stat.S_IXUSR)})
        return sorted(result, key=lambda x: x['path'])

    def write(self, project, path, raw, *, expected=None, actor='agent', check_budget=True):
        if len(raw) > self.max_file:
            raise ValueError("File size budget exceeded")
        try:
            previous = self.read(project, path)
            actual = hashlib.sha256(previous).hexdigest()
        except FileNotFoundError:
            actual = ''
        if expected is not None and expected != actual:
            raise FileConflict("File changed; reload or review the diff before saving")
        entries = self.files(project) if check_budget else []
        old_size = next((f['size'] for f in entries if f['path'] == path), 0)
        if sum(f['size'] for f in entries) - old_size + len(raw) > self.max_bytes or (not actual and len(entries) >= self.max_files):
            raise ValueError("Workspace storage budget exceeded")
        with self.parent(project, path, create=True) as (parent, name):
            tmp = '.rigel-write-' + uuid.uuid4().hex
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                try:
                    os.unlink(tmp, dir_fd=parent)
                except FileNotFoundError:
                    pass
        digest = hashlib.sha256(raw).hexdigest()
        self.store.update_project(project['id'])
        return {'path': path, 'sha256': digest, 'size': len(raw), 'actor': actor}

    def snapshot(self, project, *, job_id=None, state=None, label='Checkpoint', actor='agent', trigger='manual'):
        start = time.monotonic()
        manifest = {}
        total = 0
        initial = self.files(project)
        for entry in initial:
            raw = self.read(project, entry['path'])
            digest = hashlib.sha256(raw).hexdigest()
            blob = self.store.blobs_root / digest
            if not blob.exists():
                fd, temp = tempfile.mkstemp(dir=self.store.blobs_root)
                try:
                    with os.fdopen(fd, 'wb') as f:
                        f.write(raw); f.flush(); os.fsync(f.fileno())
                    os.replace(temp, blob)
                finally:
                    if os.path.exists(temp):
                        os.unlink(temp)
            manifest[entry['path']] = {'sha256': digest, 'size': len(raw), 'executable': entry['executable']}
            total += len(raw)
        # The second scan catches adds/deletes and directory-level concurrent changes.
        if self.files(project) != initial:
            raise FileConflict("Workspace changed while checkpointing")
        if trigger == 'operation' and job_id:
            previous = self.store.list_checkpoints(job_id=job_id, limit=1)
            if previous and previous[0]['manifest'].get('files') == manifest and previous[0]['manifest'].get('kind') == 'workspace_cas_v1':
                record = previous[0]
                record['duration_ms'] = round((time.monotonic() - start) * 1000, 2)
                record['reused'] = True
                return record
        record = self.store.add_checkpoint_record(
            checkpoint_id='ck_' + uuid.uuid4().hex[:16], project_id=project['id'], job_id=job_id,
            label=label, trigger_kind=trigger, manifest={'kind': 'workspace_cas_v1', 'files': manifest, 'actor': actor},
            job_state=state or {}, file_count=len(manifest), total_bytes=total,
        )
        record['duration_ms'] = round((time.monotonic() - start) * 1000, 2)
        return record

    def restore(self, project, checkpoint):
        if checkpoint['project_id'] != project['id'] or checkpoint['manifest'].get('kind') != 'workspace_cas_v1':
            raise ValueError("Checkpoint does not contain this project's workspace")
        files = checkpoint['manifest']['files']
        if len(files) > self.max_files or sum(f['size'] for f in files.values()) > self.max_bytes:
            raise ValueError("Snapshot exceeds storage budgets")
        root = self.root(project)
        staging = Path(tempfile.mkdtemp(prefix='.restore-', dir=root.parent))
        backup = root.parent / ('.previous-' + uuid.uuid4().hex)
        try:
            for path, meta in files.items():
                self.parts(path)
                digest = meta['sha256']
                if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                    raise ValueError("Invalid blob identifier")
                raw = (self.store.blobs_root / digest).read_bytes()
                if len(raw) != meta['size'] or hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Snapshot content verification failed")
                target = staging / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                target.chmod(0o700 if meta.get('executable') else 0o600)
            os.replace(root, backup)
            try:
                os.replace(staging, root)
            except BaseException:
                os.replace(backup, root)
                raise
            shutil.rmtree(backup)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        self.store.update_project(project['id'])
        return {'restored': checkpoint['id'], 'file_count': len(files), 'job_state': checkpoint['job_state']}

    def import_archive(self, project, raw, filename):
        if len(raw) > self.max_bytes:
            raise ValueError("Archive too large")
        entries = []
        if filename.lower().endswith('.zip'):
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if len(archive.infolist()) > self.max_files:
                    raise ValueError('Archive entry budget exceeded')
                for info in archive.infolist():
                    mode = info.external_attr >> 16
                    if info.flag_bits & 1 or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                        raise ValueError("Archive links, encrypted or special members rejected")
                    self.parts(info.filename.rstrip('/'))
                    if info.is_dir():
                        continue
                    if info.file_size > self.max_file or info.file_size > max(1, info.compress_size) * 200:
                        raise ValueError("Archive decompression budget exceeded")
                    entries.append((info.filename, info.file_size, lambda i=info: archive.open(i)))
                self._extract(project, entries)
        elif filename.lower().endswith(('.tar.gz', '.tgz')):
            max_headers = self.max_files * 2 + 2
            class BoundedTarInfo(tarfile.TarInfo):
                def _proc_member(info, archive):
                    archive._rigel_headers = getattr(archive, '_rigel_headers', 0) + 1
                    if archive._rigel_headers > max_headers:
                        raise ValueError('Archive header budget exceeded')
                    metadata = info.type in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME)
                    if metadata:
                        archive._rigel_metadata_depth = getattr(archive, '_rigel_metadata_depth', 0) + 1
                        if info.size > 65536 or archive._rigel_metadata_depth > 16:
                            raise ValueError('Archive metadata budget exceeded')
                    else:
                        archive._rigel_metadata_depth = 0
                        if info.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
                            raise ValueError('Archive links and special members rejected')
                    return super()._proc_member(archive)
            with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz', tarinfo=BoundedTarInfo) as archive:
                for index, info in enumerate(archive):
                    if index >= self.max_files:
                        raise ValueError('Archive entry budget exceeded')
                    self.parts(info.name.rstrip('/'))
                    if info.isdir():
                        continue
                    if not info.isfile() or info.size > self.max_file:
                        raise ValueError("Archive links and special members rejected")
                    entries.append((info.name, info.size, lambda i=info: archive.extractfile(i)))
                    if len(entries) > self.max_files:
                        raise ValueError("Archive file budget exceeded")
                if sum(size for _, size, _ in entries) > max(1, len(raw)) * 200:
                    raise ValueError("Archive decompression budget exceeded")
                self._extract(project, entries)
        else:
            raise ValueError("Use ZIP or TAR.GZ")
        return {'file_count': len(entries)}

    def _extract(self, project, entries):
        if len(entries) > self.max_files or sum(size for _, size, _ in entries) > self.max_bytes:
            raise ValueError("Archive storage budget exceeded")
        paths = [name for name, _, _ in entries]
        if len(set(paths)) != len(paths):
            raise ValueError("Archive contains duplicate file paths")
        path_set = set(paths)
        for name in paths:
            self.parts(name)
            if any(str(parent) in path_set for parent in PurePosixPath(name).parents if str(parent) != '.'):
                raise ValueError("Archive file/directory collision")
        # Imports are staged into new projects. No existing files are overwritten.
        if self.files(project):
            raise FileConflict("Import requires an empty new project")
        for name, size, opener in entries:
            with opener() as stream:
                raw = stream.read(min(size, self.max_file) + 1)
                if len(raw) != size:
                    raise ValueError("Archive member length mismatch")
            self.write(project, name, raw, expected='', actor='user_import', check_budget=False)

    def register(self, project, path, *, job_id=None):
        raw = self.read(project, path)
        digest = hashlib.sha256(raw).hexdigest()
        target = self.store.work_artifacts_root / (uuid.uuid4().hex + '-' + Path(path).name)
        target.write_bytes(raw)
        return self.store.add_work_artifact(project_id=project['id'], job_id=job_id, filename=Path(path).name,
            rel_path=path, storage_path=str(target), mime_type='application/octet-stream', byte_size=len(raw), sha256=digest)

    def export(self, project, *, job_id=None):
        files = self.files(project)
        target = self.store.work_artifacts_root / (uuid.uuid4().hex + '.zip')
        hashes = {}
        try:
            with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                for entry in files:
                    raw = self.read(project, entry['path'])
                    hashes[entry['path']] = hashlib.sha256(raw).hexdigest()
                    archive.writestr(entry['path'], raw)
            with zipfile.ZipFile(target) as archive:
                if set(archive.namelist()) != set(hashes) or archive.testzip() is not None:
                    raise ValueError("Export verification failed")
                for name, digest in hashes.items():
                    if hashlib.sha256(archive.read(name)).hexdigest() != digest:
                        raise ValueError("Export contents changed")
            hasher = hashlib.sha256()
            with target.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    hasher.update(block)
            raw_hash = hasher.hexdigest()
            artifact = self.store.add_work_artifact(project_id=project['id'], job_id=job_id, filename=project['slug']+'-unverified.zip',
                rel_path='', storage_path=str(target), mime_type='application/zip', byte_size=target.stat().st_size, sha256=raw_hash)
            artifact['verification_status'] = 'unverified'
            artifact['workspace_fingerprint'] = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
            return artifact
        except BaseException:
            target.unlink(missing_ok=True)
            raise
