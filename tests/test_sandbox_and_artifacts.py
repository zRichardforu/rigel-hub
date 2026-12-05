"""Live sandbox isolation, timeout cleanup, symbolic/numeric math, and plot artifact tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
import pytest

from backend.config.schema import ToolsConfig
from backend.database.db import Database
from backend.tools.math_tools import register_math_tools
from backend.tools.registry import ToolContext, ToolRegistry
from backend.tools.sandbox import SandboxExecutor


requires_bwrap = pytest.mark.skipif(
    not shutil.which("bwrap"), reason="bwrap is not installed on host"
)


@requires_bwrap
@pytest.mark.asyncio
async def test_sandbox_isolation_blocks_network_and_host_files(tmp_path: Path):
    secret_file = Path.home() / ".rigel_test_secret_probe"
    sb = SandboxExecutor(
        ToolsConfig(sandbox_backend="bwrap", sandbox_timeout_s=10),
        artifacts_dir=tmp_path / "artifacts",
        sessions_dir=tmp_path / "sessions",
    )
    code = f"""
import json, os, socket
from pathlib import Path
# 1. Host home directory must not be accessible
home_exists = Path({json.dumps(str(Path.home()))}).exists()
# 2. Network namespace must be isolated (cannot open external socket / connect)
net_ok = False
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    s.connect(("1.1.1.1", 80))
    net_ok = True
except Exception as e:
    net_err = type(e).__name__
print(json.dumps({{"home_exists": home_exists, "net_ok": net_ok, "uid": os.getuid()}}))
"""
    res = await sb.execute(code)
    assert res.ok is True, res.stderr
    data = json.loads(res.stdout.splitlines()[-1])
    assert data["home_exists"] is False
    assert data["net_ok"] is False


@requires_bwrap
@pytest.mark.asyncio
async def test_sandbox_timeout_cleanup(tmp_path: Path):
    sb = SandboxExecutor(
        ToolsConfig(sandbox_backend="bwrap", sandbox_timeout_s=2),
        artifacts_dir=tmp_path / "artifacts",
        sessions_dir=tmp_path / "sessions",
    )
    res = await sb.execute("import time\nwhile True:\n    time.sleep(0.2)\n", timeout_s=2)
    assert res.ok is False
    assert res.timed_out is True


@requires_bwrap
@pytest.mark.asyncio
async def test_sandbox_stateful_session_and_reset(tmp_path: Path):
    sb = SandboxExecutor(
        ToolsConfig(sandbox_backend="bwrap", sandbox_timeout_s=10),
        artifacts_dir=tmp_path / "artifacts",
        sessions_dir=tmp_path / "sessions",
    )
    r1 = await sb.execute("x_val = 42", conversation_id=7, stateful=True)
    assert r1.ok is True
    r2 = await sb.execute("print(x_val * 2)", conversation_id=7, stateful=True)
    assert r2.ok is True and "84" in r2.stdout

    sb.reset_session(7)
    r3 = await sb.execute("print(x_val)", conversation_id=7, stateful=True)
    assert r3.ok is False and "NameError" in r3.stderr


@requires_bwrap
@pytest.mark.asyncio
async def test_math_tools_verification_and_plot_artifact(tmp_path: Path):
    db = Database(tmp_path / "math.sqlite3")
    cid = db.create_conversation()["id"]
    reg = ToolRegistry()
    sb = SandboxExecutor(
        ToolsConfig(sandbox_backend="bwrap", sandbox_timeout_s=15),
        artifacts_dir=tmp_path / "artifacts",
        sessions_dir=tmp_path / "sessions",
    )
    register_math_tools(reg, sb)
    ctx = ToolContext(conversation_id=cid, message_id=None, db=db)

    _, solve_res = await reg.execute("solve_equation", {"equation": "x^2 - 5*x + 6 = 0"}, ctx)
    assert solve_res.is_error is False
    sdata = json.loads(solve_res.output)
    assert len(sdata["solutions"]) == 2
    assert all(r[0] == 0 or r[0] < 1e-12 for r in sdata["verification_residuals"])

    _, int_res = await reg.execute("integrate", {"expression": "x^2", "variable": "x", "bounds": [0, 3]}, ctx)
    assert int_res.is_error is False
    idata = json.loads(int_res.output)
    assert idata["integral"] == "9"
    assert idata["abs_diff"] < 1e-10

    _, mat_res = await reg.execute(
        "matrix_operation",
        {"operation": "solve", "matrices": [[[2, 1], [1, 3]], [1, 2]]},
        ctx,
    )
    assert mat_res.is_error is False
    mdata = json.loads(mat_res.output)
    assert mdata["residual_norm"] < 1e-12

    _, plot_res = await reg.execute(
        "plot_function",
        {"expression": "sin(x) * exp(-0.1*x**2)", "domain": [-6, 6], "title": "Damped Sine"},
        ctx,
    )
    assert plot_res.is_error is False
    assert len(plot_res.artifacts) == 1
    art = db.get_artifact(plot_res.artifacts[0]["id"])
    assert art is not None and art["mime_type"] == "image/png"
    assert Path(art["storage_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
