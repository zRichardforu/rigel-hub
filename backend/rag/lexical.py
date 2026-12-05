"""Prototype BM25 scoring with Unicode pre-tokenization and a portable fallback."""
from collections import Counter
import ctypes
from functools import lru_cache
import math
from pathlib import Path
import re


def terms(text):
    # Keep exact compound identifiers as well as their searchable constituents.
    return re.findall(r'[\w]+(?:[.:/+\-][\w]+)*|[=+*/<>^%-]', text.casefold(), re.UNICODE)


@lru_cache(maxsize=1)
def native():
    try:
        lib = ctypes.CDLL(str(Path(__file__).with_name('native') / 'libbm25.so'))
        lib.rigel_bm25.argtypes = [ctypes.POINTER(ctypes.c_char_p),ctypes.c_int,ctypes.c_char_p,ctypes.POINTER(ctypes.c_double)]
        lib.rigel_bm25.restype = ctypes.c_int
        return lib
    except OSError:
        return None


def scores(documents, query):
    corpus = [' '.join(terms(text)) for text in documents]
    query_terms = terms(query)
    lib = native()
    if lib and corpus:
        inputs = (ctypes.c_char_p * len(corpus))(*(text.encode() for text in corpus))
        output = (ctypes.c_double * len(corpus))()
        if lib.rigel_bm25(inputs,len(corpus),' '.join(query_terms).encode(),output) == 0:
            return list(output)
    # Equivalent formula to archived cpp_src/bm25_index.cpp; no rank_bm25 dependency.
    counts = [Counter(text.split()) for text in corpus]
    lengths = [sum(count.values()) for count in counts]
    avg = sum(lengths) / max(1,len(lengths))
    result = [0.] * len(corpus)
    for term in query_terms:
        df = sum(term in count for count in counts)
        idf = math.log((len(corpus)-df+.5)/(df+.5)+1)
        for i,count in enumerate(counts):
            tf = count[term]
            if tf: result[i] += idf*tf*2.5/(tf+1.5*(.25+.75*lengths[i]/avg))
    return result
