"""Bounded real local storage measurements, no models or production database."""
import asyncio
import io
import json
from pathlib import Path
import resource
import statistics
import sys
import tempfile
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.database.db import Database
from backend.library.service import Library
from backend.library.previews import Previews

async def main():
    with tempfile.TemporaryDirectory(prefix='rigel-library-bench-',dir='reports') as tmp:
        p=Path(tmp).resolve();before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        t=time.perf_counter();l=Library(Database(p/'db'),p/'library');init=time.perf_counter()-t
        source=p/'fixture';block=b'0123456789abcdef'*16384
        with source.open('wb') as f:
            for _ in range(64):f.write(block)
        size=source.stat().st_size
        with source.open('rb') as f:
            t=time.perf_counter();item=l.import_stream('bench','large.bin',f);upload=time.perf_counter()-t
        after_upload=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        with source.open('rb') as f:
            t=time.perf_counter();l.import_stream('bench','same.bin',f);dedup=time.perf_counter()-t
        t=time.perf_counter()
        with l.path(item['hash']).open('rb') as f:
            while f.read(256*1024):pass
        download=time.perf_counter()-t
        times=[]
        for _ in range(10):
            t=time.perf_counter();l.list('bench');times.append((time.perf_counter()-t)*1000)
        t=time.perf_counter();l.list('bench',q='large');search=time.perf_counter()-t
        text=l.import_stream('bench','notes.txt',io.BytesIO(b'Physics lecture\n'*1000));t=time.perf_counter();await Previews(l).get('bench',text['id']);preview=time.perf_counter()-t
        t=time.perf_counter();l.import_stream('bench','notes.txt',io.BytesIO(b'Edited lecture\n'),item=text['id'],expected=text['current_version']);version=time.perf_counter()-t
        result={'fixture_bytes':size,'scope':'single-process service/disk, ext4 workspace, warm filesystem cache; not HTTP throughput or inference contention','initialize_ms':init*1000,'upload_mib_s':size/1048576/upload,'blob_read_mib_s':size/1048576/download,'dedup_upload_ms':dedup*1000,'listing_median_ms':statistics.median(times),'filename_search_ms':search*1000,'text_preview_ms':preview*1000,'version_creation_ms':version*1000,'max_rss_growth_during_upload_kib':after_upload-before,'storage':l.stats('bench'),'limitations':['No idle resident daemon measurement','No HTTP throughput measurement','No Work-active test in restricted environment']}
        Path('reports/phase11_library_performance.json').write_text(json.dumps(result,indent=2));print(json.dumps(result,indent=2))

if __name__=='__main__':asyncio.run(main())
