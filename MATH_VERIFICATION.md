# Mathematical, Scientific & Code Verification — Rigel AI Hub

## Symbolic & Numerical Verification Tools (`backend/tools/math_tools.py`)

All math, physics, and Python tools execute inside an isolated sandbox (`SandboxExecutor`: Bubblewrap Linux namespaces when Docker is unavailable or unbuilt) and return structured JSON containing `method`, `verification: {performed, passed, method}`, and `warnings`:

1. **`calculate(expression)`**:
   - Symbolic simplification via SymPy (`parse_expr` with implicit multiplication and `^ -> **` transform).
   - Cross-checks simplified vs direct 16-digit `sp.N(..., 16)` numeric evaluation (`rel_tol = 1e-9`) and detects non-finite results (`oo`, `-oo`, `zoo`, `nan`).
2. **`solve_equation(equation, variables=...)`**:
   - Parses single equations (`=`) or `;`-separated systems symbolically via `sp.solve`.
   - **Domain / singularity filtering**: Computes simplified denominator fractions and automatically excludes extraneous roots yielding zero denominators (`warnings` records any excluded root).
   - **Back-substitution check**: Evaluates residuals `(lhs - rhs).subs(sol)` across every equation (`tol = 1e-8`).
3. **`differentiate(expression, variable="x", order=1)`**:
   - Symbolic differentiation `sp.simplify(sp.diff(f, v, order))`.
   - Independent central finite-difference numerical check `(f(x0 + h) - f(x0 - h)) / (2h)` (`h = 1e-6`) for single-variable first derivatives (`tol = 1e-5`).
4. **`integrate(expression, variable="x", bounds=None)`**:
   - **Definite integrals (`bounds=[a, b]`)**: Cross-checks exact SymPy definite integral against `scipy.integrate.quad` (`abs_diff <= max(1e-5, abs(err) * 20)`).
   - **Indefinite integrals**: Differentiates the antiderivative symbolically (`sp.diff(sym_res, v) - f == 0`) to confirm exact inverse recovery.
5. **`matrix_operation(operation, matrices)`**:
   - Supports `det`, `inv`, `eigen`, `solve`, `rank`, `rref`, `svd`, `multiply`.
   - Verifies each result via direct identities (`sympy vs numpy` agreement on `det`/`rank`/`multiply`; matrix norms `||A * A^-1 - I||`, `||A*v - lambda*v||`, `||A*x - b||`, and `||U*diag(S)*V^T - A||`).
6. **`physics_calculate(formula, inputs)`**:
   - Supported formulas: `kinetic_energy`, `potential_energy`, `force`, `work`, `ohms_law`, `unit_convert`.
   - Uses `pint` when installed, falling back to `sympy.physics.units` (`su.convert_to`) covering SI base/derived EN+RU units (`kg`, `g`, `m/s`, `km/h`, `mph`, `J`, `kJ`, `N`, `W`, `Pa`, `V`, `A`, `Ohm`, etc.).
   - Enforces dimensional compatibility (e.g., rejects incompatible `kg -> m` conversions) and emits structured `given`, `assumptions`, `governing_equation`, and `computed_results`.
7. **`plot_function(expression, domain, title, kind)`**:
   - Evaluates formulas in NumPy/SymPy inside Bubblewrap/Docker, renders clean Matplotlib plots, validates PNG magic bytes + dimensions via Pillow, and serves images cleanly over `/api/artifacts/<id>`.

## Sandbox Auto-Detection Fix

`SandboxExecutor.detect_backend()` (`backend/tools/sandbox.py`) checks `docker image inspect <docker_image>` in `"auto"` mode (cached for 30s) rather than assuming `shutil.which("docker")` implies an accessible daemon or built `rigel-math` image. On hosts where `/var/run/docker.sock` denies non-root access or Docker is absent, `"auto"` falls back immediately to Bubblewrap (`bwrap --unshare-all --die-with-parent --new-session`).

## Bounded Python Self-Correction & Response Grounding

- On `code_execution` or complex Tier C errors from `python_execute`, `backend/api/chat_stream.py` allows up to `cfg.tools.self_correction_retries` (default `2`) model repair iterations, injecting explicit stderr diagnostics while blocking identical failing script retries via `ToolContext.failed_code_hashes`.
- Every verified tool output is summarized cleanly into the prompt (`_format_deterministic_note`) and recorded alongside `orchestration.verification` in SQLite (`messages.orchestration_meta_json`).
