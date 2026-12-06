# Phase 12 current implementation

Notebook adds three desktop panels and mobile tabs using the shared theme. Library selection remains an authenticated overlay. Citations open passage/location dialogs; advanced retrieval diagnostics use details panels. Flashcards flip/navigate, quizzes accept answers and score, saved materials reopen/export. Memory has an explicit management dialog. No Audio/Video Overview or Whiteboard placeholders are shown.

# Current v0.2 Alpha release

v0.2 Alpha has actual Chromium acceptance at all six required sizes, plus desktop/mobile Inspector, editor/terminal, Sources/Outputs, checkpoint Changes, raw diagnostics export and light/dark/system captures. Model evidence/profiles load after authentication. Expanded normal activity shows stdout/stderr without raw internal JSON. Screenshots are in reports/ui/phase11; original reference-image comparison is not claimed.

---

## Historical detail and earlier evidence

# UI / UX Architecture — Rigel AI Hub

## 3-Part Responsive Workspace (`frontend/`)

1. **Left Navigation Sidebar (`aside.sidebar`)**:
   - Conversation creation (`New chat`), instant title/history search (`#conv-search`), rename/delete actions.
   - Footer linking to private Search with live health status dot (`#search-status-dot`), theme cycler (`#theme-btn`), Settings (`#settings-btn`), and Sign out (`#logout-btn`).
   - Collapses cleanly on desktop and slides as a scrim-backed drawer on viewports `<= 768px`.
2. **Main Conversation Workspace (`main.main`)**:
   - **Header**: Sidebar toggle, capability-oriented model selector (`Everyday`, `Coding`, `Advanced`, `Balanced`, `Think Mini`, `Instant`) without raw quantization clutter, live model load progress pill with **Cancel** button (`#model-load-bar` / `#cancel-load-btn`), search online/offline indicator (`#search-status-chip`), Artifacts drawer button (`#drawer-toggle-btn`), and conversation menu (`#menu-dots-btn`).
   - **Smart Scrolling**: Tracks user scroll offset (`state.userScrolledUp`). Manual scrolling up during generation or after completion preserves exact scroll position across `openConversation(..., { preserveScroll: true })` and displays the floating `Latest` jump button (`#scroll-bottom-btn`).
   - **Composer**: Multi-file attachment & audio recorder strip, expanding textarea (`16px` mobile font preventing Safari/Android auto-zoom, full-width top row on narrow `<= 768px` screens), capability-filtered reasoning selector, mic button, and `Send`/`Stop` control.
3. **Optional Right Artifact Inspector Drawer (`aside#inspector-drawer`)**:
   - Hidden until artifacts exist and opened (`Preview` / `Inspect` / `Artifacts (N)`).
   - Displays PNG/JPEG/SVG visual plots with zoom (`-`, `100%`, `+`) & download, parsed **CSV tables** via `/api/artifacts/{id}/preview`, formatted JSON/Markdown/text previews, and dimensions/size metadata.
   - Companion fullscreen Lightbox modal (`#lightbox`) with zoom and download controls.

## Markdown, KaTeX, and Offline Assets

- All JS/CSS assets (`marked.umd.js`, `purify.min.js`, `katex.min.js`, `highlight.min.js`, `katex.min.css`, KaTeX fonts, `github*.min.css`) are locally bundled under `frontend/vendor/` with zero external CDN requests.
- `render.js` wraps tables in scrollable `.table-wrap` containers, styles horizontal `.katex-display` overflow cleanly on `360px` mobile screens, and strips hallucinated non-existent relative `<img>` tags (`sandbox/...`) or external tracking images.

## Mobile Responsive Verification

Verified via headless Chromium Playwright tests across viewports `360x780`, `390x844`, `412x915`, `768x1024`, and `1280x820` with zero horizontal overflow (`scrollWidth <= clientWidth`), readable multi-row mobile composer layout, and zero JavaScript page errors.


## Phase 7 attachment changes (2026-12-03)

Existing themes, responsive Chat, user scrolling and Artifact Inspector remain. Added multi-file drag/drop on the composer, per-file XHR upload progress, bounded client size errors, individual accessible removal labels and prevention of message submission while upload requests remain pending. Images/audio/document previews and structured multi-artifact cards reuse existing components. Uploads are associated with their captured conversation, not whichever conversation is active after a request resolves.

JavaScript syntax checks pass; real browser launch is blocked here, so all viewport, touch, virtual-keyboard and drag/drop acceptance is pending. Phase 7D Chat/Work navigation and later Canvas/Library interfaces have not been built. The Sites local-only workflow was used; nothing was published or synchronized externally.


## Work continuation (2026-12-03)

The Work terminal now consumes actual NDJSON stdout/stderr streams and exposes Stop project processes. Logs distinguish user and agent activity. The file editor remains pending. Prior responsive coverage is historical until the current terminal changes are rerun in Chromium.

## Persistent Work inspector

The Files panel now uses actual project APIs and the offline CodeMirror 6 bundle (approximately 749 KiB, with retained license notices and reproducible npm package lock/source). It supports syntax highlighting, file creation/save, conflict detection, rename/move/delete, diff previews, search, downloads and container Python execution. Unsaved changes warn before navigation. The inspector and project toolbar expose verified ZIP export, duplication, checkpoints and restore. Agent file-change events refresh clean editors and warn when unsaved edits exist. Test-result events populate Results with actual exit codes/output. Execution budget fields show effort defaults and accept per-job overrides.

Real Chromium checks exercised the editor at 360x780, 390x844, 412x915, 768x1024 and 1280x820, including save and external-change conflict. A test harness wait expression initially conflicted with the existing CSP; it was corrected to use locator assertions. Production CSP was not weakened.

## Phase11 Library and Work v0.2 source changes

Work launcher uses a centered composer and retains project/file/import actions with an actual Library picker. Model and effort controls use searchable keyboard popovers; Work uses GGUF identity while Chat aliases remain friendly. Conversation shows user task/followups, actual collapsible tool actions, file changes and outputs; technical JSON is under Activity. Inspector supports Outputs/Sources/Files/Terminal/Changes/Activity with persisted collapse/width. File/project management extras are in More; destructive confirmations remain. Followups use multiline input, file/Library selection and durable queued/delivered status. Separate conversation title is editable.

Library shares theme tokens, typography, buttons, preview and attachment patterns. It offers directory uploads, list/grid, folders, filters/search, tags/favourites/trash, selection, versions and exact downloads. Browser text edits cannot overwrite from truncated previews. Current mobile layouts and custom selector semantics require real Chromium verification. `tests/test_phase11_browser.py` prepares screenshots at360x780,390x844,412x915,768x1024,1280x820,1920x1080; it has not passed in this restricted environment. Reference screenshots were not attached to this session; no claimed visual comparison or physical-device verification.

Follow-up composer now includes model/effort popovers for permitted continuations and actual file/Library attachments. Model/effort changes are disabled while a job is active. A completed-job instruction opens a new continuation; old result/history remain intact. Backend inference stages use request start/first delta/completion; raw timing counters stay in Activity, without exposing private reasoning or fabricated progress percentages.
