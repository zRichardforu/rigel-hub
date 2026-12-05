"""Read-only production backup; migrate, inject failure and rehearse rollback on copies."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.database import migrations


def snapshot(conn, columns=None):
    if columns is None:
        names=[r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        columns={name:[r[1] for r in conn.execute('PRAGMA table_info("'+name.replace('"','""')+'")')] for name in names}
    result={}
    for table,names in columns.items():
        quote=lambda name:'"'+name.replace('"','""')+'"'
        sql='SELECT '+','.join(map(quote,names))+' FROM '+quote(table)
        rows=[tuple(row) for row in conn.execute(sql)]
        # schema_migrations legitimately adds its new version row.
        if table=='schema_migrations':rows=[r for r in rows if r[0]<=6]
        result[table]={'rows':len(rows),'sha256':hashlib.sha256(repr(sorted(rows,key=repr)).encode()).hexdigest()}
    return columns,result


def verify(source):
    with tempfile.TemporaryDirectory(prefix='rigel-migration-check-') as tmp:
        baseline=sqlite3.connect(str(Path(tmp)/'before.db'));uri=source.resolve().as_uri()+'?mode=ro'
        with sqlite3.connect(uri,uri=True) as original:original.backup(baseline)
        columns,before=snapshot(baseline)
        candidate=sqlite3.connect(str(Path(tmp)/'candidate.db'));baseline.backup(candidate)
        original_migrations=migrations.MIGRATIONS
        def fail(conn):
            original_migrations[-1][2](conn)
            raise RuntimeError('injected pre-commit failure')
        try:
            migrations.MIGRATIONS=original_migrations[:-1]+[(7,'unified_library',fail)]
            try:migrations.run_migrations(candidate)
            except RuntimeError as error:assert 'injected' in str(error)
            assert snapshot(candidate,columns)[1]==before
            assert not candidate.execute("SELECT 1 FROM sqlite_master WHERE name='library_items'").fetchone()
            assert 'title' not in [r[1] for r in candidate.execute('PRAGMA table_info(work_jobs)')]
        finally:migrations.MIGRATIONS=original_migrations
        assert migrations.run_migrations(candidate)==7
        assert snapshot(candidate,columns)[1]==before
        assert candidate.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        assert not candidate.execute('PRAGMA foreign_key_check').fetchall()
        assert migrations.run_migrations(candidate)==7
        # Operator rollback is a restore of the consistent backup, not destructive down-migration.
        baseline.backup(candidate)
        assert snapshot(candidate,columns)[1]==before
        assert candidate.execute('SELECT max(version) FROM schema_migrations').fetchone()[0]==6
        assert candidate.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        result={'source_open_mode':'read_only','migration':'6_to_7','legacy_tables':before,'legacy_values_preserved':True,'injected_failure_atomic_rollback':True,'idempotent_restart':True,'backup_restore_rollback':True,'integrity_check':'ok','foreign_key_check':'ok','production_migrated':False}
        candidate.close();baseline.close();return result

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path);args=parser.parse_args()
    if args.source is None:
        from backend.config.loader import load_config,resolve_storage_paths
        cfg,_=load_config();args.source=resolve_storage_paths(cfg)['db_path']
    result=verify(args.source);Path('reports/phase11_production_copy_migration.json').write_text(json.dumps(result,indent=2));print(json.dumps({k:v for k,v in result.items() if k!='legacy_tables'},indent=2))
