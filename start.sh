#!/usr/bin/env bash
set -euo pipefail

HUB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$HUB_DIR"
umask 077

PYTHON_BIN="${RIGEL_PYTHON_BIN:-$HUB_DIR/.venv/bin/python}"
UVICORN_BIN="${RIGEL_UVICORN_BIN:-$HUB_DIR/.venv/bin/uvicorn}"
SUDO_BIN="${RIGEL_SUDO_BIN:-sudo}"

MODE="local"
ENABLE_HTTPS="0"
KILL_SWITCH="0"
ADGUARD_OVERRIDE="auto" # auto | 1 | 0
TELEGRAM="0"

for arg in "$@"; do
  case "$arg" in
    --local) MODE="local" ;;
    --private-lan) MODE="private-lan" ;;
    --offline-lan) MODE="offline-lan" ;;
    --gateway-lan) MODE="gateway-lan" ;;
    --kill-switch) KILL_SWITCH="1" ;;
    --adguard) ADGUARD_OVERRIDE="1" ;;
    --no-adguard) ADGUARD_OVERRIDE="0" ;;
    --search-only) MODE="search-only" ;;
    --ai-only) MODE="ai-only" ;;
    --telegram) TELEGRAM="1" ;;
    --doctor) MODE="doctor" ;;
    --https) ENABLE_HTTPS="1" ;;
    --init-https)
      exec bash "$HUB_DIR/scripts/generate_lan_cert.sh"
      ;;
    -h|--help)
      cat <<EOF
Usage: ./start.sh [--local | --private-lan | --offline-lan | --gateway-lan | --search-only | --ai-only | --doctor] [--telegram] [--kill-switch] [--adguard | --no-adguard] [--https | --init-https]
  --local        Localhost-only AI Hub (127.0.0.1:8000) + SearXNG via rootless Podman or Docker (default)
  --private-lan  Bind AI Hub (10.77.0.1:8000) and Personal Search (10.77.0.1:8081) on isolated private AP (no WAN forwarding)
  --offline-lan  Bind AI Hub (10.77.0.1:8000) on isolated offline Wi-Fi AP (no SearXNG, no WAN NAT)
  --gateway-lan  Bind AI Hub/Search on private AP + route AP client traffic ONLY through Happ/Xray VPN + AdGuard DNS
  --kill-switch  Fail-closed kill switch for --gateway-lan (blocks client forwarding & pauses upstream DNS if VPN drops)
  --adguard      Enable dedicated containerized AdGuard Home DNS resolver (127.0.0.1:5354) without altering host DNS
  --no-adguard   Disable AdGuard Home startup even if configured in config.toml
  --search-only  Start only the dual SearXNG Compose services (rootless Podman or Docker)
  --ai-only      Start only the AI Hub backend/frontend (no SearXNG containers)
  --telegram     Enable private Telegram long polling alongside the Hub
  --https        Serve AI Hub over HTTPS using data/certs/rigel-lan.{crt,key} (auto-enables on LAN modes when certs exist)
  --init-https   Generate private-LAN local CA and SAN TLS certificates under data/certs/
  --doctor       Run hardware, dependency, model, port, provenance, AdGuard, AP/DHCP, and Wi-Fi diagnostics
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

if [[ "$TELEGRAM" == "1" ]]; then
  if [[ -z "${RIGEL_TELEGRAM_BOT_TOKEN:-}" && -f "$HUB_DIR/../.secret" ]]; then
    RIGEL_TELEGRAM_BOT_TOKEN="$(<"$HUB_DIR/../.secret")"
    export RIGEL_TELEGRAM_BOT_TOKEN
  fi
  if [[ -z "${RIGEL_TELEGRAM_BOT_TOKEN:-}" || -z "${RIGEL_TELEGRAM_ALLOWED_IDS:-}" ]]; then
    echo "Error: --telegram requires RIGEL_TELEGRAM_BOT_TOKEN (or repository .secret) and RIGEL_TELEGRAM_ALLOWED_IDS." >&2
    exit 2
  fi
  export RIGEL_TELEGRAM_ENABLED=1
  case "${RIGEL_TELEGRAM_LOG_LEVEL:-info}" in
    critical|error|warning|info|debug|trace) ;;
    *) echo "Error: RIGEL_TELEGRAM_LOG_LEVEL must be a uvicorn log level." >&2; exit 2 ;;
  esac
