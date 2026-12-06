"""Owner-scoped explicit memories, independent from document retrieval."""
import json
from backend.database.db import _sanitize_fts_query


def relevant(state,owner,query,conversation=None):
    scope=state.retrieval.scope(owner,'chat',conversation) if conversation is not None else {'memory_enabled':True,'excluded_memories':[]}
    if not state.cfg.context.persistent_memory_enabled or not scope['memory_enabled']:return []
    match=_sanitize_fts_query(query)
    if not match:return []
    with state.db.connect() as c:
        control=c.execute('SELECT enabled FROM memory_controls WHERE owner=?',(owner,)).fetchone()
        if control and not control[0]:return []
        rows=c.execute("SELECT m.*,bm25(memories_fts) rank FROM memories_fts JOIN persistent_memories m ON m.id=memories_fts.memory_id WHERE memories_fts MATCH ? AND m.enabled=1 AND (m.owner=? OR (m.owner='' AND ?)) ORDER BY rank LIMIT 12",(match,owner,owner==state.cfg.auth.username)).fetchall()
    return [dict(r) for r in rows if r['id'] not in scope['excluded_memories']][:3]
