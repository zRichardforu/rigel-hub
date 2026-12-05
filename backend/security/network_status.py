"""Read-only diagnostics for Rigel Gateway LAN (Happ/Xray TUN), AP state, and AdGuard Home DNS."""

from __future__ import annotations

import shutil
import socket
import struct
import subprocess
from pathlib import Path
from typing import Any

from backend.config.schema import AppConfig


def _build_dns_a_query(domain: str) -> bytes:
    tx_id = 0x5247
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
    labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in domain.strip(".").split(".") if p) + b"\x00"
    question = labels + struct.pack("!HH", 1, 1)  # QTYPE=A, QCLASS=IN
    return header + question


def probe_dns_a_record(host: str, port: int, domain: str = "rigel.local", timeout_s: float = 0.4) -> bool:
    """Send a minimal UDP DNS A query and verify a valid response for TX ID matches."""
    pkt = _build_dns_a_query(domain)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout_s)
            sock.sendto(pkt, (host, port))
            resp, _ = sock.recvfrom(512)
            return len(resp) >= 12 and resp[:2] == pkt[:2]
    except OSError:
        return False


def inspect_gateway_and_adguard(cfg: AppConfig) -> dict[str, Any]:
    """Inspect Happ/Xray TUN state, Rigel AP state directory, and AdGuard Home DNS readiness."""
    net = cfg.networking
    tun_if = net.tun_interface or "happ-xray"
    tun_present = False
    tun_up = False
    tun_default_route = False

    if shutil.which("ip"):
        try:
            lp = subprocess.run(["ip", "link", "show", tun_if], capture_output=True, text=True, timeout=2, check=False)
            if lp.returncode == 0:
                tun_present = True
                tun_up = "UP" in lp.stdout
            rp = subprocess.run(["ip", "-4", "route", "show", "default", "dev", tun_if], capture_output=True, text=True, timeout=2, check=False)
            if rp.returncode == 0 and rp.stdout.strip():
                tun_default_route = True
        except Exception:
            pass

    state_dir = Path("/run/rigel-hub-net")
    ap_mode = (state_dir / "mode").read_text(encoding="utf-8").strip() if (state_dir / "mode").is_file() else "inactive"
    ks_state = (state_dir / "killswitch.state").read_text(encoding="utf-8").strip() if (state_dir / "killswitch.state").is_file() else "none"

    adguard_container: dict[str, str] | None = None
    podman_bin = shutil.which("podman")
    if podman_bin:
        try:
            cp = subprocess.run(
                [podman_bin, "ps", "--filter", "name=rigel-adguard", "--format", "{{.Names}}|{{.State}}|{{.Ports}}"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            for line in cp.stdout.splitlines():
                if "|" in line and "rigel-adguard" in line:
                    n, s, prt = line.split("|", 2)
                    adguard_container = {"name": n.strip(), "state": s.strip(), "ports": prt.strip()}
                    break
        except Exception:
            pass

    adguard_dns_ok = probe_dns_a_record(net.adguard_bind_host, net.adguard_dns_port, "rigel.local")
    return {
        "ap_mode": ap_mode,
        "kill_switch_state": ks_state,
        "gateway_tunnel": {
            "interface": tun_if,
            "present": tun_present,
            "up": tun_up,
            "default_route": tun_default_route,
        },
        "adguard": {
            "enabled": bool(net.adguard_enabled),
            "dns_listen": f"{net.adguard_bind_host}:{net.adguard_dns_port}",
            "web_listen": f"{net.adguard_bind_host}:{net.adguard_web_port}",
            "dns_ok": adguard_dns_ok,
            "container": adguard_container,
        },
    }
