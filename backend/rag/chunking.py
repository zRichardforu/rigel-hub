"""Versioned paragraph/section chunks with bounded long-paragraph splitting."""
import hashlib
import re

VERSION='structure-v1'

def chunk(segments, index_id, size=384, overlap=48):
    if not 64<=size<=1024 or not 0<=overlap<=size//3:raise ValueError('Invalid chunk configuration')
    result=[]
    for segment in segments:
        text=segment['text'];metadata={k:v for k,v in segment.items() if k!='text'}
        # Conservative UTF-8 byte upper bound works without an inference tokenizer.
        parts=re.split(r'(?<=\n)\s*\n|(?<=[.!?。])\s+',text)
        pieces=[];current=''
        for part in parts:
            if len((current+part).encode())<=size*2:current+=(('\n' if current else '')+part)
            else:
                if current:pieces.append(current)
                current=part
                while len(current.encode())>size*2:
                    cut=min(len(current),size)
                    while len(current[:cut].encode())>size*2:cut-=1
                    boundary=current.rfind(' ',cut//2,cut)
                    if boundary>0:cut=boundary
                    pieces.append(current[:cut]);current=current[cut:]
        if current:pieces.append(current)
        previous=''
        for piece in pieces:
            value=(previous+'\n'+piece).strip() if previous else piece.strip()
            if not value:continue
            digest=hashlib.sha256(value.encode()).hexdigest()
            ordinal=len(result);cid=hashlib.sha256(f'{index_id}:{ordinal}:{digest}'.encode()).hexdigest()
            result.append(dict(id=cid,index_id=index_id,ordinal=ordinal,text=value,hash=digest,metadata=metadata,tokens=(len(value.encode())+1)//2))
            previous=piece[-overlap:] if overlap else ''
    return result
