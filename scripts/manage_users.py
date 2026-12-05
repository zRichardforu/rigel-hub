"""Manage Rigel AI Hub hashed user credentials stored in data/auth.json."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.loader import load_config, resolve_storage_paths
from backend.security.auth import AuthManager


def main() -> int:
    parser = argparse.ArgumentParser(description="Set or update Rigel AI Hub user password.")
    parser.add_argument("--username", default="rigel")
    parser.add_argument("--password", default="")
    args = parser.parse_args()

    cfg, _ = load_config(base_dir=HUB_ROOT)
    paths = resolve_storage_paths(cfg, base_dir=HUB_ROOT)
    auth = AuthManager(paths["secrets_file"], session_ttl_hours=cfg.auth.session_ttl_hours)

    pw = args.password
    if not pw:
        pw1 = getpass.getpass(f"New password for {args.username}: ")
        pw2 = getpass.getpass("Confirm password: ")
        if pw1 != pw2:
            print("Passwords do not match.", file=sys.stderr)
            return 1
        pw = pw1

    auth.set_user_password(args.username, pw)
    print(f"Password hash updated for {args.username!r} in {paths['secrets_file']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
