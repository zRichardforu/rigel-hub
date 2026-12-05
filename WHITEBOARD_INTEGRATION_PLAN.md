# Phase 13: preserve and integrate the existing Whiteboard

Primary source: `/home/richard/Desktop/rigelcpp/Whiteboard.zip`, inspected2026-12-04, SHA-256 `ec09f13c4377b7a9e8e303983acc45aece43780ef754e73bb187078a4e1c8e5a`. Archive unchanged. Source-only inspection copies reside in `/tmp/rigel-prototype-inspection/whiteboard`; no prototype code was executed or redesigned.

## Actual standalone implementation

`main.py` is a small Flask app: `/` renders `templates/index.html`; `/gallery` lists PNGs in saved/; `/saved/<filename>` serves them. The startup block uses port5000,host0.0.0.0,debug=True. `installation.bat` is a Windows launcher; requirements.txt is empty in this archive although Flask is imported. The standalone frontend is plain ES modules, HTML/CSS and Canvas2D, not React or an external whiteboard framework. Preserve templates, palette, toolbar/sidebar, grid, inline editing, connectors, selection and slide interactions rather than regenerating them.

`static/js/core.js` stores `frames:[{items:[]}]`, currentFrame, viewport `{zoom,panX,panY}`, selected IDs, styles/settings and transient drawing state. Modules include renderer, interaction, selection, tools, shapes-lib, flowchart, smart-draw, connectors, slides, clipboard, inline-editor, presets and settings. Objects include pen strokes, shapes, text, sticky notes, quizzes, tables, images and connectors. Image paste in clipboard.js reads a data URL and stores image src; renderer maintains image resources. Existing boards do not have a durable authenticated versioned serialization contract in this standalone server.

Undo/redo is array history in core.js (`undoStack`,`redoStack`,MAX_UNDO500); undo/redo uses getItems().slice() and restores arrays, then prunes selection/redraws. It is not a transaction log or durable crash recovery. Audit nested object mutation/clone semantics before adding autosave. Settings and presets use localStorage keys whiteboard.settings and whiteboard.presets. Do not assume board content itself is persisted by those keys.

`export.js` builds a viewport PNG and calls POST /api/save. It also builds DOCX paragraph/image/table/quiz blocks and XLSX table sheets, calling export APIs. **Those POST routes are absent from this main.py**, so frontend export intent is not proof of working server export. Gallery serves existing PNGs only. PDF/document placement is not a verified native feature; implement attachment placeholders/viewer integration without claiming the prototype already renders PDFs.

A different whiteboard exists inside koboldrag_platform/python_src/ui/whiteboard.py: Flask/SocketIO, action dispatch, board JSON serialization and filesystem persistence, default7862. It may supply reusable serialization/action ideas, but has a different object model and is not authority for the standalone visual design. Do not merge the two models blindly.

## Concrete integration sequence

1. Capture standalone desktop/mobile light/dark visual and interaction baselines on a permitted host, recording original source hashes. Resolve missing Flask dependency and export routes in an isolated copy, preserving the original archive.
2. Mount the existing assets/modules within the authenticated Hub. Port5000 and debug/public bindings must not become a new exposed production service. Adapt root-relative URLs and theme tokens without replacing layout or tools.
3. Define board schema1 containing frames, serializable object data, viewport and settings. Exclude DOM/Image instances and transient drag/history state. Implement migration adapters with original fixture round trips. Validate object limits, text lengths, positions, connector targets and image dimensions.
4. Store board JSON as immutable Library versions with optimistic current-version checks; preserve board ID independently of title. Autosave edits as explicit debounced versions/checkpoints, with conflict recovery, not last-writer-wins. Undo/redo remains local interaction history; persisted save/version history is separate.
5. For images/documents store `{reference_id,item_id,version_id,blob_hash,mime,placement}`. Register owner-scoped `whiteboard` references via Library. Materialize data URLs once into Library and replace only after hash-verified upload. Resolve authenticated downloads at render time; never embed an entire duplicate image in every board revision. Keep a portable export option that intentionally packages referenced bytes.
6. Implement PNG export through verified Hub artifact registration; adapt the existing DOCX/XLSX block collectors to Hub file adapters. Verify actual output contents. Any imported HTML/SVG remains inert/sanitized; no external image URL fetch without existing SSRF/network policy.
7. Validate full object fidelity, image/version retention after Library rename/trash/deletion, undo/redo after autosave, connector/slide copy/paste, restart and conflict recovery. Compare new screenshots against the captured original design at required sizes. Actual host/device verification is still pending.

Phase11 supplies exact-version references, downloads, bounded previews and source descriptors. It does not import board UI, add full board serialization or implement Whiteboard frontend integration. Neither original archive was rewritten, moved or deleted.
