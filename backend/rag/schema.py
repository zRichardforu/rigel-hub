"""Atomic additive v8 storage. Physical indexes have no public hash endpoint."""
def migrate(conn):
    statements = '''
    CREATE TABLE notebooks (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      config TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL, modified REAL NOT NULL);
    CREATE INDEX notebook_owner ON notebooks(owner,modified);
    CREATE TABLE rag_indexes (
      id TEXT PRIMARY KEY, blob TEXT NOT NULL, config TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
      extraction TEXT NOT NULL DEFAULT '{}', metrics TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL, modified REAL NOT NULL);
    CREATE TABLE rag_sources (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, notebook TEXT REFERENCES notebooks(id) ON DELETE CASCADE,
      reference TEXT NOT NULL REFERENCES library_references(id), index_id TEXT NOT NULL REFERENCES rag_indexes(id),
      filename TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL);
    CREATE INDEX rag_source_owner ON rag_sources(owner,notebook,active);
    CREATE TABLE rag_chunks (
      id TEXT PRIMARY KEY, index_id TEXT NOT NULL REFERENCES rag_indexes(id) ON DELETE CASCADE,
      ordinal INTEGER NOT NULL, text TEXT NOT NULL, hash TEXT NOT NULL, metadata TEXT NOT NULL,
      tokens INTEGER NOT NULL, UNIQUE(index_id,ordinal));
    CREATE VIRTUAL TABLE rag_fts USING fts5(chunk UNINDEXED,index_id UNINDEXED,text,tokenize='unicode61');
    CREATE TABLE rag_vectors (
      chunk TEXT NOT NULL REFERENCES rag_chunks(id) ON DELETE CASCADE, provider TEXT NOT NULL,
      dimensions INTEGER NOT NULL, vector BLOB NOT NULL, PRIMARY KEY(chunk,provider));
    CREATE TABLE notebook_messages (
      id TEXT PRIMARY KEY, notebook TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
      role TEXT NOT NULL, content TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL);
    CREATE TABLE notebook_outputs (
      id TEXT PRIMARY KEY, notebook TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
      kind TEXT NOT NULL, title TEXT NOT NULL, data TEXT NOT NULL, evidence TEXT NOT NULL, created REAL NOT NULL);
    CREATE TABLE notebook_jobs (
      id TEXT PRIMARY KEY, notebook TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
      owner TEXT NOT NULL, kind TEXT NOT NULL, request TEXT NOT NULL, state TEXT NOT NULL,
      result TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', created REAL NOT NULL, modified REAL NOT NULL);
    CREATE TABLE retrieval_scopes (
      owner TEXT NOT NULL, component TEXT NOT NULL, target TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
      notebook TEXT, enabled INTEGER NOT NULL DEFAULT 0, memory_enabled INTEGER NOT NULL DEFAULT 1,
      excluded_memories TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(owner,component,target));
    CREATE TABLE memory_controls (owner TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1);
    '''
    for statement in statements.split(';'):
        if statement.strip(): conn.execute(statement)
    for column, definition in [('owner',"TEXT NOT NULL DEFAULT ''"),('provenance',"TEXT NOT NULL DEFAULT 'explicit_user'"),('source_conversation','INTEGER REFERENCES conversations(id) ON DELETE SET NULL')]:
        conn.execute(f'ALTER TABLE persistent_memories ADD COLUMN {column} {definition}')
