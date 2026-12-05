"""Additive unified storage schema; legacy paths and tables remain untouched."""
def migrate(conn):
    if 'title' not in {r[1] for r in conn.execute('PRAGMA table_info(work_jobs)')}:
        conn.execute("ALTER TABLE work_jobs ADD COLUMN title TEXT NOT NULL DEFAULT ''")
    statements = '''
    CREATE TABLE IF NOT EXISTS library_blobs (
      hash TEXT PRIMARY KEY, size INTEGER NOT NULL CHECK(size>=0), created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS library_items (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('file','folder')),
      name TEXT NOT NULL, original_name TEXT NOT NULL, parent TEXT REFERENCES library_items(id),
      mime TEXT NOT NULL DEFAULT 'application/octet-stream', extension TEXT NOT NULL DEFAULT '',
      origin TEXT NOT NULL, verification TEXT NOT NULL DEFAULT 'unverified',
      created REAL NOT NULL, modified REAL NOT NULL, current_version TEXT,
      favourite INTEGER NOT NULL DEFAULT 0, trashed REAL);
    CREATE UNIQUE INDEX IF NOT EXISTS library_names ON library_items(owner,coalesce(parent,''),name) WHERE trashed IS NULL;
    CREATE INDEX IF NOT EXISTS library_owner ON library_items(owner,parent,modified);
    CREATE TABLE IF NOT EXISTS library_versions (
      id TEXT PRIMARY KEY, item TEXT NOT NULL REFERENCES library_items(id) ON DELETE CASCADE,
      blob TEXT NOT NULL REFERENCES library_blobs(hash), created REAL NOT NULL, actor TEXT NOT NULL,
      mime TEXT NOT NULL, filename TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS library_tags (
      owner TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY(owner,name));
    CREATE TABLE IF NOT EXISTS library_item_tags (
      item TEXT NOT NULL REFERENCES library_items(id) ON DELETE CASCADE, tag TEXT NOT NULL,
      PRIMARY KEY(item,tag));
    CREATE TABLE IF NOT EXISTS library_references (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, item TEXT, version TEXT NOT NULL,
      blob TEXT NOT NULL REFERENCES library_blobs(hash), component TEXT NOT NULL,
      source TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS library_refs_blob ON library_references(blob);
    CREATE TABLE IF NOT EXISTS library_imports (
      owner TEXT NOT NULL, component TEXT NOT NULL, source TEXT NOT NULL,
      item TEXT NOT NULL, hash TEXT NOT NULL, created REAL NOT NULL,
      PRIMARY KEY(owner,component,source));
    CREATE VIRTUAL TABLE IF NOT EXISTS library_fts USING fts5(item UNINDEXED,owner UNINDEXED,text);
    '''
    for statement in statements.split(';'):
        if statement.strip():
            conn.execute(statement)
