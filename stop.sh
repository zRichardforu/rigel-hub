#!/usr/bin/env bash
set -euo pipefail

HUB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$HUB_DIR"

PYTHON_BIN="${RIGEL_PYTHON_BIN:-$HUB_DIR/.venv/bin/python}"
SUDO_BIN="${RIGEL_SUDO_BIN:-sudo}"
AP_IFACE="${RIGEL_AP_IF:-uap0}"

stop_pid_file() {
  local pf="$1"
  local label="$2"
  if [[ -f "$pf" ]]; then
    local pid
    pid="$(cat "$pf" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      echo "Stopping $label (PID $pid)..."
      kill -TERM "$pid" 2>/dev/null || true
      for _ in $(seq 1 10); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.5
      done
      kill -KILL "$pid" 2>/dev/null || true
    fi
    rm -f "$pf"
  fi
}

stop_pid_file "$HUB_DIR/data/rigel-hub.pid" "Rigel AI Hub"
if [[ -f "$HUB_DIR/data/inference.pid" ]]; then
  "$PYTHON_BIN" "$HUB_DIR/scripts/cleanup_inference.py" || true
fi

if command -v podman >/dev/null 2>&1 && podman info >/dev/null 2>&1; then
  cids="$(podman ps -aq --filter "name=^rigel-searxng" --filter "name=^rigel-adguard$" 2>/dev/null || true)"
  if [[ -n "$cids" ]]; then
    echo "Stopping rootless Podman Rigel containers (SearXNG / AdGuard)..."
    while IFS= read -r cid; do
      [[ -n "$cid" ]] || continue
      podman stop -t 5 "$cid" >/dev/null 2>&1 || true
      podman rm -f "$cid" >/dev/null 2>&1 || true
    done <<< "$cids"
  fi
  sock_path="/run/user/$(id -u)/podman/podman.sock"
  if [[ -S "$sock_path" ]] && podman compose version >/dev/null 2>&1; then
    DOCKER_HOST="unix://${sock_path}" PODMAN_COMPOSE_WARNING_LOGS=false podman compose --profile adguard down --remove-orphans >/dev/null 2>&1 || true
  fi
fi

if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  if docker compose ps -q 2>/dev/null | grep -q .; then
    echo "Stopping Docker Rigel containers..."
    docker compose --profile adguard down
  fi
fi

if [[ -f "/run/rigel-hub-net/sta_iface" || -f "/run/rigel-hub-net/ap_iface" || -f "/run/rigel-hub-net/mode" || -f "/run/rigel-hub-net/hostapd.pid" || -f "/run/rigel-hub-net/dnsmasq.pid" || -f "/run/rigel-hub-net/killswitch-watchdog.pid" || -f "$HUB_DIR/data/net/hostapd.pid" ]] || ip link show "$AP_IFACE" >/dev/null 2>&1 || [[ "${RIGEL_NET_MOCK:-0}" == "1" ]]; then
  echo "Private AP state detected; tearing down via sudo rigel-net.sh stop..."
  "$SUDO_BIN" bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" stop || true
fi

echo "Rigel AI Hub stopped."
