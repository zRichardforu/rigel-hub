"""Non-destructive tests for Gateway LAN (--gateway-lan, --kill-switch), Happ/Xray nftables, and AdGuard Home."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from scripts.render_adguard_config import render_adguard_runtime


HUB_ROOT = Path(__file__).resolve().parents[1]


def test_networking_scripts_syntax_and_safety():
    for rel in (
        "start.sh",
        "stop.sh",
        "infrastructure/networking/rigel-net.sh",
    ):
        cp = subprocess.run(["bash", "-n", str(HUB_ROOT / rel)], capture_output=True, text=True)
        assert cp.returncode == 0, f"Syntax error in {rel}: {cp.stderr}"

    # Verify _stop_rigel_process never prints empty "(PID )..." on empty PID list
    net_sh = HUB_ROOT / "infrastructure" / "networking" / "rigel-net.sh"
    cp_pid = subprocess.run(
        [
            "bash",
            "-c",
            f"""
set -euo pipefail
source <(sed -n '/^_stop_rigel_process()/,/^}}/p' "{net_sh}")
tgt="/tmp/nonexistent-rigel-""test-check.conf"
out="$(_stop_rigel_process "/tmp/nonexistent-rigel-test.pid" "$tgt" "Rigel hostapd" 2>&1)"
echo "$out"
""",
        ],
        capture_output=True,
        text=True,
    )
    assert cp_pid.returncode == 0
    assert "(PID )" not in cp_pid.stdout
    assert "Stopping" not in cp_pid.stdout

    # start.sh rejects --kill-switch without --gateway-lan cleanly
    ks_fail = subprocess.run(
        ["bash", str(HUB_ROOT / "start.sh"), "--kill-switch"],
        cwd=str(HUB_ROOT),
        capture_output=True,
        text=True,
    )
    assert ks_fail.returncode == 2
    assert "--gateway-lan" in ks_fail.stderr


def test_private_lan_and_gateway_nftables_isolation_policies():
    priv_tpl = (HUB_ROOT / "infrastructure" / "networking" / "nftables.conf.tpl").read_text(encoding="utf-8")
    gw_tpl = (HUB_ROOT / "infrastructure" / "networking" / "nftables-gateway.conf.tpl").read_text(encoding="utf-8")

    # Private LAN must NOT masquerade or forward AP clients across WAN
    assert 'oifname "__STA_IF__" masquerade' not in priv_tpl
    assert 'iifname "__AP_IF__" drop' in priv_tpl

    # Gateway LAN must route/masquerade ONLY via __TUN_IF__ and explicitly drop __STA_IF__ forwarding + IPv6
    assert 'iifname "__AP_IF__" oifname "__TUN_IF__" ip saddr __AP_SUBNET__ accept' in gw_tpl
    assert 'iifname "__AP_IF__" oifname "__STA_IF__" drop' in gw_tpl
    assert 'ip saddr __AP_SUBNET__ oifname "__TUN_IF__" masquerade' in gw_tpl
    assert 'iifname "__AP_IF__" tcp dport { 8082, 18081, 3000, 5354 } drop' in gw_tpl
    assert "meta nfproto ipv6 drop" in gw_tpl

    # Compose pins AdGuard digest and binds DNS/UI strictly to localhost
    compose = (HUB_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "docker.io/adguard/adguardhome:latest@sha256:" in compose
    assert '127.0.0.1:${RIGEL_ADGUARD_DNS_PORT:-5354}' in compose
    assert '127.0.0.1:${RIGEL_ADGUARD_WEB_PORT:-3000}' in compose
    assert "0.0.0.0:3000" not in compose
    assert "0.0.0.0:53" not in compose


def test_render_adguard_config_and_check_config_and_health(tmp_path: Path):
    (tmp_path / "infrastructure" / "adguard").mkdir(parents=True)
    shutil.copy(
        HUB_ROOT / "infrastructure" / "adguard" / "AdGuardHome.yaml.tpl",
        tmp_path / "infrastructure" / "adguard" / "AdGuardHome.yaml.tpl",
    )
    shutil.copy(HUB_ROOT / "config.example.toml", tmp_path / "config.toml")

    out_yaml = render_adguard_runtime(base_dir=tmp_path)
    assert out_yaml.is_file()
    txt = out_yaml.read_text(encoding="utf-8")
    assert "port: 5354" in txt
    assert "address: 0.0.0.0:3000" in txt
    assert "domain: rigel.local" in txt
    assert "answer: 10.77.0.1" in txt
    assert "$2b$" in txt or "$2a$" in txt

    env_txt = (tmp_path / "data" / "adguard.env").read_text(encoding="utf-8")
    assert "ADGUARD_ADMIN_USER=rigel" in env_txt
    assert "ADGUARD_ADMIN_PASSWORD=" in env_txt
    assert (tmp_path / "data" / "adguard.env").stat().st_mode & 0o777 == 0o600

    # If Podman + pinned AdGuard image are installed on host, validate YAML directly with AdGuardHome --check-config
    if shutil.which("podman"):
        has_img = subprocess.run(
            ["podman", "image", "exists", "docker.io/adguard/adguardhome@sha256:53ab56791bd418ba6675f8a57ff48e4c24333cfe01dd522af9373d33527ce54d"],
            capture_output=True,
        )
        if has_img.returncode == 0:
            chk = subprocess.run(
                [
                    "podman",
                    "run",
                    "--rm",
                    "-v",
                    f"{tmp_path / 'data' / 'adguard' / 'conf'}:/opt/adguardhome/conf:Z",
                    "-v",
                    f"{tmp_path / 'data' / 'adguard' / 'work'}:/opt/adguardhome/work:Z",
                    "docker.io/adguard/adguardhome@sha256:53ab56791bd418ba6675f8a57ff48e4c24333cfe01dd522af9373d33527ce54d",
                    "--check-config",
                    "--no-check-update",
                    "-c",
                    "/opt/adguardhome/conf/AdGuardHome.yaml",
                    "-w",
                    "/opt/adguardhome/work",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk.returncode == 0, f"AdGuard config check failed: {chk.stdout}\n{chk.stderr}"

    # Verify /api/health reports networking.gateway_tunnel and networking.adguard
    app = create_app(config_path=tmp_path / "config.toml", base_dir=tmp_path)
    client = TestClient(app)
    csrf = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"}).json()["csrf_token"]
    h = client.get("/api/health", headers={"X-CSRF-Token": csrf})
    assert h.status_code == 200
    net = h.json()["networking"]
    assert net["gateway_tunnel"]["interface"] == "happ-xray"
    assert net["adguard"]["dns_listen"] == "127.0.0.1:5354"
