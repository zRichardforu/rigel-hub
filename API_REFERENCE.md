# Phase 12 current implementation

Phase12 routes are authenticated under /api/knowledge: notebooks GET/POST; notebooks/{id} GET/PATCH/DELETE (name confirmation); duplicate POST; text POST; folders POST; sources GET/POST/DELETE; sources/{id}/retry and /cancel POST; sources/{id}/index DELETE (ID confirmation, retention checks); search POST; citations/{source}/{chunk} GET; scopes/{chat|work}/{target} GET/PUT; work/{project}/search POST; notebooks/{id}/generate POST; jobs/{id} GET and /cancel POST; outputs/{id}/export GET with md/pdf/docx/csv; outputs/{id}/library POST. Memory keeps /api/memories CRUD and adds PUT /api/memories/control/global. Exact schemas and numeric bounds are in /openapi.json. See NOTEBOOK.md.

# Current v0.2 Alpha release

v0.2 Alpha APIs are host-tested. Development profiles: GET /api/work/development/profiles and PATCH /api/work/projects/{id} with development_profile. Snapshot comparison: GET /api/work/projects/{id}/changes?a=...&b=...&path=.... Activity supports authenticated complete NDJSON export. Library listing also supports kind=file/folder and parent="" for root.

---

## Historical detail and earlier evidence

# API reference

All file/model/conversation operations use existing session authentication and CSRF policy. Single-account authorization semantics are unchanged. Existing `/api` endpoints remain supported. FastAPI exposes the generated OpenAPI schema at `/openapi.json`; inspect actual schemas before writing clients.

## Implemented file foundation

| Method and path | Behavior |
| --- | --- |
| GET `/api/v1/files/capabilities` | Available text/archive formats, optional document dependencies and size/count limits. |
| POST `/api/v1/conversations/{cid}/files` | `{filename, content, message_id?}`; validates content, writes actual bytes, verifies checksum, then registers and returns `{verified, artifact}`. Message association requires an assistant message in that conversation. |
| POST `/api/v1/conversations/{cid}/exports` | `{artifact_ids, filename?}`; makes a verified ZIP or TAR.GZ from that conversation's registered files. No host paths. |
| GET `/api/artifacts/{id}` | Serves registered managed artifact; `?download=1` downloads. RFC 5987 Unicode filename support. Active text/SVG content has sandbox CSP. |
| GET `/api/artifacts/{id}/preview` | Bounded safe metadata and text/CSV/JSON previews. |
| POST `/api/conversations/{cid}/attachments` | Upload one multipart `file`; multiple requests support mixed attachments. Per-file read limit is enforced before validation. |
| GET `/api/conversations/{cid}` | Conversation messages and structured attachment/artifact records, independent of model links. |

Text content is UTF-8. XLSX, when its optional adapter is available, expects content containing a JSON array of rows; strings stay literal, not formulas. DOCX/PDF accept paragraph text. Core text generation and export do not require document libraries. Unsupported/dependency failures return errors without registered fake files.

## Existing model operations

GET `/api/models`, GET `/api/models/status`, POST `/api/models/rescan`, POST `/api/models/load`, POST `/api/models/unload`, POST `/api/models/cancel-load`, POST `/api/models/cancel`, PUT `/api/models/{id}/profile`. Model status now includes `backend_provenance`; flags/markers are capability evidence, not proof of model-specific runtime correctness. Local GPU profiles fail rather than silently switching to CPU. External endpoint provenance is explicitly unmanaged.

Chat continues to use `/api/chat/stream`. Its existing newline-delimited structured stream includes artifact events; it is not standard SSE framing. Inference upstream uses SSE. A future streaming API revision must document framing/versioning explicitly.

Work/jobs/projects/Library/Notebook/Images/Voice/automation/desktop domains are planned; no routes are advertised as implemented for them.


## Work continuation (2026-12-03)

Authenticated Work APIs: GET/POST /api/work/projects; GET/POST /api/work/jobs; GET /api/work/jobs/{id}; GET /api/work/jobs/{id}/events?after_seq=N&format=ndjson (or SSE); POST job pause/resume/cancel/retry/followup; GET /api/work/runtime/status; GET project terminal/logs; POST project terminal/exec, terminal/stream, terminal/stop; GET project processes; POST project processes/{pid}/stop; WebSocket project terminal/ws. All project paths are under /api/work/projects/{id}. Job creation accepts goal, project_id, model_id, thinking_effort and budget overrides.

## Phase 10 project APIs

All paths below start with `/api/work`; authentication, CSRF on mutations and project ownership apply.

