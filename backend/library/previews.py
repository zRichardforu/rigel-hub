"""Lazy isolated previews: bounded CPU, address space, input and extracted output."""
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import os
import tempfile

CONFIG = 'preview-v1-20mb-100k'


class PreviewProvider:
    def supports(self, mime, name):
        raise NotImplementedError

    async def generate(self, path, mime, name):
        raise NotImplementedError


class BoundedPreviewProvider(PreviewProvider):
    def supports(self, mime, name):
        return True  # Explicit unsupported result is part of the provider contract.

    async def generate(self, path, mime, name):
        proc = await asyncio.create_subprocess_exec(sys.executable,'-m','backend.library.preview_worker',str(path),mime,name,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,cwd=Path(__file__).resolve().parents[2])
        try:
            output,_=await asyncio.wait_for(proc.communicate(),12)
            if proc.returncode or len(output)>600000:
                return {'kind':'unsupported','reason':'Preview resource limit or invalid file'}
            return json.loads(output)
        except BaseException:
            if proc.returncode is None:
                try:proc.kill()
                except ProcessLookupError:pass
                await proc.wait()
            raise



class Previews:
    def __init__(self, library):
        self.library=library
        self.semaphore=asyncio.Semaphore(2)
        self.provider=BoundedPreviewProvider()

    async def get(self, owner, item, version=None):
        v=self.library.version(owner,item,version)
        parser=hashlib.sha256((CONFIG+v['mime']+Path(v['name']).suffix.lower()).encode()).hexdigest()[:16]
        cache=self.library.root/'previews'/(v['blob']+'-'+parser+'.json')
        async with self.semaphore:
            cached=cache.is_file() and not cache.is_symlink()
            try:
                if cached:result=json.loads(await asyncio.to_thread(cache.read_text))
                else:
                    result=await self.provider.generate(self.library.path(v['blob']),v['mime'],v['name'])
            except (TimeoutError,ValueError,OSError):
                result={'kind':'unsupported','reason':'Preview timed out or unavailable'}
            fd,tmp=tempfile.mkstemp(dir=cache.parent)
            try:
                with os.fdopen(fd,'w') as f:json.dump(result,f)
                os.replace(tmp,cache)
            finally:Path(tmp).unlink(missing_ok=True)
            if result.get('text'):
                # Exact current-version check prevents a stale preview overwriting a new index.
                with self.library.transaction() as c:
                    current=self.library.get(owner,item,c)
                    if current['current_version']==v['id']:
                        c.execute('DELETE FROM library_fts WHERE item=?',(item,))
                        c.execute('INSERT INTO library_fts VALUES(?,?,?)',(item,owner,result['text'][:100000]))
            return result
