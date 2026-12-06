"""Versioned paragraph chunks with a conservative UTF-8 token ceiling."""
import hashlib
import re

VERSION='structure-v2-byte-ceiling'

def chunk(segments,index_id,size=384,overlap=48):
    if not 64<=size<=1024 or not 0<=overlap<=size//3:raise ValueError('Invalid chunk configuration')
    result=[]
    for segment in segments:
        metadata={k:v for k,v in segment.items() if k!='text'}
        parts=re.split(r'(?<=\n)\s*\n|(?<=[.!?。])\s+',segment['text'])
        pieces=[];current='';piece_limit=size-overlap-1
        for part in parts:
            combined=(current+'\n'+part).strip()
            if len(combined.encode())<=piece_limit:
                current=combined;continue
            if current:pieces.append(current)
            current=part.strip()
            while len(current.encode())>piece_limit:
                cut=min(len(current),piece_limit)
                while len(current[:cut].encode())>piece_limit:cut-=1
                boundary=current.rfind(' ',cut//2,cut)
                if boundary>0:cut=boundary
                pieces.append(current[:cut]);current=current[cut:].lstrip()
        if current:pieces.append(current)
        previous=''
        for piece in pieces:
            value=(previous+'\n'+piece).strip() if previous else piece.strip()
            if not value:continue
            digest=hashlib.sha256(value.encode()).hexdigest();ordinal=len(result)
            cid=hashlib.sha256(f'{index_id}:{ordinal}:{digest}'.encode()).hexdigest()
            result.append(dict(id=cid,index_id=index_id,ordinal=ordinal,text=value,hash=digest,metadata=metadata,tokens=len(value.encode())))
            previous=piece[-overlap:] if overlap else ''
            while len(previous.encode())>overlap:previous=previous[1:]
    return result
