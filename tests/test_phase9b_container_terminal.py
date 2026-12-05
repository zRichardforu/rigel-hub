"""Phase 9B tests: Isolated rootless Podman Work computer, security boundaries, streaming exec, and PTY WebSocket."""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from tests.conftest import write_synthetic_gguf
from tests.mock_inference import MockInferenceState, start_mock_inference


def _setup_and_login(client: TestClient) -> str:
    res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
    assert res.status_code == 200
    return res.json()["csrf_token"]


def test_podman_work_container_hardened_args_and_fail_closed_network(tmp_path: Path, monkeypatch):
    mdir = tmp_path / "models"
    write_synthetic_gguf(mdir / "gemma4-e4b-Q4_K_M.gguf", {"general.architecture": "gemma4", "general.name": "Gemma"})
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n[work]\nnetwork_mode = "vpn_egress"\n', encoding="utf-8")

    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path)
    rt = app.state.hub.work_runtime
    proj = app.state.hub.work_store.create_project("Test Hardened")

    # Fail closed in offline mode even if work.network_mode = vpn_egress
    monkeypatch.setenv("RIGEL_OFFLINE_MODE", "1")
    cmd, net_label = rt.build_run_args(proj)
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges" in cmd
    assert "--network=none" in cmd
    assert "none" in net_label
    joined = " ".join(cmd)
    assert str(Path.home()) not in joined
    assert "podman.sock" not in joined
    assert f"src={proj['root_path']},dst=/workspace" in joined

    # Fail closed when tunnel unavailable
    monkeypatch.delenv("RIGEL_OFFLINE_MODE", raising=False)
    cmd2, net_label2 = rt.build_run_args(proj)
    assert "--network=none" in cmd2
    assert "unverified_fail_closed" in net_label2

    with pytest.raises(ValueError):
        rt.sanitize_workdir("/etc/passwd")
    with pytest.raises(ValueError):
        rt.sanitize_workdir("/workspace/../secrets")


