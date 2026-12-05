# Tool Calling & Agent Orchestration Architecture

## Centralized Runtime Pipeline (`backend/runtime/`)
All user turns requiring computation, visualization, file generation, or web retrieval traverse a shared, UI-agnostic pipeline reusable across Chat and future Work runtimes:

`User Request -> Context Resolver -> Intent Router -> Model Capability Profile -> Tool Execution Controller -> Sandbox/Tool Validation -> Completion Validator -> Artifact Registration -> SSE & Persistence`

### Key Modules
- **[`backend/runtime/context_resolver.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/runtime/context_resolver.py)**: Resolves EN and RU follow-ups against the relevant recent turn and `PendingTaskState` without resurrecting unrelated older tasks (`"Use your tool and give me visualisation. Not code"`, `"Make them separate"`, `"Do the same for ..."`, `"Не код, а сам график"`, `"Сделай два отдельных изображения"`, `"Теперь сохрани это в файл"`).
- **[`backend/runtime/state.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/runtime/state.py)**: Tracks `PendingTaskState` (`task_kind`, `requested_functions`, `figure_count`, `separate_figures`, `output_formats`, `requested_filenames`, `execution_mandatory`, `remaining_deliverables`) and extracts multiple plot targets (`y = x^2 and y = x^3`).
- **[`backend/runtime/controller.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/runtime/controller.py) & [`events.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/runtime/events.py)**: Separates proposed, validated, executing, succeeded, failed, and rejected tool lifecycles; emits `exec_state` SSE transitions with clean user-facing labels (`Preparing`, `Running Python`, `Creating visualization`, `Generating file`, `Searching`, `Verifying result`, `Completed`, `Failed`); records secret-redacted `ExecutionDiagnostics`.
- **[`backend/runtime/completion_validator.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/runtime/completion_validator.py)**:
  - Rejects unparsed pseudo-tool prose (`Calling tool: create_file(...)`, `<rigel_tool>`, `<tool_call>`) and unbacked claims (`I executed python` / `generated ... image files`) unless verified execution records and registered files exist.
  - Verifies expected artifact counts (e.g. two independent PNGs), filenames (`main.cpp`, `CMakeLists.txt`), or search evidence.
  - Performs bounded recovery retries on missing deliverables and surfaces an explicit failure/honest fallback rather than fabricating output.
- **[`backend/tools/intent.py`](file:///home/richard/Desktop/rigelcpp/rigel.cpp_copy/rigel-hub/backend/tools/intent.py)**:
  - Fixes `"Calc 169**2 using python"`, plural plot keywords (`plots`, `graphs`, `visualisations`), negated code phrases (`"Not code"`, `"не код"`), and explanation negative controls (`"Explain how Matplotlib works."` never forces execution).


## Work tool runtime (2026-12-03)

The Work registry exposes actual file, batch-write, patch, command/Python/test, process, checkpoint, export and artifact tools. The advertised set is scoped to the task. Native schemas are used only with backend-supported tools; textual protocol fallback remains available. Thought text is separated before fallback parsing. Malformed/truncated native arguments are rejected and consumed, with a tool observation requesting a new model decision. No partial payload executes.

The shared controller validates calls; durable journals record intents/results. Commands and patches execute inside Podman. Uploaded/project content and output remain untrusted. Per-action failure counts prevent a sequence of successful reads from resetting a failed-build budget. Runtime completion requires actual verification, requested files and registered downloads; CMake receives an independent clean build/non-empty CTest audit. Bounded automatic export registers real bytes, never invented source or links. Live model trials are separate from scripted regression fixtures.


2026-12-04 Work template compatibility: a model response starting with a json fence containing exactly name and arguments may invoke a registered, exposed Work tool after normal schema validation/journaling. Following prose is ignored as non-executable text. Preceding explanatory/quoted text, unknown tools, ordinary JSON data and source-code snippets do not qualify. Tool output and uploaded files never enter this adapter directly. Focused tests cover accepted model envelopes and rejected quoted/data examples. This does not alter Chat parsing. Batch source writes allow up to16 entries,2000 characters each, under existing aggregate storage limits.
