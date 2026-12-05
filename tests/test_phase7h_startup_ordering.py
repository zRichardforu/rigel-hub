"""Phase 7H executable regression tests for Gateway LAN startup ordering and rollback."""

from __future__ import annotations

import json
import fcntl
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

HUB_ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = HUB_ROOT / ".venv" / "bin" / "python"


def _make_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _init_sandbox(tmp_path: Path, initial_state: dict[str, Any] | None = None) -> tuple[Path, Path, Path, dict[str, str]]:
    """Create an isolated hub workspace and state-tracking CLI shims."""
    hub = tmp_path / "hub"
    hub.mkdir(parents=True, exist_ok=True)
    for fname in ("start.sh", "stop.sh", "config.example.toml", "docker-compose.yml"):
        src = HUB_ROOT / fname
        dst = hub / fname
        shutil.copy2(src, dst)
    (hub / "config.toml").write_text((HUB_ROOT / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
    shutil.copytree(HUB_ROOT / "infrastructure", hub / "infrastructure")
    shutil.copytree(HUB_ROOT / "scripts", hub / "scripts")
    os.symlink(HUB_ROOT / "backend", hub / "backend")

    state_file = tmp_path / "state.json"
    state: dict[str, Any] = {
        "events": [],
        "containers": {"unrelated-caddy": "running"},
        "ap_iface_up": False,
        "ap_ip_ready": False,
        "tun_up": True,
        "hub_running": False,
        "fail_adguard_compose": False,
        "fail_adguard_dns": False,
        "fail_searx_agent_compose": False,
        "fail_searx_agent_health": False,
        "fail_searx_personal_compose": False,
        "fail_searx_personal_health": False,
        "fail_net_start": False,
        "keep_ap_ip_missing_after_net": False,
        "fail_hub_health": False,
        "no_container_runtime": False,
    }
    if initial_state:
        state.update(initial_state)
    state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    net_state_dir = tmp_path / "netstate"
    nm_conf = tmp_path / "99-rigel-uap0-unmanaged.conf"

    helper_py = tmp_path / "state_ctl.py"
    helper_py.write_text(
        f"""#!/usr/bin/env python3
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

STATE_FILE = Path({json.dumps(str(state_file))})

def with_state(fn):
    with STATE_FILE.open("r+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        data = json.load(f)
        res = fn(data)
        f.seek(0)
        f.truncate()
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return res

def record(data, op, **extra):
    entry = {{"op": op}}
    entry.update(extra)
    data.setdefault("events", []).append(entry)

def main():
    cmd = sys.argv[1]
    args = sys.argv[2:]

    if cmd in ("podman", "docker"):
        no_rt = with_state(lambda d: d.get("no_container_runtime", False))
        if args[:1] == ["info"]:
            return 1 if no_rt else 0
        if cmd == "podman" and args[:2] == ["compose", "version"]:
            return 1 if no_rt else 0
        if no_rt:
            return 1

        if args[:1] == ["compose"]:
            profile = None
            rest = list(args[1:])
            if len(rest) >= 2 and rest[0] == "--profile":
                profile = rest[1]
                rest = rest[2:]
            if rest[:2] == ["up", "-d"]:
                services = rest[2:]
                p_bind = os.environ.get("RIGEL_PERSONAL_BIND", "")
                def _do_up(d):
                    record(
                        d,
                        "compose_up",
                        profile=profile,
                        services=services,
                        personal_bind=p_bind,
                        ap_ip_ready=d.get("ap_ip_ready", False),
                    )
                    for svc in services:
                        if svc == "adguardhome":
                            d["containers"]["rigel-adguard"] = "created"
                            if d.get("fail_adguard_compose"):
                                return (1, "Error response from daemon: mock adguard compose failed")
                            d["containers"]["rigel-adguard"] = "running"
                        elif svc == "searxng-agent":
                            d["containers"]["rigel-searxng-agent"] = "created"
                            if d.get("fail_searx_agent_compose"):
                                return (1, "Error response from daemon: mock searxng-agent compose failed")
                            d["containers"]["rigel-searxng-agent"] = "running"
                        elif svc == "searxng-personal":
                            d["containers"]["rigel-searxng-personal"] = "created"
                            if p_bind not in ("", "127.0.0.1") and not d.get("ap_ip_ready", False):
                                return (125, f"Error response from daemon: rootlessport listen tcp {{p_bind}}:8081: bind: cannot assign requested address")
                            if d.get("fail_searx_personal_compose"):
                                return (125, f"Error response from daemon: rootlessport listen tcp {{p_bind}}:8081: simulated bind failure")
                            d["containers"]["rigel-searxng-personal"] = "running"
                    return (0, "")
                rc, err = with_state(_do_up)
                if err:
                    print(err, file=sys.stderr)
                return rc
            if "down" in rest:
                def _do_down(d):
                    record(d, "compose_down", profile=profile)
                    for k in ("rigel-adguard", "rigel-searxng-agent", "rigel-searxng-personal"):
                        d["containers"].pop(k, None)
                with_state(_do_down)
                return 0

        if args[:1] == ["ps"]:
            filters = []
            fmt = None
            i = 1
            while i < len(args):
                if args[i] == "--filter" and i + 1 < len(args):
                    filters.append(args[i + 1])
                    i += 2
                elif args[i] == "--format" and i + 1 < len(args):
                    fmt = args[i + 1]
                    i += 2
                else:
                    i += 1
            def _match(name):
                if not filters:
                    return True
                for flt in filters:
                    if flt.startswith("name="):
                        pat = flt[5:]
                        if pat.startswith("^") and pat.endswith("$"):
                            if name == pat[1:-1]:
                                return True
                        elif pat.startswith("^"):
                            if name.startswith(pat[1:]):
                                return True
                        elif pat in name:
                            return True
                return False
            def _do_ps(d):
                out = []
                for cname, st in d.get("containers", {{}}).items():
                    if _match(cname):
                        if fmt == "{{{{.State}}}}":
                            out.append(st)
                        else:
                            out.append(cname)
                return out
            lines = with_state(_do_ps)
            if lines:
                print("\\n".join(lines))
            return 0

        if args[:1] == ["stop"]:
            target = args[-1]
            def _do_stop(d):
                record(d, "container_stop", container=target)
                if target in d["containers"]:
                    d["containers"][target] = "exited"
            with_state(_do_stop)
            return 0

        if args[:1] == ["rm"]:
            target = args[-1]
            def _do_rm(d):
                record(d, "container_rm", container=target)
                d["containers"].pop(target, None)
            with_state(_do_rm)
            return 0
        return 0

    if cmd == "ip":
        if args[:2] == ["link", "show"]:
            dev = args[2] if len(args) > 2 else ""
            def _chk(d):
                if dev == "happ-xray":
                    return d.get("tun_up", False)
                if dev == "uap0":
                    return d.get("ap_iface_up", False)
                if dev == "wlp2s0":
                    return True
                return False
            if with_state(_chk):
                if dev == "happ-xray":
                    print("8: happ-xray: <POINTOPOINT,MULTICAST,NOARP,UP,LOWER_UP> mtu 1500 state UNKNOWN")
                elif dev == "uap0":
                    print("9: uap0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP")
                return 0
            print(f'Device "{{dev}}" does not exist.', file=sys.stderr)
            return 1
        if args[:3] == ["-4", "-o", "addr"] and "show" in args:
            def _addrs(d):
                lines = ["1: lo    inet 127.0.0.1/8 scope host lo"]
                if d.get("ap_ip_ready"):
                    lines.append("9: uap0    inet 10.77.0.1/24 brd 10.77.0.255 scope global uap0")
                return lines
            print("\\n".join(with_state(_addrs)))
            return 0
        if args[:2] == ["-4", "addr"] and "dev" in args:
            dev = args[args.index("dev") + 1]
            if dev == "happ-xray" and with_state(lambda d: d.get("tun_up", False)):
                print("    inet 10.255.0.1/30 scope global happ-xray")
            elif dev == "uap0" and with_state(lambda d: d.get("ap_ip_ready", False)):
                print("    inet 10.77.0.1/24 scope global uap0")
            return 0
        if args[:2] == ["-4", "route"] and "dev" in args:
            dev = args[args.index("dev") + 1]
            if dev == "happ-xray" and with_state(lambda d: d.get("tun_up", False)):
                print("default dev happ-xray scope link")
            return 0
        return 0

    if cmd == "curl":
        url = [a for a in args if a.startswith("http://") or a.startswith("https://")][-1]
        def _do_curl(d):
            record(d, "curl", url=url)
            if ":8082" in url:
                return d["containers"].get("rigel-searxng-agent") == "running" and not d.get("fail_searx_agent_health")
            if ":8081" in url:
                if "10.77.0.1" in url and not d.get("ap_ip_ready", False):
                    return False
                return d["containers"].get("rigel-searxng-personal") == "running" and not d.get("fail_searx_personal_health")
            if ":8000" in url:
                return d.get("hub_running", False) and not d.get("fail_hub_health")
            return False
        return 0 if with_state(_do_curl) else 7

    if cmd == "sudo":
        clean_args = list(args)
        if clean_args[:1] == ["-n"]:
            clean_args = clean_args[1:]
        env = dict(os.environ)
        while clean_args and "=" in clean_args[0] and not clean_args[0].startswith("/"):
            k, v = clean_args.pop(0).split("=", 1)
            env[k] = v
        net_action = None
        if clean_args and "rigel-net.sh" in " ".join(clean_args):
            for idx, tok in enumerate(clean_args):
                if tok in ("start", "stop", "check-tun", "health", "check"):
                    net_action = tok
                    break
        if net_action == "start":
            def _do_net_start(d):
                record(
                    d,
                    "net_start",
                    args=clean_args,
                    kill_switch=env.get("RIGEL_KILL_SWITCH", "0"),
                    adguard_dns=env.get("RIGEL_ADGUARD_DNS", ""),
                    tun_if=env.get("RIGEL_TUN_IF", ""),
                )
                if d.get("fail_net_start"):
                    return 1
                d["ap_iface_up"] = True
                if not d.get("keep_ap_ip_missing_after_net"):
                    d["ap_ip_ready"] = True
                Path({json.dumps(str(net_state_dir))}).mkdir(parents=True, exist_ok=True)
                return 0
            return with_state(_do_net_start)
        if net_action == "stop":
            def _do_net_stop(d):
                record(d, "net_stop", args=clean_args)
                d["ap_iface_up"] = False
                d["ap_ip_ready"] = False
            with_state(_do_net_stop)
            return 0
        return subprocess.call(clean_args, env=env)

    if cmd == "python":
        if len(args) >= 2 and args[0] == "-c" and "probe_dns_a_record" in args[1]:
            def _probe(d):
                ok = d["containers"].get("rigel-adguard") == "running" and not d.get("fail_adguard_dns", False)
                record(d, "probe_adguard_dns", ok=ok)
                return ok
            return 0 if with_state(_probe) else 1
        os.execv({json.dumps(str(VENV_PYTHON))}, [{json.dumps(str(VENV_PYTHON))}] + args)

    if cmd == "uvicorn":
        with_state(lambda d: (record(d, "uvicorn_start", args=args), d.__setitem__("hub_running", not d.get("fail_hub_health", False))))
        running = True
        def _sig(signum, frame):
            nonlocal running
            running = False
        signal.signal(signal.SIGTERM, _sig)
        signal.signal(signal.SIGINT, _sig)
        while running:
            time.sleep(0.1)
        with_state(lambda d: (record(d, "uvicorn_stop"), d.__setitem__("hub_running", False)))
        return 0

    return 0

if __name__ == "__main__":
    sys.exit(main())
""",
        encoding="utf-8",
    )

    for tool_name in ("podman", "docker", "ip", "curl", "sudo", "python", "uvicorn"):
        _make_executable(
            bin_dir / tool_name,
            f"#!/usr/bin/env bash\nexec {VENV_PYTHON} {helper_py} {tool_name} \"$@\"\n",
        )

    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["RIGEL_PYTHON_BIN"] = str(bin_dir / "python")
    env["RIGEL_UVICORN_BIN"] = str(bin_dir / "uvicorn")
    env["RIGEL_SUDO_BIN"] = str(bin_dir / "sudo")
    env["RIGEL_PASSWORD"] = "test-password-123"
    env["RIGEL_AP_PSK"] = "test-ap-passphrase-123"
    env["RIGEL_SKIP_BIND_PROBE"] = "1"
    env["RIGEL_NET_MOCK"] = "1"
    env["RIGEL_NET_STATE_DIR"] = str(net_state_dir)
    env["RIGEL_NM_UNMANAGED_CONF"] = str(nm_conf)
    env["RIGEL_BIND_WAIT_ITERS"] = "2"
    env["RIGEL_ADGUARD_WAIT_SEC"] = "1"
    env["RIGEL_SEARX_WAIT_SEC"] = "1"
    env["RIGEL_HUB_WAIT_SEC"] = "3"
    return hub, state_file, net_state_dir, env


def _read_state(state_file: Path) -> dict[str, Any]:
    with state_file.open(encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        return json.load(handle)


def _run_start(hub: Path, env: dict[str, str], *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(hub / "start.sh"), *flags],
        cwd=str(hub),
        env=env,
        capture_output=True,
        text=True,
        timeout=25,
    )


def _start_until_ready(
    hub: Path,
    state_file: Path,
    env: dict[str, str],
    *flags: str,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    proc = subprocess.Popen(
        ["bash", str(hub / "start.sh"), *flags],
        cwd=str(hub),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise AssertionError(f"start.sh exited prematurely ({proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}")
            st = _read_state(state_file)
            if st.get("hub_running") and any(e["op"] == "curl" and ":8000" in e["url"] for e in st["events"]):
                return proc, st
            time.sleep(0.05)
        proc.kill()
        out, err = proc.communicate()
        raise AssertionError(f"Timed out waiting for start.sh Hub readiness:\nSTDOUT:\n{out}\nSTDERR:\n{err}")
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
        raise



def _terminate_and_collect(proc: subprocess.Popen[str]) -> tuple[int, str, str]:
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=10)
    return proc.returncode, out, err


def test_gateway_lan_exact_startup_dependency_order(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path)
    proc, st = _start_until_ready(hub, state_file, env, "--gateway-lan")
    rc, out, err = _terminate_and_collect(proc)

    events = st["events"]
    adguard_up_idx = next(i for i, e in enumerate(events) if e["op"] == "compose_up" and e["services"] == ["adguardhome"])
    adguard_dns_idx = next(i for i, e in enumerate(events) if e["op"] == "probe_adguard_dns" and e["ok"])
    net_start_idx = next(i for i, e in enumerate(events) if e["op"] == "net_start")
    agent_up_idx = next(i for i, e in enumerate(events) if e["op"] == "compose_up" and e["services"] == ["searxng-agent"])
    personal_up_idx = next(i for i, e in enumerate(events) if e["op"] == "compose_up" and e["services"] == ["searxng-personal"])
    uvicorn_idx = next(i for i, e in enumerate(events) if e["op"] == "uvicorn_start")

    assert adguard_up_idx < adguard_dns_idx < net_start_idx < agent_up_idx < personal_up_idx < uvicorn_idx
    assert events[personal_up_idx]["personal_bind"] == "10.77.0.1"
    assert events[personal_up_idx]["ap_ip_ready"] is True
    assert events[net_start_idx]["adguard_dns"] == "127.0.0.1#5354"
    assert "--gateway" in events[net_start_idx]["args"]
    assert "uvicorn" not in events[adguard_up_idx]["services"]
    assert "searxng-personal" not in events[adguard_up_idx]["services"]
    assert "searxng-agent" not in events[adguard_up_idx]["services"]
    assert "uvicorn" not in events[personal_up_idx]["services"]

    final_st = _read_state(state_file)
    assert final_st["ap_iface_up"] is False
    assert final_st["ap_ip_ready"] is False
    assert final_st["containers"] == {"unrelated-caddy": "running"}, f"Unexpected leftover containers: {final_st['containers']}"
    assert rc in (0, 143, -signal.SIGTERM)
    assert "Rigel AI Hub healthz OK (http://10.77.0.1:8000/healthz)" in out, f"STDERR:\n{err}"


def test_personal_searxng_blocked_before_ap_address_exists(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(
        tmp_path,
        {"keep_ap_ip_missing_after_net": True},
    )
    res = _run_start(hub, env, "--gateway-lan")
    assert res.returncode != 0

    st = _read_state(state_file)
    ops = [e for e in st["events"]]
    # Must NOT have attempted compose up for searxng-personal when 10.77.0.1 is absent
    assert not any(e["op"] == "compose_up" and "searxng-personal" in e["services"] for e in ops)
    assert "Personal SearXNG" not in res.stderr  # Aborts right after rigel-net.sh IP check
    assert "10.77.0.1" in res.stderr and "not available on any host interface" in res.stderr
    # Transactional rollback must clean AdGuard and AP networking, keeping unrelated container
    assert st["containers"] == {"unrelated-caddy": "running"}
    assert any(e["op"] == "net_stop" for e in ops)


def test_direct_unit_guard_rejects_searxng_personal_when_ap_ip_missing(tmp_path: Path) -> None:
    """Verify _start_and_verify_searx_unit rejects 10.77.0.1 bind without calling podman compose."""
    hub, state_file, _, env = _init_sandbox(tmp_path, {"ap_ip_ready": False})
    funcs = hub / "_start_funcs.sh"
    src_lines = []
    for line in (hub / "start.sh").read_text(encoding="utf-8").splitlines():
        if line.startswith('if [[ "$MODE" == "search-only"'):
            break
        src_lines.append(line)
    funcs.write_text("\n".join(src_lines) + "\n", encoding="utf-8")
    script = f"""
set -euo pipefail
source "{funcs}"
trap - EXIT INT TERM
ROLLBACK_ON_EXIT=0
_start_and_verify_searx_unit "searxng-personal" "rigel-searxng-personal" "10.77.0.1" "8081" "10.77.0.1" 1 1 "Personal SearXNG"
"""
    res = subprocess.run(["bash", "-c", script], cwd=str(hub), env=env, capture_output=True, text=True)
    assert res.returncode != 0
    assert "Personal SearXNG bind address '10.77.0.1' is not available on any host interface" in res.stderr
    st = _read_state(state_file)
    assert not any(e["op"] == "compose_up" for e in st["events"])


def test_adguard_compose_failure_reports_adguard_and_stops_cleanly(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path, {"fail_adguard_compose": True})
    res = _run_start(hub, env, "--gateway-lan")
    assert res.returncode != 0
    assert "AdGuard Home" in res.stderr
    assert "Personal SearXNG" not in res.stderr

    st = _read_state(state_file)
    assert not any(e["op"] == "net_start" for e in st["events"])
    assert not any(e["op"] == "compose_up" and "searxng-personal" in e["services"] for e in st["events"])
    assert st["containers"] == {"unrelated-caddy": "running"}


def test_adguard_dns_readiness_failure_triggers_rollback(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path, {"fail_adguard_dns": True})
    res = _run_start(hub, env, "--gateway-lan")
    assert res.returncode != 0
    assert "AdGuard Home DNS on 127.0.0.1:5354 failed readiness verification" in res.stderr
    st = _read_state(state_file)
    assert not any(e["op"] == "net_start" for e in st["events"])
    assert st["containers"] == {"unrelated-caddy": "running"}


def test_personal_searxng_failure_reports_personal_searxng_not_adguard_and_rolls_back(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path, {"fail_searx_personal_compose": True})
    res = _run_start(hub, env, "--gateway-lan")
    assert res.returncode != 0
    assert "Personal SearXNG (rigel-searxng-personal) failed to start on 10.77.0.1:8081" in res.stderr
    assert "Failed to start AdGuard Home DNS" not in res.stderr

    st = _read_state(state_file)
    assert any(e["op"] == "net_start" for e in st["events"])
    assert any(e["op"] == "net_stop" for e in st["events"])
    assert any(e["op"] == "probe_adguard_dns" and e["ok"] for e in st["events"])
    # Partial created container rigel-searxng-personal, plus agent & adguard must ALL be cleaned up
    assert st["containers"] == {"unrelated-caddy": "running"}, f"Leftover containers after rollback: {st['containers']}"
    removed = [e["container"] for e in st["events"] if e["op"] == "container_rm"]
    assert {"rigel-searxng-personal", "rigel-searxng-agent", "rigel-adguard"}.issubset(set(removed))


def test_hub_health_failure_rolls_back_containers_and_network(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path, {"fail_hub_health": True})
    env["RIGEL_HUB_WAIT_SEC"] = "1"
    res = _run_start(hub, env, "--gateway-lan")
    assert res.returncode != 0
    assert "did not respond on /healthz" in res.stderr

    st = _read_state(state_file)
    assert any(e["op"] == "uvicorn_start" for e in st["events"])
    assert any(e["op"] == "net_stop" for e in st["events"])
    assert st["containers"] == {"unrelated-caddy": "running"}
    assert st["ap_iface_up"] is False
    assert st["ap_ip_ready"] is False


def test_searxng_agent_failure_reports_ai_searxng_and_rolls_back(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path, {"fail_searx_agent_compose": True})
    res = _run_start(hub, env, "--gateway-lan")
    assert res.returncode != 0
    assert "AI SearXNG (rigel-searxng-agent) failed to start on 127.0.0.1:8082" in res.stderr
    assert "AdGuard" not in res.stderr or "AdGuard Home DNS healthy" in res.stdout

    st = _read_state(state_file)
    assert any(e["op"] == "net_stop" for e in st["events"])
    assert st["containers"] == {"unrelated-caddy": "running"}


def test_gateway_lan_kill_switch_and_no_adguard_options_preserved(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path)
    proc, st = _start_until_ready(hub, state_file, env, "--gateway-lan", "--kill-switch")
    _terminate_and_collect(proc)

    net_ev = next(e for e in st["events"] if e["op"] == "net_start")
    assert net_ev["kill_switch"] == "1"
    assert "--kill-switch" in net_ev["args"]
    assert net_ev["tun_if"] == "happ-xray"
    assert net_ev["adguard_dns"] == "127.0.0.1#5354"

    # Now verify --gateway-lan --no-adguard skips AdGuard cleanly
    hub2, state_file2, _, env2 = _init_sandbox(tmp_path / "run2")
    proc2, st2 = _start_until_ready(hub2, state_file2, env2, "--gateway-lan", "--no-adguard")
    _terminate_and_collect(proc2)
    assert not any(e["op"] == "compose_up" and "adguardhome" in e["services"] for e in st2["events"])
    net_ev2 = next(e for e in st2["events"] if e["op"] == "net_start")
    assert net_ev2["adguard_dns"] == ""


def test_private_lan_and_offline_lan_regressions(tmp_path: Path) -> None:
    # Private LAN: network starts BEFORE searxng-personal binds 10.77.0.1:8081
    hub_p, state_p, _, env_p = _init_sandbox(tmp_path / "priv")
    proc_p, st_p = _start_until_ready(hub_p, state_p, env_p, "--private-lan")
    _terminate_and_collect(proc_p)

    net_idx = next(i for i, e in enumerate(st_p["events"]) if e["op"] == "net_start")
    pers_idx = next(i for i, e in enumerate(st_p["events"]) if e["op"] == "compose_up" and e["services"] == ["searxng-personal"])
    assert net_idx < pers_idx
    assert "--private" in st_p["events"][net_idx]["args"]
    assert st_p["events"][pers_idx]["personal_bind"] == "10.77.0.1"
    assert not any(e["op"] == "compose_up" and "adguardhome" in e["services"] for e in st_p["events"])

    # Offline LAN: succeeds even when no container runtime is available
    hub_o, state_o, _, env_o = _init_sandbox(tmp_path / "off", {"no_container_runtime": True})
    proc_o, st_o = _start_until_ready(hub_o, state_o, env_o, "--offline-lan")
    rc_o, out_o, _ = _terminate_and_collect(proc_o)
    assert rc_o in (0, 143, -signal.SIGTERM)
    assert "Offline LAN mode active" in out_o
    assert "--offline" in next(e for e in st_o["events"] if e["op"] == "net_start")["args"]


def test_repeated_gateway_startup_and_stop_sh_cycles(tmp_path: Path) -> None:
    hub, state_file, _, env = _init_sandbox(tmp_path)
    for cycle in range(2):
        proc, st = _start_until_ready(hub, state_file, env, "--gateway-lan")
        assert st["containers"].get("rigel-adguard") == "running"
        assert st["containers"].get("rigel-searxng-agent") == "running"
        assert st["containers"].get("rigel-searxng-personal") == "running"
        _terminate_and_collect(proc)

        stop_res = subprocess.run(
            ["bash", str(hub / "stop.sh")],
            cwd=str(hub),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert stop_res.returncode == 0, f"cycle {cycle} stop.sh failed: {stop_res.stderr}"
        after_st = _read_state(state_file)
        assert after_st["containers"] == {"unrelated-caddy": "running"}
        assert after_st["ap_ip_ready"] is False


def test_real_rigel_net_gateway_stage_ordering_and_rollback(tmp_path: Path) -> None:
    """Execute the actual rigel-net.sh script against mocked net tools and verify stage order."""
    hub = tmp_path / "hub"
    hub.mkdir(parents=True, exist_ok=True)
    shutil.copytree(HUB_ROOT / "infrastructure", hub / "infrastructure")
    net_sh = hub / "infrastructure" / "networking" / "rigel-net.sh"

    state_dir = tmp_path / "netstate"
    nm_conf = tmp_path / "99-rigel-uap0-unmanaged.conf"
    net_log = tmp_path / "net_ops.log"
    fail_flag = tmp_path / "fail_dnsmasq"
    ip_ready_flag = tmp_path / "uap0_ip_ready"
    ap_up_flag = tmp_path / "uap0_up"
    tun_up_flag = tmp_path / "tun_up"
    tun_up_flag.write_text("1", encoding="utf-8")

    nbin = tmp_path / "nbin"
    nbin.mkdir()

    def wbin(name: str, body: str) -> None:
        _make_executable(nbin / name, "#!/usr/bin/env bash\nset -euo pipefail\n" + body)

    wbin(
        "iw",
        f"""
echo "iw $*" >> "{net_log}"
if [[ "$*" == "dev" ]]; then
  echo "Interface wlp2s0"
  echo "  type managed"
  exit 0
fi
if [[ "$*" == "dev wlp2s0 info" ]]; then
  echo "wiphy 0"
  echo "channel 36"
  exit 0
fi
if [[ "$*" == "phy phy0 info" ]]; then
  echo "valid interface combinations: * #{{ managed }} <= 1, #{{ AP }} <= 1"
  exit 0
fi
if [[ "$*" == *"interface add uap0"* ]]; then
  touch "{ap_up_flag}"
  exit 0
fi
if [[ "$*" == "dev uap0 del" ]]; then
  rm -f "{ap_up_flag}" "{ip_ready_flag}"
  exit 0
fi
exit 0
""",
    )
    wbin(
        "ip",
        f"""
echo "ip $*" >> "{net_log}"
if [[ "$*" == "link show happ-xray"* ]]; then
  [[ -f "{tun_up_flag}" ]] || exit 1
  echo "8: happ-xray: <POINTOPOINT,MULTICAST,NOARP,UP,LOWER_UP> mtu 1500"
  exit 0
fi
if [[ "$*" == "link show uap0"* ]]; then
  [[ -f "{ap_up_flag}" ]] || exit 1
  echo "9: uap0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500"
  exit 0
fi
if [[ "$*" == "-4 -o addr show dev uap0"* ]]; then
  if [[ -f "{ip_ready_flag}" ]]; then
    echo "9: uap0    inet 10.77.0.1/24 brd 10.77.0.255 scope global uap0"
  fi
  exit 0
fi
if [[ "$*" == *"addr replace 10.77.0.1/24 dev uap0"* ]]; then
  touch "{ip_ready_flag}"
  exit 0
fi
if [[ "$*" == "-4 addr show dev happ-xray"* ]]; then
  [[ -f "{tun_up_flag}" ]] && echo "    inet 10.255.0.1/30 dev happ-xray"
  exit 0
fi
exit 0
""",
    )
    wbin(
        "nft",
        f"""
echo "nft $*" >> "{net_log}"
cat >/dev/null || true
exit 0
""",
    )
    wbin(
        "sysctl",
        f"""
if [[ "${{1:-}}" == "-n" ]]; then
  echo "0"
  exit 0
fi
echo "sysctl $*" >> "{net_log}"
exit 0
""",
    )
    wbin("ufw", "exit 1\n")
    wbin("nmcli", "exit 0\n")
    wbin("iptables", "exit 1\n")
    wbin(
        "hostapd",
        f"""
echo "hostapd $*" >> "{net_log}"
pidf=""
shift_next=0
for a in "$@"; do
  if [[ "$shift_next" == "1" ]]; then
    pidf="$a"
    break
  fi
  [[ "$a" == "-P" ]] && shift_next=1
done
nohup sleep 20 </dev/null >/dev/null 2>&1 &
echo "$!" > "$pidf"
exit 0
""",
    )
    wbin(
        "dnsmasq",
        f"""
echo "dnsmasq $*" >> "{net_log}"
if [[ -f "{fail_flag}" ]]; then
  exit 1
fi
conf="${{1#--conf-file=}}"
pidf="$(grep -E '^pid-file=' "$conf" | cut -d= -f2)"
nohup sleep 20 </dev/null >/dev/null 2>&1 &
echo "$!" > "$pidf"
exit 0
""",
    )
    wbin(
        "ss",
        f"""
pidf="{state_dir}/dnsmasq.pid"
if [[ -f "$pidf" ]]; then
  dpid="$(cat "$pidf" 2>/dev/null || true)"
  if [[ -n "$dpid" ]] && kill -0 "$dpid" 2>/dev/null; then
    if [[ "$*" == *":53"* ]]; then
      echo "UNCONN 0 0 10.77.0.1:53 0.0.0.0:* users:((\\"dnsmasq\\",pid=$dpid,fd=4))"
    elif [[ "$*" == *":67"* ]]; then
      echo "UNCONN 0 0 0.0.0.0%uap0:67 0.0.0.0:* users:((\\"dnsmasq\\",pid=$dpid,fd=5))"
    fi
  fi
fi
exit 0
""",
    )

    nenv = dict(os.environ)
    nenv["PATH"] = f"{nbin}:{nenv.get('PATH', '')}"
    nenv["RIGEL_NET_TEST_MODE"] = "1"
    nenv["RIGEL_NET_STATE_DIR"] = str(state_dir)
    nenv["RIGEL_NM_UNMANAGED_CONF"] = str(nm_conf)
    nenv["RIGEL_NET_CONFIRM"] = "1"
    nenv["RIGEL_AP_PSK"] = "test-ap-passphrase-123"

    # check-tun succeeds then fails cleanly when tun drops
    ct_ok = subprocess.run(["bash", str(net_sh), "check-tun", "--tun", "happ-xray"], env=nenv, capture_output=True, text=True)
    assert ct_ok.returncode == 0
    tun_up_flag.unlink()
    ct_fail = subprocess.run(["bash", str(net_sh), "check-tun", "--tun", "happ-xray"], env=nenv, capture_output=True, text=True)
    assert ct_fail.returncode != 0
    assert "happ-xray" in ct_fail.stderr
    tun_up_flag.write_text("1", encoding="utf-8")

    # Start gateway-lan + kill-switch and verify strict internal ordering
    st_res = subprocess.run(
        ["bash", str(net_sh), "start", "--gateway", "--kill-switch", "--tun", "happ-xray", "--adguard-dns", "127.0.0.1#5354"],
        env=nenv,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert st_res.returncode == 0, f"STDERR:\n{st_res.stderr}"
    lines = net_log.read_text(encoding="utf-8").splitlines()
    idx_ip = next(i for i, l in enumerate(lines) if "ip addr replace 10.77.0.1/24 dev uap0" in l)
    idx_nft = next(i for i, l in enumerate(lines) if l.startswith("nft -f -"))
    idx_hostapd = next(i for i, l in enumerate(lines) if l.startswith("hostapd "))
    idx_dnsmasq = next(i for i, l in enumerate(lines) if l.startswith("dnsmasq "))
    assert idx_ip < idx_nft < idx_hostapd < idx_dnsmasq
    assert "server=127.0.0.1#5354" in (state_dir / "dnsmasq-servers.conf").read_text(encoding="utf-8")

    stop_res = subprocess.run(["bash", str(net_sh), "stop"], env=nenv, capture_output=True, text=True, timeout=15)
    assert stop_res.returncode == 0
    assert not ap_up_flag.exists()
    assert not ip_ready_flag.exists()

    # Now inject dnsmasq failure and assert transactional rollback cleans up hostapd/uap0/state
    net_log.write_text("", encoding="utf-8")
    fail_flag.write_text("1", encoding="utf-8")
    fail_res = subprocess.run(
        ["bash", str(net_sh), "start", "--gateway", "--tun", "happ-xray", "--adguard-dns", "127.0.0.1#5354"],
        env=nenv,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert fail_res.returncode != 0
    assert not ap_up_flag.exists()
    assert not ip_ready_flag.exists()
    assert not (state_dir / "hostapd.pid").exists()
    assert not (state_dir / "mode").exists()