def test_live_podman_work_container_isolation_compile_timeout_and_pty_ws(tmp_path: Path):
    mdir = tmp_path / "models"
    write_synthetic_gguf(mdir / "gemma4-e4b-Q4_K_M.gguf", {"general.architecture": "gemma4", "general.name": "Gemma"})
    (tmp_path / "config.toml").write_text(f'[models]\ndirectories = ["{mdir}"]\n', encoding="utf-8")

    mstate = MockInferenceState()
    srv, _, inf_url = start_mock_inference(mstate)
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path, external_inference_url=inf_url)

    try:
        with TestClient(app) as client:
            csrf = _setup_and_login(client)
            rt_status = client.get("/api/work/runtime/status").json()
            if not rt_status["podman_available"] or not rt_status["image_ready"]:
                pytest.skip("Work Podman image not built on host")

            p1 = client.post("/api/work/projects", json={"name": "Calc Container"}, headers={"X-CSRF-Token": csrf}).json()["project"]
            p2 = client.post("/api/work/projects", json={"name": "Other Secret"}, headers={"X-CSRF-Token": csrf}).json()["project"]
            p2_secret = Path(p2["root_path"]) / "secret_other_project.txt"
            p2_secret.write_text("TOP_SECRET_OTHER", encoding="utf-8")

            # Write C++ source inside p1 workspace
            (Path(p1["root_path"]) / "hello.cpp").write_text(
                '#include <iostream>\nint main(){ std::cout << "HELLO_PODMAN\\n"; return 0; }\n',
                encoding="utf-8",
            )

            # 1. Compile and run C++ inside isolated Ubuntu Podman container
            exec_res = client.post(
                f"/api/work/projects/{p1['id']}/terminal/exec",
                json={"command": "g++ -std=c++17 hello.cpp -o hello && ./hello"},
                headers={"X-CSRF-Token": csrf},
            )
            assert exec_res.status_code == 200
            r = exec_res.json()["result"]
            assert r["ok"] is True, r
            assert r["exit_code"] == 0
            assert "HELLO_PODMAN" in r["stdout"]

            # 2. Verify host isolation, read-only rootfs, zero cross-project visibility, and network=none
            probe = client.post(
                f"/api/work/projects/{p1['id']}/terminal/exec",
                json={
                    "command": (
                        f"test ! -e {str(Path.home())} && echo NO_HOME; "
                        "touch /usr/ro_probe 2>/dev/null || echo RO_ROOTFS_OK; "
                        "python3 -c \"import socket; s=socket.socket(); s.settimeout(1); s.connect(('1.1.1.1', 80))\" 2>/dev/null || echo NET_BLOCKED; "
                        "grep -rn TOP_SECRET_OTHER /workspace /scratch /tmp 2>/dev/null || echo NO_CROSS_PROJ"
                    )
                },
                headers={"X-CSRF-Token": csrf},
            ).json()["result"]
            assert "NO_HOME" in probe["stdout"]
            assert "RO_ROOTFS_OK" in probe["stdout"]
            assert "NET_BLOCKED" in probe["stdout"]
            assert "NO_CROSS_PROJ" in probe["stdout"]

            # 3. Hard timeout enforcement kills hung command cleanly
            to_res = client.post(
                f"/api/work/projects/{p1['id']}/terminal/exec",
                json={"command": "(sleep 3; touch timeout_escaped) & wait", "timeout_s": 1.2},
                headers={"X-CSRF-Token": csrf},
            ).json()["result"]
            assert to_res["timed_out"] is True
            assert to_res["ok"] is False

            time.sleep(3.2)
            assert not (Path(p1["root_path"]) / "timeout_escaped").exists()

            streamed = client.post(
                f"/api/work/projects/{p1['id']}/terminal/stream",
                json={"command": "printf STREAM_STDOUT; printf STREAM_STDERR >&2"},
                headers={"X-CSRF-Token": csrf},
            )
            import json
            stream_events = [json.loads(line) for line in streamed.text.splitlines()]
            assert any(e.get("type") == "stdout" and "STREAM_STDOUT" in e.get("data", "") for e in stream_events)
            assert any(e.get("type") == "stderr" and "STREAM_STDERR" in e.get("data", "") for e in stream_events)
            assert stream_events[-1]["result"]["exit_code"] == 0

            # 4. Interactive PTY WebSocket inside isolated container
            with client.websocket_connect(f"/api/work/projects/{p1['id']}/terminal/ws") as ws:
                ws.send_json({"type": "resize", "cols": 100, "rows": 30})
                ws.send_json({"type": "input", "data": "printf 'PTY_%s\\n' TOKEN_8899\n"})
                collected = ""
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and "PTY_TOKEN_8899" not in collected:
                    msg = ws.receive_json()
                    if msg.get("type") == "output":
                        collected += msg.get("data", "")
                assert "PTY_TOKEN_8899" in collected

            # 5. Terminal logs recorded separately with actor=user and actor=user_pty
            logs = client.get(f"/api/work/projects/{p1['id']}/terminal/logs").json()["logs"]
            actors = {l["actor"] for l in logs}
            assert "user" in actors
            assert "user_pty" in actors

            # 6. Refuses PID <= 1 stop cleanly
            bad_stop = client.post(
                f"/api/work/projects/{p1['id']}/processes/1/stop",
                headers={"X-CSRF-Token": csrf},
            )
            assert bad_stop.status_code == 400
    finally:
        srv.shutdown()


def test_work_project_job_and_terminal_ownership(tmp_path):
    app = create_app(base_dir=tmp_path)
    with TestClient(app) as client:
        csrf = _setup_and_login(client)
        project = client.post("/api/work/projects", json={"name": "Private"}, headers={"X-CSRF-Token": csrf}).json()["project"]
        job = app.state.hub.work_store.create_job(project_id=project["id"], goal="Private task", model_id="fixture")
        app.state.hub.auth.set_user_password("other", "other-user-pass123")
        csrf_other = client.post("/api/auth/login", json={"username": "other", "password": "other-user-pass123"}).json()["csrf_token"]
        assert client.get("/api/work/projects").json()["projects"] == []
        assert client.get("/api/work/jobs").json()["jobs"] == []
        for path in (f"/api/work/jobs/{job['id']}", f"/api/work/projects/{project['id']}/terminal/logs", f"/api/work/projects/{project['id']}/processes"):
            assert client.get(path).status_code == 404
        assert client.post(f"/api/work/projects/{project['id']}/terminal/exec", json={"command": "id"}, headers={"X-CSRF-Token": csrf_other}).status_code == 404
        assert client.post(f"/api/work/jobs/{job['id']}/cancel", headers={"X-CSRF-Token": csrf_other}).status_code == 404
        from starlette.websockets import WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect) as denied:
            with client.websocket_connect(f"/api/work/projects/{project['id']}/terminal/ws"):
                raise AssertionError("Cross-owner WebSocket accepted")
        assert denied.value.code == 4404
