"""Offline provider contracts and a lazy, explicitly configured CPU embedder."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from typing import Protocol

class EmbeddingProvider(Protocol):
    identity: str
    dimensions: int
    max_tokens: int
    def encode(self, texts: list[str]): ...

class UnavailableEmbedding:
    identity='unavailable';dimensions=0;max_tokens=0
    reason='No verified local embedding model configured. Set RIGEL_EMBEDDING_MODEL to a local SentenceTransformer directory; sentence_transformers is optional.'
    def encode(self,texts):raise RuntimeError(self.reason)

class LocalSentenceTransformer:
    """Never resolves a remote model name and never selects CUDA."""
    def __init__(self,path):
        self.path=Path(path).resolve(strict=True)
        if not self.path.is_dir() or not (self.path/'modules.json').is_file():raise ValueError('Local SentenceTransformer modules.json required')
        h=hashlib.sha256()
        for p in sorted(self.path.rglob('*')):
            if p.is_file():
                h.update(str(p.relative_to(self.path)).encode())
                with p.open('rb') as f:
                    while block:=f.read(1024**2):h.update(block)
        self.identity='sentence-transformers-cpu:'+h.hexdigest();self._model=None
        self.dimensions=0;self.max_tokens=0
    def load(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            import torch
            torch.set_num_threads(2)
            self._model=SentenceTransformer(str(self.path),device='cpu',local_files_only=True,trust_remote_code=False)
            self.dimensions=int(self._model.get_sentence_embedding_dimension());self.max_tokens=int(self._model.max_seq_length)
        return self._model
    @lru_cache(maxsize=64)
    def query(self,text):return self.encode([text])[0]
    def encode(self,texts):
        import numpy as np
        a=np.asarray(self.load().encode(texts,batch_size=4,normalize_embeddings=True,show_progress_bar=False),dtype='<f4')
        if a.shape!=(len(texts),self.dimensions) or not np.isfinite(a).all() or (np.linalg.norm(a,axis=1)==0).any():raise ValueError('Invalid embedding vectors')
        return a

class ExtractionProvider(Protocol):
    async def extract(self,path,mime,filename): ...

class RerankingProvider(Protocol):
    def rank(self,query,passages): ...
