"""Render runtime AdGuard Home config and random admin credentials without altering host DNS."""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

import bcrypt

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.loader import load_config


def _read_env_file(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.is_file():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip()
    return data


def render_adguard_runtime(base_dir: Path | None = None) -> Path:
    root = (base_dir or HUB_ROOT).resolve()
    cfg, _ = load_config(base_dir=root)
    net = cfg.networking

    data_dir = root / cfg.storage.data_dir
    env_file = data_dir / "adguard.env"
    ag_dir = data_dir / "adguard"
    conf_dir = ag_dir / "conf"
    work_dir = ag_dir / "work"
    conf_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(ag_dir, 0o700)
        os.chmod(conf_dir, 0o700)
        os.chmod(work_dir, 0o700)
    except OSError:
        pass

    env_vals = _read_env_file(env_file)
    admin_user = env_vals.get("ADGUARD_ADMIN_USER") or "rigel"
    pw_hash = env_vals.get("ADGUARD_ADMIN_PASSWORD_HASH") or ""
    if not pw_hash.startswith("$2"):
        plain = env_vals.get("ADGUARD_ADMIN_PASSWORD") or secrets.token_urlsafe(18)
        pw_hash = bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")
        env_file.parent.mkdir(parents=True, exist_ok=True)
        env_file.write_text(
            f"ADGUARD_ADMIN_USER={admin_user}\n"
            f"ADGUARD_ADMIN_PASSWORD={plain}\n"
            f"ADGUARD_ADMIN_PASSWORD_HASH={pw_hash}\n",
            encoding="utf-8",
        )
        try:
            os.chmod(env_file, 0o600)
        except OSError:
            pass

    tpl_path = root / "infrastructure" / "adguard" / "AdGuardHome.yaml.tpl"
    tpl = tpl_path.read_text(encoding="utf-8")

    upstreams_yaml = "\n".join(f"    - {u}" for u in net.adguard_upstreams) or "    - https://dns.quad9.net/dns-query"
    bootstrap_yaml = "\n".join(f"    - {b}" for b in net.adguard_bootstrap_dns) or "    - 9.9.9.9"

    rendered = (
        tpl.replace("__ADGUARD_WEB_PORT__", str(net.adguard_web_port))
        .replace("__ADGUARD_DNS_PORT__", str(net.adguard_dns_port))
        .replace("__ADGUARD_USER__", admin_user)
        .replace("__ADGUARD_PASSWORD_HASH__", pw_hash)
        .replace("__ADGUARD_UPSTREAMS_YAML__", upstreams_yaml)
        .replace("__ADGUARD_BOOTSTRAP_YAML__", bootstrap_yaml)
        .replace("__AP_GATEWAY__", net.ap_gateway)
    )
    out_yaml = conf_dir / "AdGuardHome.yaml"
    out_yaml.write_text(rendered, encoding="utf-8")
    try:
        os.chmod(out_yaml, 0o600)
    except OSError:
        pass
    return out_yaml


if __name__ == "__main__":
    p = render_adguard_runtime()
    print(f"Rendered AdGuard Home runtime configuration: {p}")