fi

if [[ "$KILL_SWITCH" == "1" && "$MODE" != "gateway-lan" ]]; then
  echo "Error: --kill-switch requires --gateway-lan." >&2
  exit 2
fi

if [[ "${EUID}" -eq 0 && "${RIGEL_ALLOW_ROOT_TEST:-0}" != "1" ]]; then
  echo "Refusing to run entire Rigel AI Hub as root. Run as normal user; LAN modes use sudo only for network setup." >&2
  exit 1
fi

if [[ ! -d .venv && "$PYTHON_BIN" == "$HUB_DIR/.venv/bin/python" ]]; then
  echo "Creating Python virtual environment..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

if [[ ! -f config.toml ]]; then
  cp config.example.toml config.toml
  chmod 600 config.toml
  echo "Created config.toml from config.example.toml"
fi

if [[ "$MODE" == "doctor" ]]; then
  exec "$PYTHON_BIN" scripts/doctor.py
fi

mkdir -p data data/logs
chmod 700 data data/logs

# Step 1: Validate & load configured networking settings via Pydantic loader
read -r CFG_TUN_IF CFG_AP_GATEWAY CFG_AP_IFACE CFG_ADGUARD_ENABLED CFG_ADGUARD_DNS_PORT CFG_ADGUARD_WEB_PORT CFG_CFG_KS <<<"$(
  "$PYTHON_BIN" -c "
from backend.config.loader import load_config
c, _ = load_config()
n = c.networking
print(n.tun_interface, n.ap_gateway, n.ap_interface, 1 if n.adguard_enabled else 0, n.adguard_dns_port, n.adguard_web_port, 1 if n.gateway_kill_switch else 0)
"
)"
TUN_IF="${RIGEL_TUN_IF:-${CFG_TUN_IF:-happ-xray}}"
AP_GATEWAY="${RIGEL_AP_GATEWAY:-${CFG_AP_GATEWAY:-10.77.0.1}}"
AP_IFACE="${RIGEL_AP_IF:-${CFG_AP_IFACE:-uap0}}"
ADGUARD_DNS_PORT="${RIGEL_ADGUARD_DNS_PORT:-${CFG_ADGUARD_DNS_PORT:-5354}}"
ADGUARD_WEB_PORT="${RIGEL_ADGUARD_WEB_PORT:-${CFG_ADGUARD_WEB_PORT:-3000}}"
if [[ "$KILL_SWITCH" == "0" && "${CFG_CFG_KS:-0}" == "1" ]]; then
  KILL_SWITCH="1"
fi

USE_ADGUARD="0"
if [[ "$ADGUARD_OVERRIDE" == "1" ]]; then
  USE_ADGUARD="1"
elif [[ "$ADGUARD_OVERRIDE" == "auto" && "$MODE" == "gateway-lan" && "${CFG_ADGUARD_ENABLED:-1}" == "1" ]]; then
  USE_ADGUARD="1"
fi

_merge_no_proxy() {
  local raw="${NO_PROXY:-${no_proxy:-}}"
  local required=(localhost 127.0.0.1 ::1 10.77.0.1 10.77.0.0/24 rigel.local "${BIND_HOST:-127.0.0.1}")
  local out=()
  local seen=","
  local item
  IFS=',' read -ra existing <<< "$raw"
  for item in "${existing[@]}" "${required[@]}"; do
    item="${item//[[:space:]]/}"
    [[ -z "$item" ]] && continue
    if [[ "$seen" != *,"${item}",* ]]; then
      out+=("$item")
      seen="${seen}${item},"
    fi
  done
  local joined
  joined="$(IFS=','; echo "${out[*]}")"
  export NO_PROXY="$joined"
  export no_proxy="$joined"
}
_merge_no_proxy

local_curl() {
  curl --noproxy '*' --connect-timeout 1 --max-time 2 "$@"
}

