"""Durable shared indexes. Authorize memberships before reading any chunk or vector."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
from backend.library.service import LibraryError
from .chunking import chunk, VERSION
from .lexical import scores, terms
from .providers import LocalSentenceTransformer, UnavailableEmbedding

STAGES={'pending','extracting','chunking','lexical_indexing','embedding'}
DEFAULT={'extractor':'rigel-structure-v1','chunker':VERSION,'size':384,'overlap':48}

def uid():return uuid.uuid4().hex

def dumps(value):return json.dumps(value,ensure_ascii=False,sort_keys=True)

class Retrieval:
    def __init__(self,library):
        self.library=library;self.db=library.db;self.worker=None;self.closing=False
        self.embedding=UnavailableEmbedding()
        if os.environ.get('RIGEL_EMBEDDING_MODEL'):
            try:self.embedding=LocalSentenceTransformer(os.environ['RIGEL_EMBEDDING_MODEL'])
            except (OSError,ValueError):pass

    def sources(self,owner,notebook=None,active=True):
        where='s.owner=?';args=[owner]
        if notebook is not None:where+=' AND s.notebook=?';args.append(notebook)
        if active:where+=' AND s.active=1'
        with self.db.connect() as c:
            rows=c.execute('SELECT s.*,i.state,i.error,i.config,i.metrics,i.extraction FROM rag_sources s JOIN rag_indexes i ON i.id=s.index_id WHERE '+where+' ORDER BY s.created',args).fetchall()
        return [dict(r)|{k:json.loads(r[k]) for k in ('config','metrics','extraction')} for r in rows]

    def source(self,owner,source):
        with self.db.connect() as c:r=c.execute('SELECT * FROM rag_sources WHERE id=? AND owner=?',(source,owner)).fetchone()
        if not r:raise LibraryError('source_not_found',404)
        return dict(r)

    def register(self,owner,item,version=None,notebook=None,config=None):
        with self.library.lock:return self._register(owner,item,version,notebook,config)

    def _register(self,owner,item,version=None,notebook=None,config=None):
        if notebook:self.notebook(owner,notebook)
        cfg=DEFAULT|{k:v for k,v in (config or {}).items() if k in {'size','overlap'}}
        chunk([], '',cfg['size'],cfg['overlap'])
        v=self.library.version(owner,item,version)
        if v['size']>20*1024**2:raise LibraryError('index_input_exceeds_20_mib',413)
        cfg['extension']=Path(v['name']).suffix.lower();cfg['mime']=v['mime']
        key=hashlib.sha256((v['blob']+dumps(cfg)).encode()).hexdigest()
        now=time.time();sid=uid()
        with self.db.connect() as c:
            if c.execute('SELECT count(*) FROM rag_sources WHERE owner=? AND active=1',(owner,)).fetchone()[0]>=500:raise LibraryError('source_limit',413)
        ref=self.library.reference(owner,item,v['id'],'notebook' if notebook else 'rag',sid,metadata={'filename':v['name'],'mime':v['mime']})
        with self.db.connect(write=True) as c:
            existing=c.execute('SELECT s.* FROM rag_sources s JOIN library_references r ON r.id=s.reference WHERE s.owner=? AND s.notebook IS ? AND s.index_id=? AND r.item=? AND r.version=? AND s.active=1',(owner,notebook,key,item,v['id'])).fetchone()
            if existing:
                c.execute('DELETE FROM library_references WHERE id=?',(ref['id'],));return dict(existing)
            if c.execute('SELECT count(*) FROM rag_sources WHERE owner=? AND active=1',(owner,)).fetchone()[0]>=500:raise LibraryError('source_limit',413)
            c.execute('INSERT OR IGNORE INTO rag_indexes(id,blob,config,created,modified) VALUES(?,?,?,?,?)',(key,v['blob'],dumps(cfg),now,now))
            c.execute('INSERT INTO rag_sources(id,owner,notebook,reference,index_id,filename,created) VALUES(?,?,?,?,?,?,?)',(sid,owner,notebook,ref['id'],key,v['name'],now))
        return self.source(owner,sid)

    def notebook(self,owner,nid):
        with self.db.connect() as c:r=c.execute('SELECT * FROM notebooks WHERE id=? AND owner=?',(nid,owner)).fetchone()
        if not r:raise LibraryError('notebook_not_found',404)
        return dict(r)|{'config':json.loads(r['config'])}

    def retry(self,owner,sid):
        s=self.source(owner,sid)
        if not s['active']:raise LibraryError('source_removed',409)
        with self.db.connect(write=True) as c:
            c.execute("UPDATE rag_indexes SET state='pending',error='',modified=? WHERE id=? AND state NOT IN ('extracting','chunking','lexical_indexing','embedding')",(time.time(),s['index_id']))

    def remove(self,owner,sid):
        self.source(owner,sid)
        with self.db.connect(write=True) as c:c.execute('UPDATE rag_sources SET active=0 WHERE id=?',(sid,))
        # Retain exact source references for existing citations; removal prevents new retrieval.

    def delete_index(self,owner,sid):
        source=self.source(owner,sid)
        if source['active']:raise LibraryError('remove_source_first',409)
        with self.library.transaction() as c:
            for table,column in [('notebook_messages','evidence'),('notebook_outputs','evidence'),('messages','orchestration_meta_json'),('work_job_events','payload_json')]:
                if c.execute(f'SELECT 1 FROM {table} WHERE instr({column},?)>0 LIMIT 1',(sid,)).fetchone():
                    raise LibraryError('source_retained_by_evidence',409)
            c.execute('DELETE FROM rag_sources WHERE id=? AND owner=?',(sid,owner))
            c.execute('DELETE FROM library_references WHERE id=? AND owner=?',(source['reference'],owner))
            shared=c.execute('SELECT 1 FROM rag_sources WHERE index_id=? LIMIT 1',(source['index_id'],)).fetchone()
            if not shared:
                c.execute('DELETE FROM rag_fts WHERE index_id=?',(source['index_id'],))
                c.execute('DELETE FROM rag_indexes WHERE id=?',(source['index_id'],))
        return {'deleted':True,'physical_index_deleted':not bool(shared)}

    def cancel(self,owner,sid):
        s=self.source(owner,sid)
        with self.db.connect(write=True) as c:
            others=c.execute('SELECT count(*) FROM rag_sources WHERE index_id=? AND active=1 AND id<>?',(s['index_id'],sid)).fetchone()[0]
            if others:raise LibraryError('shared_job_in_use_remove_source_instead',409)
            c.execute("UPDATE rag_indexes SET state='cancelled',modified=? WHERE id=?",(time.time(),s['index_id']))

    async def start(self):
        if self.worker and not self.worker.done():return
        self.closing=False
        with self.db.connect(write=True) as c:
            c.execute("UPDATE rag_indexes SET state='pending',error='Resuming interrupted indexing' WHERE state IN ('extracting','chunking','lexical_indexing','embedding')")
        self.worker=asyncio.create_task(self._loop())

    async def stop(self):
        self.closing=True
        if self.worker:
            self.worker.cancel();await asyncio.gather(self.worker,return_exceptions=True);self.worker=None

    def stage(self,key,state,**values):
        with self.db.connect(write=True) as c:
            old=c.execute('SELECT state FROM rag_indexes WHERE id=?',(key,)).fetchone()
            if not old or old[0]=='cancelled':raise asyncio.CancelledError()
            c.execute('UPDATE rag_indexes SET state=?,modified=?'+''.join(','+k+'=?' for k in values)+' WHERE id=?',[state,time.time(),*values.values(),key])

    async def _loop(self):
        while not self.closing:
            with self.db.connect() as c:r=c.execute("SELECT i.* FROM rag_indexes i WHERE state='pending' AND EXISTS(SELECT 1 FROM rag_sources s WHERE s.index_id=i.id AND s.active=1) ORDER BY created LIMIT 1").fetchone()
            if not r:await asyncio.sleep(.2);continue
            try:await self.index(dict(r))
            except asyncio.CancelledError:
                if self.closing:raise
            except Exception:
                try:self.stage(r['id'],'failed',error='Indexing failed; retry available. No incomplete index published.')
                except asyncio.CancelledError:pass

    async def index(self,index):
        key=index['id'];cfg=json.loads(index['config']);metrics={};begin=time.perf_counter()
        self.stage(key,'extracting');t=time.perf_counter()
        proc=await asyncio.create_subprocess_exec(sys.executable,'-m','backend.rag.extract_worker',str(self.library.path(index['blob'])),cfg['mime'],'source'+cfg['extension'],stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,cwd=Path(__file__).resolve().parents[2])
        try:
            raw,_=await asyncio.wait_for(proc.communicate(),15)
            if proc.returncode or len(raw)>8*1024**2:raise ValueError('Extractor resource limit')
            extraction=json.loads(raw)
        finally:
            if proc.returncode is None:
                proc.kill();await proc.wait()
        metrics['extraction_ms']=(time.perf_counter()-t)*1000
        metrics['extraction_peak_rss_kib']=extraction.get('worker_peak_rss_kib')
        status=extraction['status'];segments=extraction.pop('segments',[])
        self.stage(key,'chunking',extraction=dumps(extraction));t=time.perf_counter()
        if status not in {'success','partial'}:self.stage(key,'failed',error=extraction.get('reason',status));return
        chunks=await asyncio.to_thread(chunk,segments,key,cfg['size'],cfg['overlap'])
        if len(chunks)>10000:raise ValueError('Chunk limit')
        metrics['chunking_ms']=(time.perf_counter()-t)*1000
        self.stage(key,'lexical_indexing');t=time.perf_counter()
        with self.db.connect(write=True) as c:
            if c.execute('SELECT state FROM rag_indexes WHERE id=?',(key,)).fetchone()[0]=='cancelled':return
            c.execute('DELETE FROM rag_fts WHERE index_id=?',(key,))
            for ch in chunks:
                c.execute('INSERT OR IGNORE INTO rag_chunks VALUES(?,?,?,?,?,?,?)',(ch['id'],key,ch['ordinal'],ch['text'],ch['hash'],dumps(ch['metadata']),ch['tokens']))
                c.execute('INSERT INTO rag_fts VALUES(?,?,?)',(ch['id'],key,ch['text']))
        metrics['lexical_index_ms']=(time.perf_counter()-t)*1000;metrics['chunks']=len(chunks);metrics['characters']=sum(len(ch['text']) for ch in chunks)
        self.stage(key,'embedding');t=time.perf_counter();semantic=False;reason=''
        if self.embedding.dimensions or isinstance(self.embedding,LocalSentenceTransformer):
            try:
                for start in range(0,len(chunks),4):
                    batch=chunks[start:start+4];vectors=await asyncio.to_thread(self.embedding.encode,[ch['text'] for ch in batch])
                    self.stage(key,'embedding')
                    with self.db.connect(write=True) as c:
                        for ch,vector in zip(batch,vectors):c.execute('INSERT OR REPLACE INTO rag_vectors VALUES(?,?,?,?)',(ch['id'],self.embedding.identity,self.embedding.dimensions,vector.astype('<f4').tobytes()))
                semantic=True
            except asyncio.CancelledError:raise
            except Exception:reason='Local embedding provider failed; lexical index preserved'
        else:reason=self.embedding.reason
        metrics.update(embedding_ms=(time.perf_counter()-t)*1000 if semantic else None,total_ms=(time.perf_counter()-begin)*1000,semantic=semantic,semantic_reason=reason)
        self.stage(key,'ready' if semantic and status=='success' else 'partially_ready',metrics=dumps(metrics),error='')

    def authorized(self,owner,source_ids=None,notebook=None):
        if notebook:self.notebook(owner,notebook)
        sources=self.sources(owner,notebook)
        if source_ids is not None:
            wanted=set(source_ids)
            sources=[s for s in sources if s['id'] in wanted]
            if wanted!={s['id'] for s in sources}:raise LibraryError('source_not_found',404)
        elif notebook is None:raise LibraryError('explicit_sources_required')
        if len(sources)>100:raise LibraryError('retrieval_source_limit',413)
        return sources

    def search(self,owner,query,source_ids=None,notebook=None,top_k=6,candidates=60,mode='hybrid',lexical_weight=1.,semantic_weight=1.,minimum=0.,adjacent=0,phrase=False):
        start=time.perf_counter();sources=self.authorized(owner,source_ids,notebook)
        top_k=max(1,min(20,top_k));candidates=max(top_k,min(200,candidates));adjacent=max(0,min(1,adjacent))
        sources=[s for s in sources if s['state'] in {'ready','partially_ready','embedding'}]
        keys=list(dict.fromkeys(s['index_id'] for s in sources));lookup={s['index_id']:s for s in reversed(sources)}
        result={'query':query,'selected_sources':[s['id'] for s in sources],'mode':'lexical','hits':[],'duration_ms':0,'embedding_provider':self.embedding.identity,'index_configurations':[s['config'] for s in sources]}
        if not keys or not terms(query):return result
        marks=','.join('?' for _ in keys)
        # Query only authorized physical indexes. FTS syntax is always constructed, never interpolated.
        words=re.findall(r'\w+',query,flags=re.UNICODE)[:24]
        match='"'+' '.join(words)+'"' if phrase else ' OR '.join('"'+w+'"' for w in words)
        with self.db.connect() as c:
            rows=c.execute(f'SELECT ch.* FROM rag_fts f JOIN rag_chunks ch ON ch.id=f.chunk WHERE rag_fts MATCH ? AND ch.index_id IN ({marks}) ORDER BY bm25(rag_fts) LIMIT ?',[match,*keys,candidates]).fetchall() if words else []
            docs=[dict(r) for r in rows]
            lex=scores([d['text'] for d in docs],query)
            lexical=sorted(((d['id'],v) for d,v in zip(docs,lex) if v>0),key=lambda x:x[1],reverse=True)
            dense=[]
            if mode!='lexical' and self.embedding.identity!='unavailable':
                try:
                    import numpy as np
                    q=self.embedding.encode([query])[0]
                    vectors=c.execute(f'SELECT ch.*,v.vector,v.dimensions FROM rag_vectors v JOIN rag_chunks ch ON ch.id=v.chunk WHERE ch.index_id IN ({marks}) AND v.provider=? LIMIT 20001',[*keys,self.embedding.identity]).fetchall()
                    if len(vectors)>20000:raise ValueError('Semantic scan limit')
                    for row in vectors:
                        if row['dimensions']!=len(q):continue
                        v=float(np.dot(np.frombuffer(row['vector'],dtype='<f4'),q))
                        if v>minimum:dense.append((row['id'],v));docs.append(dict(row))
                    dense=sorted(dense,key=lambda x:x[1],reverse=True)[:candidates]
                    result['mode']='hybrid' if mode=='hybrid' and dense else 'semantic' if dense else 'lexical'
                except Exception:result['semantic_warning']='Semantic provider unavailable; lexical fallback active'
        if self.embedding.identity=='unavailable':result['semantic_warning']=self.embedding.reason
        by_id={d['id']:d for d in docs};ranks={};ls=dict(lexical);ds=dict(dense)
        lists=[(lexical,lexical_weight)] if mode=='lexical' or not dense else [(dense,semantic_weight)] if mode=='semantic' else [(lexical,lexical_weight),(dense,semantic_weight)]
        for ranked,weight in lists:
            for rank,(cid,score) in enumerate(ranked):ranks[cid]=ranks.get(cid,0)+max(0,weight)/(61+rank)
        seen=set();seen_text=[]
        for cid,rank in sorted(ranks.items(),key=lambda x:x[1],reverse=True):
            d=by_id[cid]
            if d['hash'] in seen or rank<minimum:continue
            tokens=set(terms(d['text']))
            if any(len(tokens&other)/max(1,len(tokens|other))>.9 for other in seen_text):continue
            seen.add(d['hash']);seen_text.append(tokens)
            s=lookup[d['index_id']];ref=self.library.resolve(owner,s['reference']);meta=json.loads(d['metadata'])
            result['hits'].append(dict(source_id=s['id'],library_item_id=ref['item'],version=ref['version'],reference=s['reference'],chunk_id=cid,filename=s['filename'],excerpt=d['text'],ordinal=d['ordinal'],metadata=meta,lexical_score=ls.get(cid),semantic_score=ds.get(cid),score=rank))
            if len(result['hits'])>=top_k:break
        if adjacent and result['hits']:
            with self.db.connect() as c:
                for hit in list(result['hits']):
                    source=self.source(owner,hit['source_id'])
                    for row in c.execute('SELECT id FROM rag_chunks WHERE index_id=? AND ordinal IN (?,?)',(source['index_id'],hit['ordinal']-1,hit['ordinal']+1)):
                        if len(result['hits'])>=20:break
                        if row['id'] not in {h['chunk_id'] for h in result['hits']}:result['hits'].append(self.resolve(owner,hit['source_id'],row['id'])|{'score':0,'adjacent':True})
        result['duration_ms']=(time.perf_counter()-start)*1000
        return result

    def resolve(self,owner,sid,cid):
        source=self.source(owner,sid);ref=self.library.resolve(owner,source['reference'])
        with self.db.connect() as c:row=c.execute('SELECT * FROM rag_chunks WHERE id=? AND index_id=?',(cid,source['index_id'])).fetchone()
        if not row:raise LibraryError('citation_not_found',404)
        return dict(source_id=sid,chunk_id=cid,reference=ref['id'],library_item_id=ref['item'],version=ref['version'],filename=source['filename'],excerpt=row['text'],metadata=json.loads(row['metadata']),ordinal=row['ordinal'])

    @staticmethod
    def validate(text,evidence):
        allowed={str(i+1):h for i,h in enumerate(evidence.get('hits',[]))}
        groups=re.findall(r'\[(E[^\[\]\n]{0,100})\]',text)
        used=list(dict.fromkeys(marker for group in groups for marker in re.findall(r'E(\d+)',group)))
        return {'verified':[dict(marker='E'+i,**allowed[i]) for i in used if i in allowed],'unsupported':['E'+i for i in used if i not in allowed],'scope':'Reference identity only; answer entailment requires review'}

    async def context(self,result,messages,context_limit,completion,client=None,tool_tokens=0,max_evidence=2400):
        from backend.context.manager import estimate_tokens_fallback
        serialized=dumps(messages)
        used=await client.count_chat_tokens(messages) if client else None
        exact=used is not None
        if used is None:used=estimate_tokens_fallback(serialized)+len(messages)*8
        available=max(0,min(max_evidence,context_limit-completion-tool_tokens-used-96))
        text='';hits=[];count=0
        for h in result['hits']:
            block=f"[E{len(hits)+1}] {h['filename']} {dumps(h['metadata'])}\n{h['excerpt']}\n\n"
            tokens=await client.tokenize_count(block) if client else None
            if tokens is None:tokens=estimate_tokens_fallback(block);exact=False
            if count+tokens>available:continue
            text+=block;count+=tokens;hits.append(h)
        return result|{'hits':hits,'context':text,'context_tokens':count,'token_count_mode':'tokenizer' if exact else 'estimate','available_evidence_tokens':available}

    def scope(self,owner,component,target):
        with self.db.connect() as c:r=c.execute('SELECT * FROM retrieval_scopes WHERE owner=? AND component=? AND target=?',(owner,component,str(target))).fetchone()
        return dict(r)|{'sources':json.loads(r['sources']),'excluded_memories':json.loads(r['excluded_memories'])} if r else {'enabled':False,'sources':[],'notebook':None,'memory_enabled':True,'excluded_memories':[]}

    def set_scope(self,owner,component,target,data):
        self.authorized(owner,data.get('sources') if not data.get('notebook') else None,data.get('notebook')) if data.get('enabled') else None
        old=self.scope(owner,component,target);value=old|data
        with self.db.connect(write=True) as c:c.execute('INSERT OR REPLACE INTO retrieval_scopes VALUES(?,?,?,?,?,?,?,?)',(owner,component,str(target),dumps(value['sources']),value['notebook'],int(value['enabled']),int(value['memory_enabled']),dumps(value['excluded_memories'])))
        return value
