"""Tests for Docker Compose port bindings, pinned image, nftables safety, and local vendor assets."""

from __future__ import annotations

from pathlib import Path
import re

HUB_ROOT = Path(__file__).resolve().parents[1]


def test_docker_compose_pins_image_and_binds_agent_to_loopback():
    compose = (HUB_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "@sha256:" in compose
    assert '"127.0.0.1:8082:8080"' in compose
    assert "0.0.0.0:8082" not in compose
    assert "0.0.0.0:8081" not in compose


def test_networking_scripts_preserve_host_firewall_and_restrict_ipv6():
    tpl = (HUB_ROOT / "infrastructure" / "networking" / "nftables.conf.tpl").read_text(encoding="utf-8")
    script = (HUB_ROOT / "infrastructure" / "networking" / "rigel-net.sh").read_text(encoding="utf-8")
    assert "flush ruleset" not in tpl
    assert "flush ruleset" not in script
    assert "table inet rigel_hub" in tpl
    assert "meta nfproto ipv6 drop" in tpl
    assert "RIGEL_NET_CONFIRM" in script


def test_frontend_has_no_external_cdns_and_local_vendors_exist():
    html = (HUB_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"https?://(cdn|unpkg|jsdelivr|cdnjs)", html, re.IGNORECASE)
    assert "serviceWorker" not in html
    for rel in (
        "frontend/js/icons.js",
        "frontend/vendor/marked.umd.js",
        "frontend/vendor/purify.min.js",
        "frontend/vendor/katex/katex.min.js",
        "frontend/vendor/katex/katex.min.css",
        "frontend/vendor/hljs/highlight.min.js",
        "frontend/vendor/hljs/github-dark.min.css",
        "frontend/vendor/hljs/github.min.css",
    ):
        assert (HUB_ROOT / rel).is_file(), f"Missing bundled vendor asset: {rel}"


def test_default_port_8000_configured_across_infra():
    tpl = (HUB_ROOT / "infrastructure" / "networking" / "nftables.conf.tpl").read_text(encoding="utf-8")
    ex = (HUB_ROOT / "config.example.toml").read_text(encoding="utf-8")
    assert "8000, 8081, 8082, 18081" in tpl
    assert "port = 8000" in ex


def test_rootless_podman_scripts_and_socket_security():
    start_sh = (HUB_ROOT / "start.sh").read_text(encoding="utf-8")
    stop_sh = (HUB_ROOT / "stop.sh").read_text(encoding="utf-8")
    compose = (HUB_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for key in ("SEARXNG_PERSONAL_SECRET", "SEARXNG_AGENT_SECRET"):
        assert key in compose
        assert key in start_sh
    assert "podman compose up -d" in start_sh
    assert "podman compose down" in stop_sh or "podman stop" in stop_sh
    assert "podman.sock" in start_sh
    assert "tcp://" not in start_sh
    assert "privileged: true" not in compose


def test_offline_lan_and_ap_lifecycle_guarantees():
    net_sh = (HUB_ROOT / "infrastructure" / "networking" / "rigel-net.sh").read_text(encoding="utf-8")
    start_sh = (HUB_ROOT / "start.sh").read_text(encoding="utf-8")
    stop_sh = (HUB_ROOT / "stop.sh").read_text(encoding="utf-8")

    # Offline LAN mode wiring & strict default-deny isolation
    assert "--offline-lan" in start_sh
    assert "rigel.local:8000" in start_sh
    assert "--offline" in net_sh
    assert "no-resolv" in net_sh
    assert "address=/rigel.local/" in net_sh
    assert 'iifname "${AP_IF}" tcp dport { 53, 8000, 8081 } accept' in net_sh
    assert 'iifname "${AP_IF}" drop' in net_sh

    # Lifecycle safety: Rigel-scoped process matching, socket ownership checks, transactional rollback & Ctrl+C cleanup
    assert "_stop_rigel_process" in net_sh
    assert "_verify_dhcp_dns_ports_free" in net_sh
    assert "_verify_dnsmasq_sockets_owned" in net_sh
    assert "trap '_rollback_tx' ERR" in net_sh
    assert "trap cleanup EXIT INT TERM" in start_sh
    assert 'rigel-net.sh" stop' in start_sh
    assert 'rigel-net.sh" stop' in stop_sh
    assert "dnsmasq.pid" in stop_sh and "hostapd.pid" in stop_sh
