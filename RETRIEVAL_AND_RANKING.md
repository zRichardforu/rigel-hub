# Retrieval and ranking

SQLite unicode61 FTS5 candidates are restricted to authorized source index IDs before results are returned. Portable BM25 uses the prototype k1=1.5,b=.75 formula after Unicode case folding. English/Russian terms, identifiers, filenames and technical compounds have lexical paths. No morphological synonym guarantee is claimed. Exact phrase mode constructs quoted FTS syntax; raw user FTS operators are not executed.

Search supports lexical, semantic or hybrid preference, top-k1..20, candidate cap200, nonnegative lexical/semantic weights, relevance cutoff and optional adjacent chunks. Unavailable semantic retrieval reports lexical mode and an explicit reason. RRF uses reciprocal ranks with constant60; final score cutoffs therefore apply to RRF scores, not calibrated probabilities. Duplicate hashes and highly overlapping term sets are suppressed. Adjacent expansion is bounded to20 total passages.

Chunking preserves extraction segments/sections and paragraph/sentence boundaries when possible, splits overlong segments, keeps short meaningful text, records hashes and stable IDs, and uses an explicit configuration/version. The current structure-v2-byte-ceiling chunker uses UTF-8 bytes as a conservative size ceiling rather than claiming exact model tokens. Context assembly uses actual token counts when the managed backend supplies them and marks estimates otherwise. An oversized history/question fails rather than silently deleting essential instructions.

Measured results belong to reports/phase12_performance.json. A three-query known-passage hit rate is a small lexical fixture check, not a broad retrieval-quality benchmark. Semantic Recall@k remains unverified without a real embedding model.