# Load or generate SearXNG secrets without storing them in git-tracked config
SEARX_ENV="data/searxng.env"
if [[ ! -f "$SEARX_ENV" ]]; then
  P_SEC="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_hex(32))')"
  A_SEC="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_hex(32))')"
  cat > "$SEARX_ENV" <<EOF
SEARXNG_PERSONAL_SECRET=$P_SEC
SEARXNG_AGENT_SECRET=$A_SEC
EOF
  chmod 600 "$SEARX_ENV"
fi
set -a
# shellcheck disable=SC1090
source "$SEARX_ENV"
export SEARXNG_PERSONAL_SECRET="${SEARXNG_PERSONAL_SECRET:-${RIGEL_PERSONAL_SECRET:-}}"
export SEARXNG_AGENT_SECRET="${SEARXNG_AGENT_SECRET:-${RIGEL_AGENT_SECRET:-}}"
export RIGEL_ADGUARD_DNS_PORT="$ADGUARD_DNS_PORT"
export RIGEL_ADGUARD_WEB_PORT="$ADGUARD_WEB_PORT"
set +a

# Track resource ownership strictly per-service for transactional rollback
BIND_HOST="127.0.0.1"
PERSONAL_BIND="127.0.0.1"
NET_STARTED=0
ADGUARD_STARTED_BY_US=0
SEARX_AGENT_STARTED_BY_US=0
SEARX_PERSONAL_STARTED_BY_US=0
HUB_PID=""
HUB_STARTED_BY_US=0
CLEANUP_DONE=0
ROLLBACK_ON_EXIT=1
COMPOSE_RUNNER=""

_detect_compose_runner() {
  if command -v podman >/dev/null 2>&1 && podman info >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
    COMPOSE_RUNNER="podman"
    return 0
  fi
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    COMPOSE_RUNNER="docker"
    return 0
  fi
  COMPOSE_RUNNER=""
  return 1
}

_run_compose_up() {
  local profile="$1"
  local personal_bind="$2"
  shift 2
  local -a services=("$@")
  local personal_url="http://${personal_bind}:8081/"

  if [[ -z "$COMPOSE_RUNNER" ]]; then
    _detect_compose_runner || return 12
  fi

  if [[ "$COMPOSE_RUNNER" == "podman" ]]; then
    local uid_val sock_path
    uid_val="$(id -u)"
    sock_path="/run/user/${uid_val}/podman/podman.sock"
    if [[ ! -S "$sock_path" ]] && command -v systemctl >/dev/null 2>&1; then
      systemctl --user start podman.socket >/dev/null 2>&1 || true
    fi
    if [[ -S "$sock_path" ]]; then
      if [[ -n "$profile" ]]; then
        DOCKER_HOST="unix://${sock_path}" RIGEL_PERSONAL_BIND="$personal_bind" RIGEL_PERSONAL_BASE_URL="$personal_url" PODMAN_COMPOSE_WARNING_LOGS=false timeout 35 podman compose --profile "$profile" up -d "${services[@]}"
      else
        DOCKER_HOST="unix://${sock_path}" RIGEL_PERSONAL_BIND="$personal_bind" RIGEL_PERSONAL_BASE_URL="$personal_url" PODMAN_COMPOSE_WARNING_LOGS=false timeout 35 podman compose up -d "${services[@]}"
      fi
    else
      if [[ -n "$profile" ]]; then
        RIGEL_PERSONAL_BIND="$personal_bind" RIGEL_PERSONAL_BASE_URL="$personal_url" PODMAN_COMPOSE_WARNING_LOGS=false timeout 35 podman compose --profile "$profile" up -d "${services[@]}"
      else
        RIGEL_PERSONAL_BIND="$personal_bind" RIGEL_PERSONAL_BASE_URL="$personal_url" PODMAN_COMPOSE_WARNING_LOGS=false timeout 35 podman compose up -d "${services[@]}"
      fi
    fi
  else
    if [[ -n "$profile" ]]; then
      RIGEL_PERSONAL_BIND="$personal_bind" RIGEL_PERSONAL_BASE_URL="$personal_url" timeout 35 docker compose --profile "$profile" up -d "${services[@]}"
    else
      RIGEL_PERSONAL_BIND="$personal_bind" RIGEL_PERSONAL_BASE_URL="$personal_url" timeout 35 docker compose up -d "${services[@]}"
    fi
  fi
}

