"""Validate additive v8 against a consistent read-only production backup."""
import hashlib,json,sqlite3,tempfile,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.database import migrations
from backend.config.loader import load_config,resolve_storage_paths

def digest(conn,columns):
    out={}
    for table,names in columns.items():
        rows=list(conn.execute('SELECT '+','.join('"'+n+'"' for n in names)+' FROM "'+table+'"'))
        if table=='schema_migrations':rows=[r for r in rows if r[0]<=7]
        out[table]=hashlib.sha256(repr(sorted(rows,key=repr)).encode()).hexdigest()
    return out

def verify(source):
    with tempfile.TemporaryDirectory(prefix='rigel-v8-migration-') as td:
        backup=sqlite3.connect(str(Path(td)/'backup.db'))
        with sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True) as original:original.backup(backup)
        observed=backup.execute('SELECT max(version) FROM schema_migrations').fetchone()[0]
        if observed==8:
            backup.close()
            backup=sqlite3.connect(str(Path(td)/'v7-baseline.db'))
            with sqlite3.connect(Path('data/backups/phase11-pre-v7-20261204-214516.sqlite3').resolve().as_uri()+'?mode=ro',uri=True) as old:old.backup(backup)
            original=migrations.MIGRATIONS
            try:
                migrations.MIGRATIONS=original[:7];assert migrations.run_migrations(backup)==7
            finally:migrations.MIGRATIONS=original
        else:assert observed==7
        columns={r[0]:[x[1] for x in backup.execute('PRAGMA table_info("'+r[0]+'")')] for r in backup.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        before=digest(backup,columns);candidate=sqlite3.connect(str(Path(td)/'candidate.db'));backup.backup(candidate)
        original=migrations.MIGRATIONS
        def fail(conn):original[-1][2](conn);raise RuntimeError('injected')
        try:
            migrations.MIGRATIONS=original[:-1]+[(8,'injected',fail)]
            try:migrations.run_migrations(candidate)
            except RuntimeError:pass
            else:raise AssertionError('Failure injection did not run')
            assert not candidate.execute("SELECT 1 FROM sqlite_master WHERE name='notebooks'").fetchone()
            assert 'owner' not in [r[1] for r in candidate.execute('PRAGMA table_info(persistent_memories)')]
            assert digest(candidate,columns)==before
        finally:migrations.MIGRATIONS=original
        assert migrations.run_migrations(candidate)==8
        assert digest(candidate,columns)==before
        assert candidate.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        assert not candidate.execute('PRAGMA foreign_key_check').fetchall()
        assert migrations.run_migrations(candidate)==8
        backup.backup(candidate);assert digest(candidate,columns)==before
        assert candidate.execute('SELECT max(version) FROM schema_migrations').fetchone()[0]==7
        candidate.close();backup.close()
    return {'migration':'7_to_8','old_column_values_preserved':True,'injected_ddl_and_alter_rollback':True,'integrity':'ok','foreign_keys':'ok','idempotent':True,'backup_restoration':True,'production_migrated_by_this_script':False,'observed_production_schema':observed,'baseline':'retained v6 production backup migrated to v7 on copy' if observed==8 else 'consistent v7 production copy','coordinated_backup':'SQLite plus Library blobs and existing uploads/artifacts/Work CAS; stop writes or snapshot together'}
if __name__=='__main__':
    cfg,_=load_config();r=verify(resolve_storage_paths(cfg)['db_path']);Path('reports/phase12_migration.json').write_text(json.dumps(r,indent=2));print(json.dumps(r,indent=2))
