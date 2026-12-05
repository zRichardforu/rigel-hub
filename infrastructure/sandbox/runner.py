"""Isolated sandbox runner executed inside Docker or Bubblewrap namespaces.

Reads a JSON payload from stdin:
{
  "code": "...",
  "memory_mb": 384,
  "cpu_s": 15,
  "max_output_chars": 12000,
  "stateful": false
}
Enforces rlimits, executes user/AI code in restricted globals, captures stdout/stderr,
collects Matplotlib figures (including repeated plt.show calls) and generated
data/image artifacts (PNG, JPEG, SVG, CSV, JSON, TXT, MD), and emits a single
JSON line after marker.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import pickle
import resource
import sys
import time
import traceback
from pathlib import Path

os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

MARKER = "\n__RIGEL_SANDBOX_JSON__:"
PLOTS_DIR = Path("/tmp/rigel_plots")
TMP_ROOT = Path("/tmp")
SESSION_FILE = Path("/session/state.pkl")
MAX_BINARY_ARTIFACT_BYTES = 2_000_000
MAX_TEXT_ARTIFACT_BYTES = 512_000
MAX_ARTIFACTS = 8
TEXT_EXTS = {".svg", ".csv", ".json", ".txt", ".md", ".log", ".c", ".cpp", ".h", ".hpp", ".py", ".js", ".ts", ".html", ".css", ".yaml", ".yml", ".toml", ".ini", ".xml", ".sh", ".sql", ".tsv", ".cmake"}
EXACT_TEXT_FILENAMES = {"Makefile", "Dockerfile"}
ALLOWED_EXTS = TEXT_EXTS | {".png", ".jpg", ".jpeg", ".xlsx", ".docx", ".pdf", ".pptx", ".odt", ".ods", ".zip", ".gz"}
IGNORED_TMP_NAMES = {"matplotlib", "rigel_plots", "__pycache__", "session"}


def _apply_limits(memory_mb: int, cpu_s: int) -> None:
    try:
        cpu = max(1, int(cpu_s))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    except Exception:
        pass
    try:
        mem_bytes = max(128, int(memory_mb)) * 1024 * 1024
        # Address space limit needs headroom for OpenBLAS/NumPy virtual mappings
        as_bytes = max(mem_bytes * 3, 1536 * 1024 * 1024)
        resource.setrlimit(resource.RLIMIT_AS, (as_bytes, as_bytes))
    except Exception:
        pass
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
    except Exception:
        pass


def main() -> int:
    raw = sys.stdin.read()
    req = json.loads(raw)
    code = str(req.get("code") or "")
    memory_mb = int(req.get("memory_mb") or 384)
    cpu_s = int(req.get("cpu_s") or 15)
    max_chars = int(req.get("max_output_chars") or 12000)
    stateful = bool(req.get("stateful"))

    PLOTS_DIR.mkdir(parents=True, exist_ok=True)
    Path("/tmp/matplotlib").mkdir(parents=True, exist_ok=True)

    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd
    import scipy
    import sympy as sp

    # Enforce rlimits around the untrusted execution payload itself so font/C-extension
    # initialization cannot exhaust a short CPU cap under host load.
    _apply_limits(memory_mb, cpu_s)

    preexisting_tmp: dict[str, tuple[int, int]] = {}
    for entry in TMP_ROOT.iterdir():
        if entry.is_file():
            try:
                st = entry.stat()
                preexisting_tmp[entry.name] = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                pass

    artifacts: list[dict[str, str]] = []
    seen_hashes: set[str] = set()
    explicitly_saved_figs: set[int] = set()
    show_seq = 0

    from matplotlib.figure import Figure as _MplFigure

    _orig_plt_savefig = plt.savefig
    _orig_fig_savefig = _MplFigure.savefig

    def _is_collected_image_target(fname: object) -> bool:
        if not isinstance(fname, (str, os.PathLike)):
            return False
        try:
            p = Path(fname)
            rp = p if p.is_absolute() else (Path.cwd() / p)
            rp_s = str(rp)
            if not (rp_s.startswith(str(TMP_ROOT)) or rp_s.startswith(str(PLOTS_DIR))):
                return False
            return p.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg"}
        except Exception:
            return False

    def _wrapped_plt_savefig(fname: object, *args: object, **kwargs: object):
        fig = plt.gcf()
        res = _orig_plt_savefig(fname, *args, **kwargs)
        if _is_collected_image_target(fname):
            explicitly_saved_figs.add(fig.number)
        return res

    def _wrapped_fig_savefig(self: object, fname: object, *args: object, **kwargs: object):
        res = _orig_fig_savefig(self, fname, *args, **kwargs)
        if _is_collected_image_target(fname):
            fnum = getattr(self, "number", None)
            if fnum is not None:
                explicitly_saved_figs.add(int(fnum))
        return res

    plt.savefig = _wrapped_plt_savefig
    _MplFigure.savefig = _wrapped_fig_savefig

    def _capture_figure(fig: object, filename: str) -> None:
        nonlocal show_seq
        fnum = getattr(fig, "number", None)
        if fnum is not None and int(fnum) in explicitly_saved_figs:
            return
        if len(artifacts) >= MAX_ARTIFACTS:
            return
        if not getattr(fig, "axes", None):
            return
        buf = io.BytesIO()
        _orig_fig_savefig(fig, buf, format="png", dpi=150, bbox_inches="tight")
        raw_png = buf.getvalue()
        if len(raw_png) > MAX_BINARY_ARTIFACT_BYTES or not raw_png.startswith(b"\x89PNG\r\n\x1a\n"):
            return
        digest = hashlib.sha256(raw_png).hexdigest()
        if digest in seen_hashes:
            return
        seen_hashes.add(digest)
        show_seq += 1
        artifacts.append(
            {
                "filename": filename or f"plot_{show_seq}.png",
                "data_b64": base64.b64encode(raw_png).decode("ascii"),
            }
        )

    def _rigel_show(*_args: object, **_kwargs: object) -> None:
        for fig_num in plt.get_fignums():
            if len(artifacts) >= MAX_ARTIFACTS:
                break
            _capture_figure(plt.figure(fig_num), f"plot_{show_seq + 1}.png")

    plt.show = _rigel_show

    env: dict = {
        "__name__": "__main__",
        "np": np,
        "numpy": np,
        "sp": sp,
        "sympy": sp,
        "scipy": scipy,
        "pd": pd,
        "pandas": pd,
        "plt": plt,
        "PLOTS_DIR": str(PLOTS_DIR),
    }

    if stateful and SESSION_FILE.parent.is_dir() and SESSION_FILE.is_file():
        try:
            saved = pickle.loads(SESSION_FILE.read_bytes())
            if isinstance(saved, dict):
                env.update(saved)
        except Exception:
            pass

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    ok = True
    error_text = ""
    started = time.monotonic()

    try:
        compiled = compile(code, "<rigel_math>", "exec")
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            exec(compiled, env, env)
    except Exception:
        ok = False
        error_text = traceback.format_exc()

    duration_ms = round((time.monotonic() - started) * 1000.0, 2)

    # Capture any remaining open figures that weren't snapshot inside plt.show()
    for fig_num in plt.get_fignums():
        if len(artifacts) >= MAX_ARTIFACTS:
            break
        _capture_figure(plt.figure(fig_num), f"plot_{fig_num}.png")
    plt.close("all")

    # Collect generated files written to PLOTS_DIR or /tmp cwd
    candidate_files: list[Path] = []
    def _allowed_path(p: Path) -> bool:
        if p.name in EXACT_TEXT_FILENAMES:
            return True
        if p.name.lower().endswith(".tar.gz"):
            return True
        return p.suffix.lower() in ALLOWED_EXTS and p.suffix.lower() != ".gz"

    for p in sorted(PLOTS_DIR.rglob("*")):
        if p.is_file() and _allowed_path(p):
            candidate_files.append(p)
    for entry in sorted(TMP_ROOT.iterdir()):
        if not entry.is_file() or entry.name.startswith(".") or entry.name in IGNORED_TMP_NAMES:
            continue
        if not _allowed_path(entry):
            continue
        try:
            st = entry.stat()
            prev = preexisting_tmp.get(entry.name)
            if prev is None or prev != (int(st.st_mtime_ns), int(st.st_size)):
                candidate_files.append(entry)
        except OSError:
            continue

    used_names = {a["filename"] for a in artifacts}
    for p in candidate_files:
        if len(artifacts) >= MAX_ARTIFACTS:
            break
        ext = p.suffix.lower()
        max_bytes = MAX_TEXT_ARTIFACT_BYTES if ext in TEXT_EXTS else MAX_BINARY_ARTIFACT_BYTES
        try:
            raw_bytes = p.read_bytes()
        except OSError:
            continue
        if not raw_bytes or len(raw_bytes) > max_bytes:
            continue
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        out_name = p.name
        if out_name in used_names:
            out_name = f"{p.stem}_{len(artifacts) + 1}{p.suffix}"
        used_names.add(out_name)
        artifacts.append(
            {
                "filename": out_name,
                "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
            }
        )

    if stateful and SESSION_FILE.parent.is_dir():
        keep: dict = {}
        for k, v in env.items():
            if k.startswith("_") or k in ("np", "numpy", "sp", "sympy", "scipy", "pd", "pandas", "plt", "PLOTS_DIR"):
                continue
            try:
                pickle.dumps(v)
                keep[k] = v
            except Exception:
                continue
        try:
            SESSION_FILE.write_bytes(pickle.dumps(keep)[:2_000_000])
        except Exception:
            pass

    payload = {
        "ok": ok,
        "exit_code": 0 if ok else 1,
        "duration_ms": duration_ms,
        "stdout": stdout_buf.getvalue()[:max_chars],
        "stderr": (stderr_buf.getvalue() + ("\n" + error_text if error_text else ""))[:max_chars],
        "artifacts": artifacts,
    }
    sys.stdout.write(MARKER + json.dumps(payload) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