_stop_owned_container() {
  local cname="$1"
  local runner="$COMPOSE_RUNNER"
  if [[ -z "$runner" ]]; then
    command -v podman >/dev/null 2>&1 && podman info >/dev/null 2>&1 && runner="podman" || true
  fi
  if [[ -n "$runner" ]]; then
    local cid
    while IFS= read -r cid; do
      [[ -n "$cid" ]] || continue
      "$runner" stop -t 5 "$cid" >/dev/null 2>&1 || true
      "$runner" rm -f "$cid" >/dev/null 2>&1 || true
    done < <("$runner" ps -aq --filter "name=^${cname}$" 2>/dev/null || true)
  fi
}

_container_running() {
  local cname="$1"
  local runner="$COMPOSE_RUNNER"
  [[ -n "$runner" ]] || return 1
  local st
  st="$("$runner" ps --filter "name=^${cname}$" --format '{{.State}}' 2>/dev/null | head -n1 || true)"
  [[ "${st,,}" == "running" ]]
}

_wait_bind_ip_ready() {
  local bind_ip="$1"
  local label="$2"
  local max_iters="${3:-${RIGEL_BIND_WAIT_ITERS:-30}}" # 30 * 0.1s = 3s
  if [[ "$bind_ip" == "127.0.0.1" ]]; then
    return 0
  fi
  local i addr_line
  for ((i = 0; i < max_iters; i++)); do
    addr_line="$(ip -4 -o addr show 2>/dev/null | grep -E "[[:space:]]inet ${bind_ip//./\\.}/" | head -n1 || true)"
    if [[ -n "$addr_line" && "$addr_line" != *" tentative"* ]]; then
      if [[ "${RIGEL_SKIP_BIND_PROBE:-0}" == "1" ]]; then
        return 0
      fi
      if "$PYTHON_BIN" -c "
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(('${bind_ip}', 0))
    sys.exit(0)
except OSError:
    sys.exit(1)
finally:
    s.close()
" >/dev/null 2>&1; then
        return 0
      fi
    fi
    sleep 0.1
  done
  echo "Error: ${label} bind address '${bind_ip}' is not available on any host interface." >&2
  return 1
}

cleanup() {
  if [[ "$CLEANUP_DONE" -eq 1 || "$ROLLBACK_ON_EXIT" -ne 1 ]]; then
    return
  fi
  CLEANUP_DONE=1
  trap - EXIT INT TERM

  if [[ "$HUB_STARTED_BY_US" -eq 1 && -n "${HUB_PID:-}" ]] && kill -0 "$HUB_PID" 2>/dev/null; then
    kill -TERM "$HUB_PID" 2>/dev/null || true
    for _ in $(seq 1 10); do
      kill -0 "$HUB_PID" 2>/dev/null || break
      sleep 0.2
    done
    kill -KILL "$HUB_PID" 2>/dev/null || true
  fi
  if [[ "$HUB_STARTED_BY_US" -eq 1 ]]; then
    rm -f "$HUB_DIR/data/rigel-hub.pid"
    if [[ -f "$HUB_DIR/data/inference.pid" ]]; then
      "$PYTHON_BIN" "$HUB_DIR/scripts/cleanup_inference.py" || true
    fi
  fi

  if [[ "$SEARX_PERSONAL_STARTED_BY_US" -eq 1 ]]; then
    _stop_owned_container "rigel-searxng-personal"
  fi
  if [[ "$SEARX_AGENT_STARTED_BY_US" -eq 1 ]]; then
    _stop_owned_container "rigel-searxng-agent"
  fi
  if [[ "$ADGUARD_STARTED_BY_US" -eq 1 ]]; then
    _stop_owned_container "rigel-adguard"
  fi

  if [[ "$NET_STARTED" -eq 1 ]]; then
    if [[ -f "/run/rigel-hub-net/sta_iface" || -f "/run/rigel-hub-net/ap_iface" || -f "/run/rigel-hub-net/mode" || -f "/run/rigel-hub-net/hostapd.pid" || -f "/run/rigel-hub-net/dnsmasq.pid" || -f "/run/rigel-hub-net/killswitch-watchdog.pid" ]] || ip link show "$AP_IFACE" >/dev/null 2>&1 || [[ "${RIGEL_NET_MOCK:-0}" == "1" ]]; then
      echo "Cleaning up Rigel AP & firewall resources..."
      if ! "$SUDO_BIN" -n bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" stop 2>/dev/null; then
        if [[ -t 0 || "${RIGEL_NET_MOCK:-0}" == "1" ]]; then
          "$SUDO_BIN" bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" stop || true
        else
          echo "WARN: Sudo credential expired; run ./stop.sh to clean up Rigel AP resources." >&2
        fi
      fi
    fi
  fi
}

# Step 2: Register transactional rollback handler BEFORE mutating any service/network state
trap cleanup EXIT INT TERM

start_adguard_service() {
  local wait_budget="${1:-20}"
  if ! _detect_compose_runner; then
    echo "Error: AdGuard Home requires rootless Podman Compose or Docker." >&2
    return 12
  fi
  "$PYTHON_BIN" scripts/render_adguard_config.py >/dev/null
  echo "Starting AdGuard Home DNS (127.0.0.1:${ADGUARD_DNS_PORT})..."
  ADGUARD_STARTED_BY_US=1
  if ! _run_compose_up "adguard" "127.0.0.1" adguardhome; then
    echo "Error: Failed to start AdGuard Home container (rigel-adguard)." >&2
    return 1
  fi

  local deadline=$(( $(date +%s) + wait_budget ))
  local ag_ready=0
  while [[ $(date +%s) -le $deadline ]]; do
    if ! _container_running "rigel-adguard"; then
      echo "Error: AdGuard Home container (rigel-adguard) exited unexpectedly." >&2
      return 1
    fi
    if "$PYTHON_BIN" -c "from backend.security.network_status import probe_dns_a_record; import sys; sys.exit(0 if probe_dns_a_record('127.0.0.1', ${ADGUARD_DNS_PORT}, 'rigel.local') else 1)" >/dev/null 2>&1; then
      ag_ready=1
      break
    fi
    sleep 0.5
  done
  if [[ "$ag_ready" -ne 1 ]]; then
    echo "Error: AdGuard Home DNS on 127.0.0.1:${ADGUARD_DNS_PORT} failed readiness verification within ${wait_budget}s." >&2
    return 1
  fi
  echo "AdGuard Home DNS healthy at 127.0.0.1:${ADGUARD_DNS_PORT} (admin UI http://127.0.0.1:${ADGUARD_WEB_PORT}; creds in data/adguard.env)"
  return 0
}

_start_and_verify_searx_unit() {
  local service_name="$1"
  local container_name="$2"
  local bind_ip="$3"
  local port="$4"
  local personal_bind="$5"
  local wait_budget="$6"
  local require_health="$7"
  local display_name="$8"

  if ! _wait_bind_ip_ready "$bind_ip" "$display_name"; then
    return 1
  fi

  if [[ "$service_name" == "searxng-agent" ]]; then
    SEARX_AGENT_STARTED_BY_US=1
  else
    SEARX_PERSONAL_STARTED_BY_US=1
  fi

  echo "Starting ${display_name} (${bind_ip}:${port})..."
  if ! _run_compose_up "" "$personal_bind" "$service_name"; then
    echo "Error: ${display_name} (${container_name}) failed to start on ${bind_ip}:${port}." >&2
    return 1
  fi

  if [[ "$wait_budget" -gt 0 ]]; then
    local deadline=$(( $(date +%s) + wait_budget ))
    local healthy=0
    while [[ $(date +%s) -le $deadline ]]; do
      if ! _container_running "$container_name"; then
        echo "Error: ${display_name} container (${container_name}) is not running." >&2
        return 1
      fi
      if local_curl -fsS "http://${bind_ip}:${port}/healthz" >/dev/null 2>&1 || local_curl -fsS "http://${bind_ip}:${port}/" >/dev/null 2>&1; then
        healthy=1
        break
      fi
      sleep 1
    done
    if [[ "$healthy" -eq 1 ]]; then
      echo "${display_name} healthy at http://${bind_ip}:${port}"
    else
      echo "WARN: ${display_name} at http://${bind_ip}:${port} did not report healthy within ${wait_budget}s." >&2
      if [[ "$require_health" == "1" ]]; then
        echo "Error: ${display_name} (${container_name}) failed health check on http://${bind_ip}:${port}." >&2
        return 1
      fi
    fi
  fi
  return 0
}

start_searxng_services() {
  local personal_bind="$1"
  local wait_budget="${2:-20}"
  local require_health="${3:-1}"
  if [[ "${RIGEL_EXTERNAL_SEARX:-0}" == "1" ]]; then
    echo "Using external SearXNG (RIGEL_EXTERNAL_SEARX=1)"
    return 0
  fi
  if ! _detect_compose_runner; then
    if local_curl -fsS "http://127.0.0.1:8082/healthz" >/dev/null 2>&1; then
      echo "Using already-running external Agent SearXNG at http://127.0.0.1:8082"
      return 0
    fi
    echo "WARN: Neither rootless Podman Compose nor reachable Docker is available; skipping SearXNG startup." >&2
    return 12
  fi

  _start_and_verify_searx_unit "searxng-agent" "rigel-searxng-agent" "127.0.0.1" "8082" "$personal_bind" "$wait_budget" "$require_health" "AI SearXNG" || return 1
  _start_and_verify_searx_unit "searxng-personal" "rigel-searxng-personal" "$personal_bind" "8081" "$personal_bind" "$wait_budget" "$require_health" "Personal SearXNG" || return 1
  return 0
}

ADGUARD_WAIT_SEC="${RIGEL_ADGUARD_WAIT_SEC:-20}"
SEARX_WAIT_SEC="${RIGEL_SEARX_WAIT_SEC:-20}"
HUB_WAIT_SEC="${RIGEL_HUB_WAIT_SEC:-12}"

if [[ "$MODE" == "search-only" ]]; then
  SEARCH_ONLY_BIND="${RIGEL_PERSONAL_BIND:-127.0.0.1}"
  if [[ "$USE_ADGUARD" == "1" ]]; then
    start_adguard_service "$ADGUARD_WAIT_SEC"
  fi
  start_searxng_services "$SEARCH_ONLY_BIND" "$SEARX_WAIT_SEC" 1
  ROLLBACK_ON_EXIT=0
  trap - EXIT INT TERM
  echo "Personal Search: http://${SEARCH_ONLY_BIND}:8081"
  echo "AI Search:       http://127.0.0.1:8082"
  exit 0
fi

# Initialize authentication hash if no user exists yet
if ! "$PYTHON_BIN" -c "
import sys; sys.path.insert(0, '.')
from backend.config.loader import load_config, resolve_storage_paths
from backend.security.auth import AuthManager
cfg, _ = load_config()
p = resolve_storage_paths(cfg)
a = AuthManager(p['secrets_file'])
a.ensure_user_from_env(cfg.auth.username)
sys.exit(0 if a.has_users() else 1)
"; then
  echo "No user account initialized yet. Create initial password for 'rigel':"
  "$PYTHON_BIN" scripts/manage_users.py --username rigel
fi

# LAN setup & strict dependency order:
#   Gateway check-tun -> AdGuard (127.0.0.1:5354) -> AP interface + 10.77.0.1/24 + firewall + hostapd + dnsmasq -> SearXNG -> Hub
if [[ "$MODE" == "private-lan" || "$MODE" == "offline-lan" || "$MODE" == "gateway-lan" ]]; then
  BIND_HOST="$AP_GATEWAY"
  PERSONAL_BIND="$AP_GATEWAY"

  if [[ "$MODE" == "gateway-lan" ]]; then
    bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" check-tun --tun "$TUN_IF"
  fi

  if [[ -z "${RIGEL_AP_PSK:-}" ]]; then
    read -rsp "Private Wi-Fi AP passphrase (8-63 chars): " RIGEL_AP_PSK
    echo
    export RIGEL_AP_PSK
  fi

  ADGUARD_DNS_ARG=""
  if [[ "$USE_ADGUARD" == "1" ]]; then
    ag_rc=0
    start_adguard_service "$ADGUARD_WAIT_SEC" || ag_rc=$?
    if [[ "$ag_rc" -eq 0 ]]; then
      ADGUARD_DNS_ARG="127.0.0.1#${ADGUARD_DNS_PORT}"
    else
      if [[ "$MODE" == "gateway-lan" || "$ADGUARD_OVERRIDE" == "1" ]]; then
        exit 1
      fi
      echo "WARN: AdGuard Home unavailable; continuing Private LAN without upstream DNS forwarding." >&2
    fi
  fi

  echo "Configuring ${MODE} AP (${AP_IFACE} ${AP_GATEWAY}/24) + nftables requires sudo approval..."
  NET_STARTED=1
  if [[ "$MODE" == "offline-lan" ]]; then
    "$SUDO_BIN" RIGEL_NET_CONFIRM=1 RIGEL_OFFLINE_LAN=1 RIGEL_AP_PSK="$RIGEL_AP_PSK" \
      bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" start --offline
  elif [[ "$MODE" == "gateway-lan" ]]; then
    local_ks_flag=""
    [[ "$KILL_SWITCH" == "1" ]] && local_ks_flag="--kill-switch"
    "$SUDO_BIN" RIGEL_NET_CONFIRM=1 RIGEL_GATEWAY_LAN=1 RIGEL_KILL_SWITCH="$KILL_SWITCH" RIGEL_TUN_IF="$TUN_IF" RIGEL_ADGUARD_DNS="$ADGUARD_DNS_ARG" RIGEL_AP_PSK="$RIGEL_AP_PSK" \
      bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" start --gateway $local_ks_flag --tun "$TUN_IF" --adguard-dns "$ADGUARD_DNS_ARG"
  else
    "$SUDO_BIN" RIGEL_NET_CONFIRM=1 RIGEL_OFFLINE_LAN=0 RIGEL_ADGUARD_DNS="$ADGUARD_DNS_ARG" RIGEL_AP_PSK="$RIGEL_AP_PSK" \
      bash "$HUB_DIR/infrastructure/networking/rigel-net.sh" start --private --adguard-dns "$ADGUARD_DNS_ARG"
  fi

  # Verify actual AP IP ownership before any container or app binds to $BIND_HOST
  _wait_bind_ip_ready "$BIND_HOST" "${MODE} gateway" "${RIGEL_BIND_WAIT_ITERS:-30}"
fi

if [[ "$MODE" == "offline-lan" ]]; then
  export RIGEL_OFFLINE_MODE="1"
  if [[ ! -f "$HUB_DIR/data/certs/rigel-lan.crt" || ! -f "$HUB_DIR/data/certs/rigel-lan.key" ]]; then
    echo "Initializing private-LAN HTTPS certificates for Offline LAN mode..."
    bash "$HUB_DIR/scripts/generate_lan_cert.sh"
  fi
  echo "INFO: Offline LAN mode active — Hub starts independently of SearXNG; local models, Python sandbox, SQLite history, and documents work offline."
fi

# Start AdGuard for --local if explicitly requested via --adguard
if [[ "$MODE" == "local" && "$USE_ADGUARD" == "1" ]]; then
  start_adguard_service "$ADGUARD_WAIT_SEC"
fi

# Start Agent + Personal SearXNG ONLY after $PERSONAL_BIND is verified on host interface
if [[ "$MODE" != "ai-only" ]]; then
  if [[ "$MODE" == "offline-lan" ]]; then
    if ! start_searxng_services "$PERSONAL_BIND" 3 0; then
      echo "INFO: Continuing Offline LAN startup without SearXNG."
    fi
  elif [[ "$MODE" == "gateway-lan" ]]; then
    start_searxng_services "$PERSONAL_BIND" "$SEARX_WAIT_SEC" 1
  else
    sx_rc=0
    start_searxng_services "$PERSONAL_BIND" "$SEARX_WAIT_SEC" 1 || sx_rc=$?
    if [[ "$sx_rc" -eq 12 ]]; then
      echo "WARN: Continuing Hub startup with degraded SearXNG availability (no container runtime)." >&2
    elif [[ "$sx_rc" -ne 0 ]]; then
      exit 1
    fi
  fi
fi

# Check Hub port availability before launching uvicorn
if ! "$PYTHON_BIN" -c "
import errno, socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(('${BIND_HOST}', 8000))
    sys.exit(0)
except OSError as exc:
    sys.exit(1 if exc.errno == errno.EADDRINUSE else 0)
finally:
    s.close()
"; then
  echo "Error: Port ${BIND_HOST}:8000 is already in use." >&2
  exit 1
fi

if [[ -z "${RIGEL_SSL_CERT:-}" && -f "$HUB_DIR/data/certs/rigel-lan.crt" && -f "$HUB_DIR/data/certs/rigel-lan.key" ]]; then
  if [[ "$ENABLE_HTTPS" == "1" || "$MODE" == "private-lan" || "$MODE" == "offline-lan" || "$MODE" == "gateway-lan" ]]; then
    RIGEL_SSL_CERT="$HUB_DIR/data/certs/rigel-lan.crt"
    RIGEL_SSL_KEY="$HUB_DIR/data/certs/rigel-lan.key"
  fi
fi

UVICORN_ARGS=(backend.main:app --host "$BIND_HOST" --port 8000)
if [[ "$TELEGRAM" == "1" ]]; then
  UVICORN_ARGS+=(--log-level "${RIGEL_TELEGRAM_LOG_LEVEL:-info}")
fi
HUB_SCHEME="http"
if [[ -n "${RIGEL_SSL_CERT:-}" && -n "${RIGEL_SSL_KEY:-}" ]]; then
  UVICORN_ARGS+=(--ssl-certfile "$RIGEL_SSL_CERT" --ssl-keyfile "$RIGEL_SSL_KEY")
  HUB_SCHEME="https"
  echo "TLS enabled (HTTPS) using $RIGEL_SSL_CERT"
elif [[ "$ENABLE_HTTPS" == "1" ]]; then
  echo "Error: --https requested, but $HUB_DIR/data/certs/rigel-lan.{crt,key} not found. Run ./start.sh --init-https first." >&2
  exit 1
fi

echo "========================================="
echo "Rigel AI Hub:    ${HUB_SCHEME}://${BIND_HOST}:8000"
if [[ "$MODE" == "private-lan" || "$MODE" == "offline-lan" || "$MODE" == "gateway-lan" ]]; then
  echo "Rigel AI Hub:    ${HUB_SCHEME}://rigel.local:8000"
fi
if [[ "$MODE" != "ai-only" ]]; then
  echo "Personal Search: http://${PERSONAL_BIND}:8081"
  echo "AI Search:       http://127.0.0.1:8082"
fi
if [[ "$USE_ADGUARD" == "1" ]]; then
  echo "AdGuard Admin:   http://127.0.0.1:${ADGUARD_WEB_PORT} (localhost only; creds in data/adguard.env)"
fi
echo "========================================="

"$UVICORN_BIN" "${UVICORN_ARGS[@]}" &
HUB_PID=$!
HUB_STARTED_BY_US=1
echo "$HUB_PID" > "$HUB_DIR/data/rigel-hub.pid"

_merge_no_proxy

hub_ready=0
hub_deadline=$(( $(date +%s) + HUB_WAIT_SEC ))
while [[ $(date +%s) -le $hub_deadline ]]; do
  if ! kill -0 "$HUB_PID" 2>/dev/null; then
    echo "Error: Rigel AI Hub exited unexpectedly during startup." >&2
    exit 1
  fi
  if local_curl -kfsS "${HUB_SCHEME}://${BIND_HOST}:8000/healthz" >/dev/null 2>&1; then
    hub_ready=1
    break
  fi
  sleep 0.5
done
if [[ "$hub_ready" -eq 1 ]]; then
  echo "Rigel AI Hub healthz OK (${HUB_SCHEME}://${BIND_HOST}:8000/healthz)"
else
  echo "Error: Rigel AI Hub did not respond on /healthz within ${HUB_WAIT_SEC}s (PID $HUB_PID)." >&2
  exit 1
fi

wait "$HUB_PID"
