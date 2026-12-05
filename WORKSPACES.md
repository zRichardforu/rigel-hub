# Persistent Work projects

Projects have stable SQLite IDs, names, descriptions, isolated workspace directories, job associations, file metadata, actor-labelled checkpoints and registered artifacts. Storage is separate from Chat uploads and artifacts.

## Files and editor

The locally hosted CodeMirror 6 bundle supports C++/Python/JavaScript/TypeScript/JSON/Markdown highlighting, search, undo and line numbers. The inspector exposes real file paths, creation/edit/save, rename/move/delete, filename search, diff previews, downloads and Python execution through Podman. Unsaved changes are indicated. SHA-256 preconditions reject stale saves with HTTP 409; a changed file must be reloaded or reviewed. User and agent changes have distinct checkpoint/event actors. Plain textarea fallback remains available if the editor bundle fails to load.

The API uses directory file descriptors with O_NOFOLLOW for every path component. Traversal, absolute paths, symlinks, hardlinks and special files are rejected. File writes use a temporary sibling, fsync and atomic replacement. Server-managed commands and editor writes share a project operation lock. Background container processes can still change files; snapshot consistency checks detect changes during capture, and external writers outside the operation lock are not transactional editor clients.

## Imports and exports

ZIP, TAR.GZ/TGZ and multiple browser files/directories import into new projects. Relative paths are retained. The importer validates counts, sizes, compression ratios, duplicate paths and file/directory collisions, and rejects links, encrypted ZIPs and special members. Failed imports remove the new project. Uploads into existing projects refuse overwrite. Upload bytes are bounded by server.max_upload_bytes; expanded files and workspace size use Work storage budgets.

Project duplication copies a verified snapshot into a new stable project. Export opens actual workspace files, writes ZIP, reopens it, checks member names/CRCs and verifies each member's SHA-256 before registration. Downloads use registered artifact IDs and check stored length/hash. Project deletion requires the project ID as explicit confirmation, refuses active jobs and stops only the project's container.

## Checkpoints and restoration

Snapshots use immutable SHA-256 content blobs and a manifest of relative paths, hashes, sizes and executable bits. Unchanged bytes are reused across checkpoints. Snapshot records include job execution state, durable messages, pending calls, tool/test results and actor. Checkpoints occur at tool boundaries, Chat interruption, manual requests, imports and user edits. List responses provide summaries rather than full model context or large manifests.

Restore verifies every blob into a staging directory before replacing the workspace; a failed verification leaves the current workspace intact. The container is stopped before restore, active jobs must be paused/cancelled, current files are checkpointed first, and a matching job's state is restored as paused for explicit resume. No KV-cache restoration is claimed.

Aggregate live-workspace limits are monitored rather than filesystem hard quotas. CAS blob history currently has no global garbage collector or storage quota; operators must monitor free space. Empty directories are not represented in snapshot/export manifests. Old execution-state-only records cannot restore files. See VALIDATION.md for executed checks and live-model results.

TAR extended metadata is bounded before standard-library processing:64KiB per extended header,16 consecutive metadata headers, plus bounded total headers. Unsupported special types are rejected before processing. Nested static editor modules revalidate on page loads; page asset versions hash actual asset contents.
