"""Content based receipts tying local binaries and shared libraries to original sources."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

SOURCE_DIRS = ("src", "include", "ggml", "common", "tools", "vendor", "cmake", "ui", "scripts")
SOURCE_SUFFIXES = {".c", ".cpp", ".h", ".hpp", ".cc", ".cxx", ".hxx", ".inc", ".in", ".cmake", ".comp", ".glsl",
                   ".S", ".s", ".asm", ".m", ".mm", ".metal", ".cu", ".cuh", ".sycl", ".wgsl", ".cl", ".def",
                   ".py", ".sh", ".json", ".ts", ".js", ".svelte", ".css", ".html"}
_cache: dict[str, tuple[tuple, dict[str, Any]]] = {}


def _fingerprint(paths: list[Path]) -> tuple:
    return tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns) for p in paths)


def _digest(paths: list[Path], root: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(str(p.relative_to(root)).encode() + b"\0")
        with p.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        h.update(b"\0")
    return h.hexdigest()


def source_identity(source: Path) -> dict[str, Any]:
    if not (source / "src/rigel").is_dir() or not (source / "CMakeLists.txt").is_file():
        raise ValueError(f"Not an original Rigel.cpp source tree: {source}")
    paths = [source / "CMakeLists.txt"]
    for name in SOURCE_DIRS:
        paths.extend(p for p in (source / name).rglob("*") if p.is_file()
                     and not any(part in {"node_modules", ".git", "__pycache__", "dist", ".svelte-kit"} for part in p.relative_to(source).parts)
                     and (p.suffix in SOURCE_SUFFIXES or p.name == "CMakeLists.txt"))
    paths = sorted(set(paths))
    signature = _fingerprint(paths)
    key = str(source)
    if key in _cache and _cache[key][0] == signature:
        return dict(_cache[key][1])
    def git(*args):
        p = subprocess.run(["git", "-C", str(source), *args], capture_output=True, text=True, timeout=5)
        return p.stdout.strip() if p.returncode == 0 else "unknown"
    result = {"source_dir": str(source), "source_sha256": _digest(paths, source), "source_files": len(paths),
              "commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--untracked-files=normal"))}
    _cache[key] = (signature, result)
    return dict(result)


def check_shared_libraries(binary: Path) -> dict[str, Any]:
    """Verify binary dynamic library resolution with ldd and capture version line."""
    try:
        with binary.open("rb") as f:
            is_elf = f.read(4) == b"\x7fELF"
    except OSError:
        is_elf = False

    ldd_bin = shutil.which("ldd")
    missing_libs: list[str] = []
    ldd_ok = True
    ldd_error = ""
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = f"{binary.parent}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(":")
    if is_elf and ldd_bin:
        try:
            cp = subprocess.run([ldd_bin, str(binary)], env=env, capture_output=True, text=True, timeout=5, check=False)
            if cp.returncode != 0:
                ldd_ok = False
                ldd_error = (cp.stderr or cp.stdout or f"ldd exit {cp.returncode}").strip()[:200]
            for line in cp.stdout.splitlines():
                if "=> not found" in line or line.strip().endswith("not found"):
                    ldd_ok = False
                    missing_libs.append(line.strip())
        except Exception as exc:
            ldd_ok = False
            ldd_error = str(exc)
    version_str = ""
    if is_elf:
        try:
            vp = subprocess.run([str(binary), "--version"], env=env, capture_output=True, text=True, timeout=5, check=False)
            for line in (vp.stdout + "\n" + vp.stderr).splitlines():
                if "version:" in line.lower():
                    version_str = line.strip()
                    break
        except Exception:
            pass
    return {
        "is_elf": is_elf,
        "ldd_ok": ldd_ok and not missing_libs,
        "missing_shared_libs": missing_libs,
        "ldd_error": ldd_error,
        "binary_version": version_str,
    }


def runtime_identity(binary: Path) -> dict[str, Any]:
    tools = [binary.parent / name for name in ("rigel-inspect", "llama-cli", "llama-bench", "llama-completion")]
    paths = sorted({binary.resolve(), *(p.resolve() for p in binary.parent.glob("lib*.so*") if p.is_file()),
                    *(p.resolve() for p in tools if p.is_file())})
    signature = _fingerprint(paths)
    key = str(binary.resolve())
    if key in _cache and _cache[key][0] == signature:
        return dict(_cache[key][1])
    result = {"runtime_sha256": _digest(paths, binary.parent.resolve()), "runtime_files": len(paths),
              "binary_mtime_ns": binary.stat().st_mtime_ns}
    result.update(check_shared_libraries(binary))
    _cache[key] = (signature, result)
    return dict(result)


def inspect_provenance(binary: Path | None, source: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"source_dir": str(source), "status": "unverified", "reason": "No build receipt; rebuild with scripts/build_backend.py"}
    try:
        result.update(source_identity(source))
        if binary is None:
            result.update(status="missing", reason="Authoritative llama-server not found")
            return result
        result.update(runtime_identity(binary))
        if result.get("ldd_ok") is False:
            missing = result.get("missing_shared_libs") or [result.get("ldd_error") or "broken shared library linkage"]
            result.update(status="broken", reason=f"Missing shared libraries: {', '.join(missing[:4])}")
            return result
        receipt = binary.parent.parent / "rigel-build.json"
        if receipt.is_file():
            saved = json.loads(receipt.read_text())
            if saved.get("source_dir") != str(source) or saved.get("source_sha256") != result["source_sha256"]:
                result.update(status="stale", reason="Source differs from recorded build; rebuild original Rigel.cpp")
            elif saved.get("runtime_sha256") != result["runtime_sha256"]:
                result.update(status="stale", reason="Binary or shared libraries differ from recorded build")
            else:
                result.update(status="verified", reason="Source and runtime hashes match successful build receipt", build=saved)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result.update(status="unverified", reason=str(exc))
    return result
