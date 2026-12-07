"""TOML/JSON config loading, saving, path resolution, and binary discovery."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any

from .schema import AppConfig


HUB_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = HUB_ROOT.parent


def _expand(path_str: str, base_dir: Path) -> Path:
    expanded = Path(os.path.expanduser(path_str))
    if not expanded.is_absolute():
        return (base_dir / expanded).resolve()
    return expanded.resolve()


def authoritative_source(source_dir: str = "") -> Path:
    """Resolve the configured engine or the sibling canonical repository."""
    return Path(os.path.expanduser(source_dir)).resolve() if source_dir else (HUB_ROOT.parent / "rigel.cpp").resolve()


def _find_candidate(names: list[str], explicit: str = "", source_dir: str = "") -> Path | None:
    if explicit:
        candidate = Path(os.path.expanduser(explicit))
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
        # A broken explicit configuration must not silently select another build.
        return None
    search_bases = [authoritative_source(source_dir)]
    build_dirs = [
        "build-vulkan",
        "build-cpu",
        "build-rigel-vulkan",
        "build-rigel",
        "build",
    ]
    for base in search_bases:
        if not base.exists():
            continue
        for bdir in build_dirs:
            for name in names:
                cand = base / bdir / "bin" / name
                if cand.is_file() and os.access(cand, os.X_OK):
                    return cand.resolve()
    managed = HUB_ROOT / "data" / "backends" / "rigel-vulkan" / "bin"
    for name in names:
        candidate = managed / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    return None


def discover_server_binary(explicit: str = "", source_dir: str = "") -> Path | None:
    """Locate an executable llama-server binary."""
    return _find_candidate(["llama-server"], explicit=explicit, source_dir=source_dir)


def discover_inspect_binary(explicit: str = "", source_dir: str = "") -> Path | None:
    """Locate an executable rigel-inspect binary."""
    return _find_candidate(["rigel-inspect"], explicit=explicit, source_dir=source_dir)


def _migrate_legacy_json(raw_json: dict[str, Any]) -> dict[str, Any]:
    """Translate legacy MVP config.json fields into structured AppConfig dict."""
    data: dict[str, Any] = {}
    if "models_dir" in raw_json:
        data.setdefault("models", {})["directories"] = [raw_json["models_dir"]]
    if "profiles" in raw_json and isinstance(raw_json["profiles"], dict):
        data.setdefault("models", {})["profiles"] = raw_json["profiles"]
    inf: dict[str, Any] = {}
    if "server" in raw_json:
        inf["binary_path"] = raw_json["server"]
    if "context" in raw_json:
        inf["default_context"] = raw_json["context"]
    if "gpu_layers" in raw_json:
        inf["default_gpu_layers"] = raw_json["gpu_layers"]
    if "max_tokens" in raw_json:
        inf["default_max_tokens"] = raw_json["max_tokens"]
    if inf:
        data["inference"] = inf
    if "searxng" in raw_json:
        data["search"] = {"agent_url": raw_json["searxng"]}
    return data


def resolve_storage_paths(cfg: AppConfig, base_dir: Path = HUB_ROOT) -> dict[str, Path]:
    """Resolve and create persistent storage directories with restrictive permissions."""
    paths = {
        "data_dir": _expand(cfg.storage.data_dir, base_dir),
        "db_path": _expand(cfg.storage.db_path, base_dir),
        "artifacts_dir": _expand(cfg.storage.artifacts_dir, base_dir),
        "uploads_dir": _expand(cfg.storage.uploads_dir, base_dir),
        "sessions_dir": _expand(cfg.storage.sessions_dir, base_dir),
        "logs_dir": _expand(cfg.storage.logs_dir, base_dir),
        "secrets_file": _expand(cfg.auth.secrets_file, base_dir),
    }
    for key in ("data_dir", "artifacts_dir", "uploads_dir", "sessions_dir", "logs_dir"):
        p = paths[key]
        p.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(p, 0o700)
        except OSError:
            pass
    paths["db_path"].parent.mkdir(parents=True, exist_ok=True)
    paths["secrets_file"].parent.mkdir(parents=True, exist_ok=True)
    return paths


def load_config(config_path: Path | None = None, base_dir: Path = HUB_ROOT) -> tuple[AppConfig, Path]:
    """Load AppConfig from config.toml, falling back to config.json or defaults."""
    target = config_path or (base_dir / "config.toml")
    raw: dict[str, Any] = {}
    if target.is_file():
        raw = tomllib.loads(target.read_text(encoding="utf-8"))
    else:
        legacy = base_dir / "config.json"
        if legacy.is_file():
            raw = _migrate_legacy_json(json.loads(legacy.read_text(encoding="utf-8")))
    cfg = AppConfig.model_validate(raw)
    resolve_storage_paths(cfg, base_dir=base_dir)
    return cfg, target


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    if isinstance(val, str):
        return json.dumps(val)
    if isinstance(val, list):
        return "[" + ", ".join(_toml_value(v) for v in val) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(val)}")


def _dump_toml(data: dict[str, Any], prefix: list[str] | None = None) -> str:
    lines: list[str] = []
    prefix = prefix or []
    scalars = [(k, v) for k, v in data.items() if not isinstance(v, dict) and v is not None]
    tables = [(k, v) for k, v in data.items() if isinstance(v, dict)]
    if prefix and scalars:
        lines.append(f"[{'.'.join(prefix)}]")
    for k, v in scalars:
        lines.append(f"{k} = {_toml_value(v)}")
    if prefix and scalars:
        lines.append("")
    for k, v in tables:
        sub = _dump_toml(v, prefix + [k])
        if sub:
            lines.append(sub)
    return "\n".join(lines).rstrip() + "\n"


def save_config(cfg: AppConfig, target: Path) -> None:
    """Persist validated non-secret configuration cleanly to TOML."""
    target.parent.mkdir(parents=True, exist_ok=True)
    dumped = _dump_toml(cfg.model_dump(exclude_none=True))
    target.write_text(dumped, encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
