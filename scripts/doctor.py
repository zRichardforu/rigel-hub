"""System, dependency, hardware, port, model, sandbox, and network diagnostic tool."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.loader import discover_inspect_binary, discover_server_binary, load_config
from backend.inference.capabilities import probe_backend_capabilities
from backend.inference.rigel import RigelCppBackend
from backend.models.catalog import ModelCatalog
from backend.models.memory import probe_system_memory
from backend.security.network_status import inspect_gateway_and_adguard


def _check_port_free(host: str, port: int) -> str:
    import errno
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, port))
            return "FREE"
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            return "IN USE"
        if exc.errno == errno.EADDRNOTAVAIL:
            return "INACTIVE (interface IP not up)"
        return f"ERR ({exc.errno})"


def run_doctor(as_json: bool = False) -> int:
    cfg, cfg_path = load_config(base_dir=HUB_ROOT)
    req_mods = [
        "fastapi",
        "uvicorn",
        "httpx",
        "pydantic",
        "trafilatura",
        "bs4",
        "pypdf",
        "PIL",
        "numpy",
        "sympy",
        "scipy",
        "matplotlib",
        "pandas",
    ]
    deps = {}
    for mod in req_mods:
        try:
            importlib.import_module(mod)
            deps[mod] = True
        except Exception:
            deps[mod] = False

    server_bin = discover_server_binary(cfg.inference.binary_path, cfg.inference.source_dir)
    inspect_bin = discover_inspect_binary(cfg.inference.inspect_binary_path, cfg.inference.source_dir)
    rigel_backend = RigelCppBackend(cfg)
    backend_provenance = rigel_backend.provenance()
    backend_caps = probe_backend_capabilities(server_bin, inspect_bin)
    sys_mem = probe_system_memory(inspect_bin)

    catalog = ModelCatalog(cfg)
    entries = catalog.scan()

    docker_bin = shutil.which("docker")
    docker_daemon = False
    if docker_bin:
        try:
            p = subprocess.run([docker_bin, "info"], capture_output=True, timeout=4, check=False)
            docker_daemon = p.returncode == 0
        except Exception:
            docker_daemon = False

    podman_bin = shutil.which("podman")
    podman_rootless = False
    podman_network = ""
    podman_compose_ok = False
    podman_socket_path = f"/run/user/{os.getuid()}/podman/podman.sock"
    podman_socket_ready = os.path.exists(podman_socket_path)
    searx_containers: list[dict[str, str]] = []
    if podman_bin:
        try:
            pi = subprocess.run(
                [podman_bin, "info", "--format", "{{.Host.Security.Rootless}}|{{.Host.NetworkBackend}}"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if pi.returncode == 0 and "|" in pi.stdout:
                rl, netb = pi.stdout.strip().split("|", 1)
                podman_rootless = rl.lower() == "true"
                podman_network = netb.strip()
        except Exception:
            pass
        try:
            pc = subprocess.run([podman_bin, "compose", "version"], capture_output=True, timeout=4, check=False)
            podman_compose_ok = pc.returncode == 0
        except Exception:
            podman_compose_ok = False
        try:
            pps = subprocess.run(
                [podman_bin, "ps", "--filter", "name=rigel-searxng", "--format", "{{.Names}}|{{.State}}|{{.Ports}}"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if pps.returncode == 0:
                for line in pps.stdout.splitlines():
                    if "|" in line:
                        n, s, prt = line.split("|", 2)
                        searx_containers.append({"name": n.strip(), "state": s.strip(), "ports": prt.strip()})
        except Exception:
            pass

    bwrap_bin = shutil.which("bwrap")

    ports = {
        f"{cfg.server.host}:{cfg.server.port} (AI Hub)": _check_port_free(cfg.server.host, cfg.server.port),
        f"{cfg.inference.host}:{cfg.inference.port} (Inference)": _check_port_free(cfg.inference.host, cfg.inference.port),
        "127.0.0.1:8082 (AI SearXNG)": _check_port_free("127.0.0.1", 8082),
        "127.0.0.1:8081 (Personal SearXNG local)": _check_port_free("127.0.0.1", 8081),
        f"{cfg.server.private_lan_host}:8081 (Personal SearXNG LAN)": _check_port_free(
            cfg.server.private_lan_host, 8081
        ),
    }

    net_script = HUB_ROOT / "infrastructure" / "networking" / "rigel-net.sh"
    wifi_check = ""
    ap_health = ""
    if net_script.is_file():
        wp = subprocess.run(
            ["bash", str(net_script), "check"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        wifi_check = (wp.stdout or wp.stderr).strip()
        hp = subprocess.run(
            ["bash", str(net_script), "health"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        ap_health = (hp.stdout or hp.stderr).strip()

    # Check DHCP/DNS socket conflicts & Rigel-owned AP processes
    dhcp_dns_conflicts: list[str] = []
    if shutil.which("ss"):
        try:
            sp = subprocess.run(
                ["ss", "-H", "-tulnp", "( sport = :53 or sport = :67 )"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            for line in sp.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 5:
                    laddr = parts[4]
                    if laddr.startswith((f"{cfg.server.private_lan_host}:", "0.0.0.0:67", "0.0.0.0:53", "*:53", "*:67", "[::]:53")):
                        dhcp_dns_conflicts.append(line.strip())
        except Exception:
            pass

    app_health: dict[str, str] = {}
    for scheme in ("https", "http"):
        for h in (cfg.server.host, cfg.server.private_lan_host):
            url = f"{scheme}://{h}:{cfg.server.port}/healthz"
            if shutil.which("curl"):
                cp = subprocess.run(
                    ["curl", "--noproxy", "*", "--connect-timeout", "1", "--max-time", "2", "-kfsS", url],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if cp.returncode == 0:
                    app_health[url] = "OK"

    required_noproxy = {"localhost", "127.0.0.1", "::1", "10.77.0.1", "10.77.0.0/24", "rigel.local"}
    raw_np = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    present_np = {x.strip() for x in raw_np.split(",") if x.strip()}
    missing_np = sorted(required_noproxy - present_np)
    proxy_env = {
        "inherited_http_proxy_set": bool(os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")),
        "inherited_https_proxy_set": bool(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")),
        "inherited_no_proxy": raw_np,
        "inherited_missing_local_exclusions": missing_np,
        "hub_runtime_bypass": "active (internal HTTP clients set trust_env=False / --noproxy '*'; start.sh sets NO_PROXY)",
    }

    certs_dir = HUB_ROOT / cfg.storage.data_dir / "certs"
    https_certs = {
        "lan_cert": (certs_dir / "rigel-lan.crt").is_file(),
        "lan_key": (certs_dir / "rigel-lan.key").is_file(),
        "local_ca": (certs_dir / "rigel-local-ca.crt").is_file(),
    }
    artifacts_dir = (HUB_ROOT / cfg.storage.artifacts_dir).resolve()
    artifacts_writable = artifacts_dir.is_dir() and os.access(artifacts_dir, os.W_OK)

    report = {
        "config_path": str(cfg_path),
        "config_exists": cfg_path.is_file(),
        "python_version": sys.version.split()[0],
        "dependencies_ok": all(deps.values()),
        "missing_dependencies": [k for k, v in deps.items() if not v],
        "python_packages": deps,
        "llama_server_binary": str(server_bin) if server_bin else None,
        "rigel_inspect_binary": str(inspect_bin) if inspect_bin else None,
        "backend_provenance": backend_provenance,
        "backend_capabilities": {
            "is_rigel_backend": backend_caps.is_rigel_backend,
            "discrete_vulkan_device": backend_caps.discrete_vulkan_device,
            "supports_out_of_core_moe": backend_caps.supports_out_of_core_moe,
            "supports_no_repack": backend_caps.supports_no_repack,
            "devices": backend_caps.devices,
        },
        "system_memory": sys_mem,
        "proxy_env": proxy_env,
        "https_certs": https_certs,
        "artifacts_writable": artifacts_writable,
        "discovered_models": len(entries),
        "discovered_projectors": len(catalog.projectors),
        "models_summary": [
            {
                "id": e.id,
                "label": e.label,
                "arch": e.architecture,
                "supported": e.architecture_supported,
                "quant": e.quantization,
                "size_gb": round(e.total_bytes / (1024**3), 2),
                "vision": e.vision_supported,
                "fit_status": e.memory_estimate.fit_status if e.memory_estimate else None,
            }
            for e in entries
        ],
        "containers": {
            "podman_cli": bool(podman_bin),
            "podman_rootless": podman_rootless,
            "podman_network": podman_network,
            "podman_compose": podman_compose_ok,
            "podman_socket_ready": podman_socket_ready,
            "podman_socket_path": podman_socket_path,
            "docker_cli": bool(docker_bin),
            "docker_daemon_ready": docker_daemon,
            "searxng_containers": searx_containers,
        },
        "sandbox": {
            "default_backend": "bwrap" if bwrap_bin else cfg.tools.sandbox_backend,
            "docker_cli": bool(docker_bin),
            "docker_daemon_ready": docker_daemon,
            "bwrap_cli": bool(bwrap_bin),
        },
        "ports_free": ports,
        "wifi_ap_sta_check": wifi_check,
        "ap_health": ap_health,
        "gateway_adguard": inspect_gateway_and_adguard(cfg),
        "dhcp_dns_listeners": dhcp_dns_conflicts,
        "app_health": app_health,
    }

    if as_json:
        print(json.dumps(report, indent=2))
        return 0

    print("=== Rigel AI Hub Doctor ===")
    print(f"Python:         {report['python_version']}")
    print(f"Config:         {report['config_path']} (exists={report['config_exists']})")
    print(f"Dependencies:   {'OK' if report['dependencies_ok'] else 'MISSING: ' + str(report['missing_dependencies'])}")
    print(f"llama-server:   {report['llama_server_binary'] or 'NOT FOUND'}")
    print(f"rigel-inspect:  {report['rigel_inspect_binary'] or 'NOT FOUND (optional)'}")
    print(
        f"Provenance:     status={backend_provenance.get('status')} ldd_ok={backend_provenance.get('ldd_ok')} "
        f"commit={str(backend_provenance.get('commit') or '')[:12]} version={backend_provenance.get('binary_version') or 'unknown'}"
    )
    print(
        f"Memory:         RAM {sys_mem['ram_available_mib']}/{sys_mem['ram_total_mib']} MiB avail | "
        f"VRAM {sys_mem['vram_free_mib']}/{sys_mem['vram_total_mib']} MiB free ({sys_mem['vram_device']})"
    )
    print(
        f"Containers:     podman={bool(podman_bin)} "
        f"(rootless={podman_rootless}, net={podman_network or 'n/a'}, "
        f"compose={podman_compose_ok}, socket={'ready' if podman_socket_ready else 'missing'}), "
        f"searxng={len(searx_containers)}"
    )
    print(f"Sandbox:        default=bwrap (bwrap={bool(bwrap_bin)}, docker_cli={bool(docker_bin)}, docker_daemon={docker_daemon})")
    print(f"Models found:   {len(entries)} models, {len(catalog.projectors)} projectors")
    for m in report["models_summary"]:
        print(
            f"  - {m['label']} [{m['arch']}/{m['quant']} {m['size_gb']} GB] "
            f"vision={m['vision']} fit={m['fit_status']}"
        )
    print("Ports status:")
    for label, status in ports.items():
        print(f"  - {label}: {status}")
    if wifi_check:
        print("Wi-Fi AP+STA check:")
        for line in wifi_check.splitlines():
            print(f"  {line}")
    if ap_health:
        print(f"AP/DHCP/DNS:    {ap_health}")
    gw_ag = report["gateway_adguard"]
    print(
        f"Gateway/DNS:    tun={gw_ag['gateway_tunnel']['interface']} "
        f"(up={gw_ag['gateway_tunnel']['up']}, default_route={gw_ag['gateway_tunnel']['default_route']}) | "
        f"adguard_dns={gw_ag['adguard']['dns_listen']} (dns_ok={gw_ag['adguard']['dns_ok']})"
    )
    if dhcp_dns_conflicts:
        print("AP Port Listeners (53/67):")
        for c in dhcp_dns_conflicts:
            print(f"  {c}")
    if app_health:
        print(f"Hub Healthz:    {app_health}")
    print(
        f"Proxy / TLS:    inherited_proxy_active={proxy_env['inherited_http_proxy_set'] or proxy_env['inherited_https_proxy_set']} | "
        f"inherited_missing_no_proxy={proxy_env['inherited_missing_local_exclusions'] or 'none'} | "
        f"hub_local_bypass=active | lan_https_cert={https_certs['lan_cert']} | artifacts_writable={artifacts_writable}"
    )
    return 0 if report["dependencies_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(run_doctor(as_json="--json" in sys.argv))
