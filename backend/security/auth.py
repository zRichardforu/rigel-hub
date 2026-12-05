"""Password hashing, signed session cookies, CSRF validation, and rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a random 16-byte salt."""
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters long")
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return (
        f"scrypt${n}${r}${p}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(digest).decode('ascii')}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    try:
        scheme, n_s, r_s, p_s, salt_b64, digest_b64 = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


class RateLimiter:
    """Thread-safe sliding-window rate limiter."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1, window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        """Record an attempt and return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


class AuthManager:
    """Manages hashed user credentials, HMAC-signed session tokens, and CSRF checks."""

    COOKIE_NAME = "rigel_session"

    def __init__(self, secrets_file: Path, session_ttl_hours: int = 72) -> None:
        self.secrets_file = secrets_file
        self.session_ttl_seconds = max(3600, session_ttl_hours * 3600)
        self._lock = threading.Lock()
        self._data = self._load_or_init()

    def _load_or_init(self) -> dict[str, Any]:
        self.secrets_file.parent.mkdir(parents=True, exist_ok=True)
        if self.secrets_file.is_file():
            raw = json.loads(self.secrets_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("signing_key"):
                raw.setdefault("users", {})
                self._chmod_secret_file()
                return raw
        data = {
            "signing_key": secrets.token_hex(32),
            "users": {},
        }
        self._save(data)
        return data

    def _chmod_secret_file(self) -> None:
        try:
            os.chmod(self.secrets_file, 0o600)
        except OSError:
            pass

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.secrets_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.secrets_file)
        self._chmod_secret_file()

    def has_users(self) -> bool:
        with self._lock:
            return bool(self._data.get("users"))

    def set_user_password(self, username: str, password: str) -> None:
        username = username.strip()
        if not username:
            raise ValueError("Username cannot be empty")
        pw_hash = hash_password(password)
        with self._lock:
            self._data.setdefault("users", {})[username] = pw_hash
            self._save(self._data)

    def ensure_user_from_env(self, default_username: str) -> bool:
        """Initialize password hash from RIGEL_PASSWORD or RIGEL_TOKEN env if set."""
        env_pw = os.environ.get("RIGEL_PASSWORD") or os.environ.get("RIGEL_TOKEN")
        if env_pw and len(env_pw) >= 6:
            if not self.has_users():
                self.set_user_password(default_username, env_pw)
                return True
        return False

    def verify_user(self, username: str, password: str) -> bool:
        with self._lock:
            stored = self._data.get("users", {}).get(username)
        if not stored:
            return False
        return verify_password(password, stored)

    def _sign(self, payload: str) -> str:
        key = self._data["signing_key"].encode("utf-8")
        return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def create_session_token(self) -> tuple[str, str, str, int]:
        """Return (raw_cookie_token, token_sha256, csrf_token, expires_at)."""
        sid = secrets.token_urlsafe(32)
        exp = int(time.time()) + self.session_ttl_seconds
        payload = f"{sid}.{exp}"
        sig = self._sign(payload)
        raw_token = f"{payload}.{sig}"
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        csrf_token = secrets.token_urlsafe(24)
        return raw_token, token_hash, csrf_token, exp

    def verify_token_signature(self, raw_token: str) -> tuple[bool, str]:
        """Validate HMAC signature and expiration, returning (valid, token_sha256)."""
        try:
            sid, exp_s, sig = raw_token.split(".")
            if not sid:
                return False, ""
            exp = int(exp_s)
            if exp < int(time.time()):
                return False, ""
            expected_sig = self._sign(f"{sid}.{exp_s}")
            if not hmac.compare_digest(sig, expected_sig):
                return False, ""
            return True, hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        except Exception:
            return False, ""