- GET/PATCH/DELETE `/projects/{id}`: inspect, rename/describe, delete (JSON confirm=project ID).
- POST `/projects/import`: multipart files plus optional name; accepts archive or relative file paths, always creates a new project.
- POST `/projects/{id}/upload`: multipart relative files; no silent overwrite.
- GET `/projects/{id}/files?query=`: bounded file metadata/filter.
- GET `/projects/{id}/file?path=&download=true`: real file content or download.
- PUT `/projects/{id}/file`: path, content, expected_sha256 (empty for new file); stale edit returns 409.
- DELETE `/projects/{id}/file?path=&expected_sha256=`.
- POST `/projects/{id}/file/move`: path, destination, expected_sha256.
- POST `/projects/{id}/file/diff`: path, content, expected_sha256; unified diff.
- POST `/projects/{id}/duplicate` and `/projects/{id}/export` (returns registered artifact).
- GET/POST `/projects/{id}/checkpoints`: list summaries/create with label.
- POST `/projects/{id}/checkpoints/{checkpoint}/restore`: confirm=checkpoint ID; active jobs must be paused; container stopped; workspace and job state restored.

Workspace snapshot contents remain server managed. Browser event replay supports all durable sequence numbers, including histories beyond a single page.

## Phase11 Library API (implementation, host acceptance pending)

Every route uses the existing cookie authentication/CSRF/origin policy. Errors return `detail.code` for Library-domain failures (e.g.item_not_found,version_conflict,name_collision,file_too_large,storage_limit,confirmation_required); FastAPI parameter validation retains its normal422 structure. IDs/hashes are stable strings; timestamps are Unix seconds. No Library response exposes a managed host path.

| Method and path under `/api/library` | Operation |
|---|---|
| GET `/capabilities`, GET/PUT `/preferences` | Limits, origins and auto-save preference (off by default) |
| GET `/items` | Pagination offset/limit<=200; q,parent,trash,favourite,tag,origin,mime,extension,category,verification,sort,created_after/before |
| POST `/folders` | `{name,parent?}`; nested folders use an existing owned folder ID |
| POST `/upload` | Multipart file,parent?,item?,expected?; replacement requires current version ID |
| GET/PATCH `/items/{id}` | Metadata; name,parent,favourite,tags,trashed |
| GET `/items/{id}/versions` | Immutable history |
| GET `/items/{id}/download?version=...` | Exact content; safe media may request inline=true |
| GET `/items/{id}/preview?version=...` | Lazy bounded preview or explicit unsupported state |
| GET `/items/{id}/source?version=...` | Schema1 exact-version extraction descriptor for future indexing |
| GET `/items/{id}/diff?a=...&b=...` | Bounded UTF-8 unified diff |
| POST `/items/{id}/restore-version/{version}?expected=...` | Restore as new current version |
| DELETE `/items/{id}/versions/{version}?confirmation={version}` | Eligible historical version only; current/referenced protected |
| POST `/items/{id}/copy` | `{name,parent?}`; independent logical file, shared blob |
| DELETE `/items/{id}?confirmation={name}` | Explicit permanent deletion, item must be trashed |
| POST `/download-zip` | `{items:[...]}`; folders expand, collisions rejected, disk-staged output |
| POST `/references` | `{item,version?,component,source}` owner-scoped retention |
| GET `/references/{id}`, GET `/references/{id}/download` | Resolve retained exact source after logical deletion |
| GET `/stats` | Logical/physical/version/cache/trash/temp/dedup statistics |
| POST `/gc?dry_run=true` | Administrator aggregate report; false explicitly collects registered unreferenced blobs |
| POST `/chat/attach` | `{item,version?,conversation_id}`; exact version through existing attachment context |
| POST `/work/import` | `{project_id,item,version?,path?,archive?,job_id?}`; independent mutable copy, safe archive importer |
| POST `/save` | `{component,source,name?,parent?,path?}`; chat_artifact/chat_attachment/work_file/work_export/work_artifact |
| POST `/migration/register?dry_run=true` | Eligible legacy Chat IDs, verified hash, restartable registration, originals retained |

Work additions: `GET /api/work/projects/{id}/environment`; `PATCH /api/work/jobs/{id}/title` with `{title}`; job detail includes backend timing. Normal conversation events are transformed by frontend; raw events stay in existing persistent stream. See WORK_V02_RUNTIME.md for budget semantics and limitations. Source descriptors/citations are interfaces, not an implemented Notebook or semantic retrieval pipeline.

Follow-up body additionally supports optional model_id/thinking_effort. Active execution rejects changing them; paused/completed contexts create a distinct continuation. A normal terminal follow-up also creates a new bounded job and returns its job ID, preserving the original result. A paused job's normal instructions remain queued for explicit resume. Source descriptor index keys include MIME/extension parser identity as well as blob and extraction configuration.
