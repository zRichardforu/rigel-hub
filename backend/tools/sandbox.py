"""Isolated Python execution sandbox (Docker rootless or Bubblewrap Linux namespaces)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from backend.config.schema import ToolsConfig


RUNNER_SCRIPT = Path(__file__).resolve().parents[2] / "infrastructure" / "sandbox" / "runner.py"
MARKER = "\n__RIGEL_SANDBOX_JSON__:"
_SVG_DANGEROUS_TAGS = {"script", "foreignobject", "iframe", "object", "embed", "meta", "link"}
_SVG_URL_ATTRS = {"href", "xlink:href", "src"}
_SVG_DANGEROUS_STYLE_RE = re.compile(r"(expression\s*\(|javascript:|https?://|data:text/html)", re.IGNORECASE)


def _sanitize_filename(raw_name: str, default: str = "artifact.bin") -> str:
    """Return a clean single-segment filename without traversal or control bytes."""
    base = Path(str(raw_name or "")).name
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]+", "_", base).strip(" .")
    return cleaned[:128] if cleaned else default


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _sanitize_svg(raw: bytes) -> bytes | None:
    """Validate and strip active content / external references from an SVG document."""
    if not raw or len(raw) > 512_000:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if _local_tag(root.tag) != "svg":
        return None

    def _clean_elem(elem: ET.Element) -> None:
        for attr in list(elem.attrib.keys()):
            lname = _local_tag(attr)
            val = (elem.attrib.get(attr) or "").strip()
            if lname.startswith("on"):
                del elem.attrib[attr]
                continue
            if lname in _SVG_URL_ATTRS or attr.lower() in _SVG_URL_ATTRS:
                if not val.startswith("#"):
                    del elem.attrib[attr]
                    continue
            if lname == "style" and _SVG_DANGEROUS_STYLE_RE.search(val):
                del elem.attrib[attr]
        kept_children: list[ET.Element] = []
        for child in list(elem):
            if _local_tag(child.tag) in _SVG_DANGEROUS_TAGS:
                elem.remove(child)
            else:
                _clean_elem(child)
                kept_children.append(child)
        _ = kept_children

    _clean_elem(root)
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@dataclass
class SandboxArtifact:
    """Validated file or plot artifact generated inside the sandbox."""

    filename: str
    mime_type: str
    width: int | None
    height: int | None
    byte_size: int
    sha256: str
    storage_path: Path
    kind: str = "plot_png"


@dataclass
class SandboxResult:
    """Isolated Python execution output and validated artifacts."""

    ok: bool
    backend_used: str
    stdout: str
    stderr: str
    timed_out: bool = False
    artifacts: list[SandboxArtifact] = field(default_factory=list)
    exit_code: int = 0
    duration_ms: float = 0.0
    limits: dict[str, Any] = field(default_factory=dict)


class SandboxExecutor:
    """Runs untrusted Python math/plotting code inside Docker or Bubblewrap namespaces."""

    def __init__(
        self,
        cfg: ToolsConfig,
        *,
        artifacts_dir: Path,
        sessions_dir: Path,
        venv_dir: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.artifacts_dir = artifacts_dir.resolve()
        self.sessions_dir = sessions_dir.resolve()
        self.venv_dir = (venv_dir or (Path(__file__).resolve().parents[2] / ".venv")).resolve()
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self._docker_usable_cache: tuple[float, bool] | None = None

    def _is_docker_usable(self) -> bool:
        """Verify Docker daemon access and configured image availability without failing on rootless-absent hosts."""
        now = time.monotonic()
        if self._docker_usable_cache is not None and (now - self._docker_usable_cache[0]) < 30.0:
            return self._docker_usable_cache[1]
        if not shutil.which("docker"):
            self._docker_usable_cache = (now, False)
            return False
        try:
            proc = subprocess.run(
                ["docker", "image", "inspect", self.cfg.docker_image],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
            )
            ok = proc.returncode == 0
        except Exception:
            ok = False
        self._docker_usable_cache = (now, ok)
        return ok

    def detect_backend(self) -> str:
        """Select available isolation backend without inventing unsupported isolation."""
        pref = self.cfg.sandbox_backend
        has_docker = bool(shutil.which("docker"))
        has_bwrap = bool(shutil.which("bwrap"))
        if pref == "docker":
            if not has_docker:
                raise RuntimeError("Docker sandbox requested, but docker CLI is not installed")
            return "docker"
        if pref == "bwrap":
            if not has_bwrap:
                raise RuntimeError("Bubblewrap sandbox requested, but bwrap is not installed")
            return "bwrap"
        if has_docker and self._is_docker_usable():
            return "docker"
        if has_bwrap:
            return "bwrap"
        raise RuntimeError(
            "No isolated sandbox runtime found (neither docker nor bwrap is installed)."
        )

    def reset_session(self, conversation_id: int) -> None:
        sdir = (self.sessions_dir / f"conv_{conversation_id}").resolve()
        if self.sessions_dir in sdir.parents and sdir.is_dir():
            shutil.rmtree(sdir, ignore_errors=True)

    def cleanup_expired_sessions(self) -> int:
        now = time.time()
        removed = 0
        if not self.sessions_dir.is_dir():
            return 0
        for child in self.sessions_dir.iterdir():
            if not child.is_dir():
                continue
            try:
                if (now - child.stat().st_mtime) > self.cfg.session_ttl_s:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def _build_bwrap_cmd(self, session_dir: Path | None) -> list[str]:
        py_bin = "/opt/venv/bin/python3" if self.venv_dir.is_dir() else sys.executable
        cmd = [
            "bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--ro-bind",
            "/usr",
            "/usr",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "--ro-bind",
            "/bin",
            "/bin",
            "--ro-bind",
            "/etc/alternatives",
            "/etc/alternatives",
            "--tmpfs",
            "/tmp",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--chdir",
            "/tmp",
            "--clearenv",
            "--setenv",
            "PATH",
            "/opt/venv/bin:/usr/bin:/bin",
            "--setenv",
            "HOME",
            "/tmp",
            "--setenv",
            "MPLBACKEND",
            "Agg",
            "--setenv",
            "MPLCONFIGDIR",
            "/tmp/matplotlib",
            "--setenv",
            "OPENBLAS_NUM_THREADS",
            "1",
            "--setenv",
            "OMP_NUM_THREADS",
            "1",
            "--setenv",
            "FONTCONFIG_PATH",
            "/etc/fonts",
            "--setenv",
            "FC_CACHEDIR",
            "/tmp/fontconfig",
            "--setenv",
            "XDG_CACHE_HOME",
            "/tmp",
        ]
        if Path("/etc/fonts").is_dir():
            cmd.extend(["--ro-bind", "/etc/fonts", "/etc/fonts"])
        if self.venv_dir.is_dir():
            cmd.extend(["--ro-bind", str(self.venv_dir), "/opt/venv"])
        if session_dir is not None:
            session_dir.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--bind", str(session_dir), "/session"])
        cmd.extend([py_bin, "-I", "-"])
        return cmd

    def _build_docker_cmd(self) -> list[str]:
        # Strictly zero host mounts, zero network, read-only rootfs, non-root user
        return [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            f"--memory={self.cfg.sandbox_memory_mb}m",
            f"--cpus={self.cfg.sandbox_cpus}",
            f"--pids-limit={self.cfg.sandbox_pids_limit}",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            self.cfg.docker_image,
        ]

    def delete_stored_files(self, paths: list[str], extra_roots: list[Path] | None = None) -> int:
        """Delete stored artifact/upload files strictly contained within managed directories."""
        roots = [self.artifacts_dir.resolve()]
        for root in extra_roots or []:
            roots.append(root.resolve())
        removed = 0
        for raw_p in paths:
            if not raw_p:
                continue
            try:
                resolved = Path(raw_p).resolve()
            except OSError:
                continue
            if not any(root in resolved.parents for root in roots):
                continue
            try:
                if resolved.is_file():
                    resolved.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def _validate_image(self, raw: bytes, expected_format: str) -> tuple[int, int] | None:
        if not raw or len(raw) > 2_000_000:
            return None
        try:
            with Image.open(io.BytesIO(raw)) as im:
                if im.format != expected_format:
                    return None
                im.verify()
            with Image.open(io.BytesIO(raw)) as im:
                width, height = im.size
            if width <= 0 or height <= 0 or width * height > 16_000_000:
                return None
            return width, height
        except Exception:
            return None

    def _validate_and_save_artifacts(self, raw_artifacts: list[dict[str, Any]]) -> list[SandboxArtifact]:
        saved: list[SandboxArtifact] = []
        for item in raw_artifacts[:8]:
            b64 = item.get("data_b64") or ""
            fname = _sanitize_filename(str(item.get("filename") or "plot.png"), default="plot.png")
            ext = Path(fname).suffix.lower()
            if not ext:
                fname += ".png"
                ext = ".png"
            try:
                raw = base64.b64decode(b64, validate=True)
            except Exception:
                continue

            kind = "file"
            mime_type = "application/octet-stream"
            width: int | None = None
            height: int | None = None
            out_ext = ext

            if ext == ".png":
                if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    continue
                dims = self._validate_image(raw, "PNG")
                if not dims:
                    continue
                width, height = dims
                kind = "plot_png"
                mime_type = "image/png"
            elif ext in {".jpg", ".jpeg"}:
                dims = self._validate_image(raw, "JPEG")
                if not dims:
                    continue
                width, height = dims
                mime_type = "image/jpeg"
                out_ext = ".jpg"
            elif ext == ".svg":
                clean_svg = _sanitize_svg(raw)
                if clean_svg is None:
                    continue
                raw = clean_svg
                mime_type = "image/svg+xml"
            else:
                from backend.files.formats import validate_file
                try:
                    mime_type = validate_file(raw, fname)
                except (ValueError, UnicodeError, OSError):
                    continue

            sha = hashlib.sha256(raw).hexdigest()
            prefix = "plot" if kind == "plot_png" else "art"
            out_name = f"{prefix}_{secrets.token_hex(12)}{out_ext}"
            out_path = (self.artifacts_dir / out_name).resolve()
            if self.artifacts_dir.resolve() not in out_path.parents:
                continue
            out_path.write_bytes(raw)
            try:
                os.chmod(out_path, 0o600)
            except OSError:
                pass
            saved.append(
                SandboxArtifact(
                    filename=fname,
                    mime_type=mime_type,
                    width=width,
                    height=height,
                    byte_size=len(raw),
                    sha256=sha,
                    storage_path=out_path,
                    kind=kind,
                )
            )
        return saved

    async def execute(
        self,
        code: str,
        *,
        conversation_id: int | None = None,
        stateful: bool = False,
        timeout_s: int | None = None,
    ) -> SandboxResult:
        """Execute untrusted Python code inside an isolated container/namespace."""
        self.cleanup_expired_sessions()
        backend = self.detect_backend()
        tlimit = timeout_s or self.cfg.sandbox_timeout_s
        limits_info = {
            "timeout_s": tlimit,
            "memory_mb": self.cfg.sandbox_memory_mb,
            "pids_limit": self.cfg.sandbox_pids_limit,
        }
        started = time.monotonic()

        session_dir: Path | None = None
        if stateful and conversation_id is not None:
            session_dir = (self.sessions_dir / f"conv_{conversation_id}").resolve()

        runner_src = RUNNER_SCRIPT.read_text(encoding="utf-8")
        payload = json.dumps(
            {
                "code": code,
                "memory_mb": self.cfg.sandbox_memory_mb,
                "cpu_s": max(2, tlimit),
                "max_output_chars": self.cfg.max_output_chars,
                "stateful": bool(stateful and session_dir is not None),
            }
        )

        if backend == "docker":
            cmd = self._build_docker_cmd()
            # Pass runner bootstrap on stdin followed by payload via python -c
            bootstrap = (
                "import json,sys\n"
                f"_req={json.dumps(payload)}\n"
                "sys.stdin=__import__('io').StringIO(_req)\n"
                f"exec(compile({json.dumps(runner_src)},'runner.py','exec'),{{'__name__':'__main__'}})\n"
            ).encode("utf-8")
        else:
            cmd = self._build_bwrap_cmd(session_dir)
            bootstrap = (
                "import sys,io\n"
                f"sys.stdin=io.StringIO({json.dumps(payload)})\n"
                f"exec(compile({json.dumps(runner_src)},'runner.py','exec'),{{'__name__':'__main__'}})\n"
            ).encode("utf-8")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(bootstrap), timeout=tlimit)
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                proc.kill()
            await proc.wait()
            return SandboxResult(
                ok=False,
                backend_used=backend,
                stdout="",
                stderr=f"Sandbox execution timed out after {tlimit}s and was terminated.",
                timed_out=True,
                exit_code=124,
                duration_ms=round((time.monotonic() - started) * 1000.0, 2),
                limits=limits_info,
            )
        except asyncio.CancelledError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                proc.kill()
            await proc.wait()
            raise

        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        out_text = stdout_b.decode("utf-8", errors="replace")
        err_text = stderr_b.decode("utf-8", errors="replace")

        if MARKER in out_text:
            prefix, json_part = out_text.split(MARKER, 1)
            try:
                parsed = json.loads(json_part.strip().splitlines()[0])
                artifacts = self._validate_and_save_artifacts(parsed.get("artifacts") or [])
                requested_count = len(parsed.get("artifacts") or [])
                artifact_error = (f"\nOnly {len(artifacts)} of {requested_count} output files were validated and attached. Unsupported, invalid or oversized outputs were rejected; do not claim they are downloadable."
                                  if requested_count != len(artifacts) else "")
                return SandboxResult(
                    ok=bool(parsed.get("ok")),
                    backend_used=backend,
                    stdout=(prefix + (parsed.get("stdout") or "")).strip()[: self.cfg.max_output_chars],
                    stderr=((parsed.get("stderr") or err_text) + artifact_error).strip()[: self.cfg.max_output_chars],
                    artifacts=artifacts,
                    exit_code=int(parsed.get("exit_code", 0 if parsed.get("ok") else 1)),
                    duration_ms=float(parsed.get("duration_ms") or elapsed_ms),
                    limits=limits_info,
                )
            except Exception:
                pass

        return SandboxResult(
            ok=proc.returncode == 0,
            backend_used=backend,
            stdout=out_text.strip()[: self.cfg.max_output_chars],
            stderr=err_text.strip()[: self.cfg.max_output_chars],
            exit_code=int(proc.returncode or 0),
            duration_ms=elapsed_ms,
            limits=limits_info,
        )
