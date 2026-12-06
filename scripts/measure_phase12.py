"""Bounded real CPU retrieval measurement. No semantic quality claim."""
import asyncio,io,json,resource,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.database.db import Database
from backend.library.service import Library
from backend.rag.service import Retrieval

async def main():
 with tempfile.TemporaryDirectory(prefix='phase12-bench-',dir='reports') as td:
    root=Path(td);rag=Retrieval(Library(Database(root/'db'),root/'library'));fixtures=[('physics.md','# Quantum\n\nQubits represent quantum states.\n\nПорог альфа равен 42.\n\n'+('Measurement uses CPU retrieval and immutable citations.\n\n'*200)),('code.cpp','int alpha_threshold() { return 42; }\n'*200)]
    start=time.perf_counter();sources=[]
    for name,text in fixtures:
        item=rag.library.import_stream('bench',name,io.BytesIO(text.encode()));src=rag.register('bench',item['id']);sources.append(src['id'])
        with rag.db.connect() as c:r=c.execute('SELECT * FROM rag_indexes WHERE id=?',(src['index_id'],)).fetchone()
        await rag.index(dict(r))
    indexing=time.perf_counter()-start;queries=['qubits','Порог альфа','alpha_threshold'];times=[];correct=[]
    for _ in range(10):
        for query in queries:
            t=time.perf_counter();result=rag.search('bench',query,sources);times.append((time.perf_counter()-t)*1000)
            if len(correct)<3:correct.append(bool(result['hits']))
    metrics=[s['metrics'] for s in rag.sources('bench')]
    with rag.db.connect() as c:
        index_page_bytes=c.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name LIKE 'rag_%' OR name LIKE 'sqlite_autoindex_rag_%'").fetchone()[0]
    result={'scope':'Small bilingual fixtures on local filesystem; first extraction cold at process level, subsequent searches warm; no cache eviction or raw disk claim','fixture_bytes':sum(len(t.encode()) for _,t in fixtures),'indexing_seconds':indexing,'indexes':metrics,'retrieval_ms_first':times[:3],'retrieval_ms_warm_mean':sum(times[3:])/len(times[3:]),'known_passage_hit_at_6':sum(correct)/3,'semantic_verified':False,'embedding_reason':rag.embedding.reason,'process_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'db_bytes':sum(p.stat().st_size for p in root.glob('db*')),'retrieval_index_sqlite_page_bytes':index_page_bytes}
    Path('reports/phase12_performance.json').write_text(json.dumps(result,indent=2));print(json.dumps(result,indent=2))
asyncio.run(main())
