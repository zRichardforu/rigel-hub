# Current v0.2 Alpha behavior

The current verified implementation and remaining limits are in reports/phase11_release_report.md and KNOWN_LIMITATIONS.md. Production metadata migration has been applied after a consistent pre-v7 backup; no original content files were moved or deleted. Earlier pending/blocked statements below are historical design notes, superseded by this release.

# Existing data compatibility and explicit registration

No automatic production content migration, original-file removal or destructive cleanup is performed. Existing Chat downloads/history, Work project files/exports/checkpoints and Work CAS keep their previous paths and IDs. SQLite migration7 creates additive Library metadata; Work gets a title field separate from goal/project/ID. Use normal consistent SQLite backups before deployment. Tests use fresh temporary databases/fixtures.

`POST /api/library/migration/register?dry_run=true` accepts `{component:"chat_attachment"|"chat_artifact",source:"legacy ID"}`. Only the configured legacy Chat owner may register its global IDs. Managed root and symlinks are checked; original file SHA-256 is streamed and compared with legacy metadata. Dry-run reports eligibility/hash/size without creating a Library item. Explicit dry_run=false copies into Library CAS and records library_imports `(owner,component,source,item,hash)`. Original downloads remain unchanged. Deterministic legacy names allow restart reconciliation between successful finalization and recording the migration result. Already-registered source/hash returns the same item. Changed legacy bytes return409 instead of silently reusing evidence.

Manual Save-to-Library on Chat/Work artifact cards is also source-registered; repeat requests return the existing saved item where available. Collisions from unrelated sources return409 and never overwrite another file. Workspace file publishing is an explicit new logical snapshot, with independently editable Work state. Work exports remain unverified for task completion even when ZIP structure/hash has been verified.

Library-to-Chat uses a retained immutable reference and existing attachment/context tables. Its download resolver handles that reference before the legacy uploads-root check. Library blob paths are outside legacy deletion roots, so conversation cleanup does not unlink shared Library bytes. References are currently retained conservatively after conversation/project removal; automatic reference lifecycle release is pending. This may retain data, never destroy another consumer's bytes.

Library Work import uses existing owner checks, operation lock, path checks and safe importer; containers receive only chosen workspace copies. Existing entire Work project histories are **not** automatically registered. Register selected files/exports explicitly. No production blanket import was run in this session. Future Notebook/Whiteboard must use exact-version references and ownership, not direct filesystem paths.

Tests cover idempotent restart registration, original-file preservation, changed-source refusal, downloaded hashes, stable attachment bytes after replacement, reference retention through logical deletion and schema restart. A complete production binary backup/restore rehearsal and interrupted migration process kill test remain host acceptance work.
