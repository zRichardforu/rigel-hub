"""Tests for scrypt password hashing, rate limiting, CSRF, session auth, and upload checks."""

from __future__ import annotations

import io
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.main import create_app
from backend.security.auth import hash_password, verify_password
from backend.security.uploads import UploadValidationError, validate_and_store_upload


def test_scrypt_hash_and_verify():
    h = hash_password("correct-horse-battery")
    assert h.startswith("scrypt$")
    assert verify_password("correct-horse-battery", h) is True
    assert verify_password("wrong-password", h) is False


def test_upload_validation_rejects_disguised_executable(tmp_path: Path):
    fake_png = b"\x7fELF\x02\x01\x01\x00not_actually_a_png"
    with pytest.raises(UploadValidationError):
        validate_and_store_upload(fake_png, "evil.png", tmp_path)

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(40, 120, 220)).save(buf, format="PNG")
    ok = validate_and_store_upload(buf.getvalue(), "../../weird_name.png", tmp_path)
    assert ok.kind == "image"
    assert ok.mime_type == "image/png"
    assert ok.width == 32 and ok.height == 32
    assert ok.storage_path.parent == tmp_path.resolve()


def test_auth_setup_login_rate_limit_csrf_and_logout(tmp_path: Path):
    (tmp_path / "config.toml").write_text('[auth]\nlogin_max_attempts = 3\n', encoding="utf-8")
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path)
    with TestClient(app) as client:
        st = client.get("/api/auth/status").json()
        assert st["setup_required"] is True
        assert st["authenticated"] is False

        # Unauthenticated access blocked
        assert client.get("/api/conversations").status_code == 401

        # Initial localhost setup
        r_setup = client.post("/api/auth/setup", json={"username": "rigel", "password": "strongpassword123"})
        assert r_setup.status_code == 200
        csrf = r_setup.json()["csrf_token"]

        # CSRF enforced on POST
        assert client.post("/api/conversations", json={"title": "No CSRF"}).status_code == 403
        assert client.post(
            "/api/conversations",
            json={"title": "With CSRF"},
            headers={"X-CSRF-Token": csrf},
        ).status_code == 200

        # Logout revokes session
        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        assert client.get("/api/conversations").status_code == 401

        # Login rate limiter triggers 429
        for _ in range(3):
            assert client.post("/api/auth/login", json={"username": "rigel", "password": "bad"}).status_code == 401
        r_429 = client.post("/api/auth/login", json={"username": "rigel", "password": "bad"})
        assert r_429.status_code == 429
