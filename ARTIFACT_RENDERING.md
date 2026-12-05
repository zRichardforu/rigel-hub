# Artifact Generation, Document Verification & Rendering

## Supported Generated Formats
- **Source & Build Files (`create_file`, UTF-8):** `.txt`, `.md`, `.log`, `.c`, `.cpp`, `.h`, `.hpp`, `.py`, `.js`, `.ts`, `.html`, `.css`, `.yaml`, `.yml`, `.toml`, `.ini`, `.xml`, `.sh`, `.sql`, `.csv`, `.tsv`, `.cmake`, plus extensionless `Makefile`, `Dockerfile`, `Jenkinsfile`.
- **Verified Office / OpenDocument Formats (`requirements-documents.txt`):**
  - `.xlsx` (`openpyxl` — formula-free data types enforced; reopened read-only to verify row/column limits and reject `data_type == 'f'`)
  - `.docx` (`python-docx` — reopened via `Document`)
  - `.pdf` (`reportlab` with DejaVuSans Unicode + line wrapping — reopened via `pypdf.PdfReader(strict=True)`)
  - `.pptx` (`python-pptx` — JSON slide specs or `---` markdown sections; reopened via `Presentation` confirming `>= 1` slide)
  - `.odt` & `.ods` (`odfpy` — reopened via `odf.opendocument.load`)
- **Archives (`export_files` & uploads):** `.zip`, `.tar.gz` validated against path traversal, symlinks, encryption, entry counts (`<= 64`), and compression bombs (`<= 16 MB`).

## Plotting & Bubblewrap Sandbox Fixes
- **`plt.savefig` + `plt.show()` Deduplication (`infrastructure/sandbox/runner.py`):** Tracks figures explicitly saved via `plt.savefig` / `Figure.savefig` inside `/tmp` or `/tmp/rigel_plots` so `_rigel_show()` and the final open-figure pass do not emit duplicate PNG artifacts for the same chart.
- **Multi-Plot Filename Disambiguation (`backend/tools/math_tools.py`):** `_persist_artifacts` assigns distinct sequential filenames (`plot_1.png`, `plot_2.png`) across multiple plot calls in a turn so both downloads render distinctly in UI and model context.
- **Asymptote / Pole Masking (`plot_function`):** Steep opposite-sign discontinuities (such as `tan(x)`) insert `np.nan` breaks and clamp extreme y-ranges instead of drawing false vertical lines.

## Multi-Attachment & Retrieval Pipeline
- Database schema v5 supports `image`, `document`, `audio`, `archive`, and `video` attachments.
- Multiple uploaded images, multiple code/text/Office files, archives (`.zip`/`.tar.gz` safe manifest + UTF-8 text snippets), audio, and video metadata (with explicit `ffmpeg`/frame-decoding limitation notice when `ffprobe` is absent) inject deterministically into the current turn via `ContextManager.build_prompt_messages(..., pending_doc_ids=...)` alongside FTS5 chunk indexing.
- `GET /api/conversations/{cid}/export?format=markdown` renders attachments, executed tool calls, verified artifact download links (`/api/artifacts/{id}?download=1`), and web sources in exact message order.


## Work artifacts (2026-12-03)

Work stores immutable artifact copies separately from Chat temporary artifacts. export_project builds a ZIP, reopens it, checks CRC and verifies file hashes before registration. register_artifact validates a real workspace file. Authenticated downloads enforce ownership and registered size/hash. The editor and autonomous runner share this service. Completion can export verified files without another model summary turn; missing source is never invented. Links are generated from registered Work artifact IDs; model-authored download URLs are stripped.

Project snapshots store deduplicated content hashes and are separate from user-facing exports. Restoring a checkpoint does not silently mutate previously registered downloads. See WORKSPACES.md for import/export limits and snapshot semantics.
