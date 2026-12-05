#!/usr/bin/env bash
set -euo pipefail

# Dedicated network manager for Rigel AI Hub:
#   - private-lan: local Wi-Fi AP (uap0) + Hub (8000) + Personal Search (8081), no client WAN forwarding
#   - offline-lan: isolated Wi-Fi AP (no forwarding, no external DNS)
#   - gateway-lan: AP client traffic routed strictly via Happ/Xray TUN (e.g. happ-xray) + optional kill-switch
# Never touches Ubuntu host /etc/resolv.conf, systemd-resolved, or unrelated firewall tables.

NET_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TPL_FILE="$NET_DIR/nftables.conf.tpl"
GW_TPL_FILE="$NET_DIR/nftables-gateway.conf.tpl"
STATE_DIR="${RIGEL_NET_STATE_DIR:-/run/rigel-hub-net}"
NM_UNMANAGED_CONF="${RIGEL_NM_UNMANAGED_CONF:-/run/NetworkManager/conf.d/99-rigel-uap0-unmanaged.conf}"

AP_IF="${RIGEL_AP_IF:-uap0}"
AP_IP="${RIGEL_AP_IP:-10.77.0.1}"
AP_SUBNET="${RIGEL_AP_SUBNET:-10.77.0.0/24}"
AP_SSID="${RIGEL_AP_SSID:-Rigel-Local}"
TUN_IF_DEFAULT="${RIGEL_TUN_IF:-happ-xray}"

detect_sta_iface() {
  local dev
  dev="$(iw dev 2>/dev/null | awk '$1=="Interface"{iface=$2} $1=="type" && $2=="managed"{print iface; exit}')"
  if [[ -n "$dev" ]]; then
    echo "$dev"
    return 0
  fi
  ip -o link show | awk -F': ' '$2 ~ /^wl/{print $2; exit}'
}

check_ap_sta_support() {
  local sta="$1"
  local phy
  phy="$(iw dev "$sta" info 2>/dev/null | awk '/wiphy/{print "phy"$2; exit}')"
  if [[ -z "$phy" ]]; then
    echo "Unable to determine wiphy for $sta" >&2
    return 1
  fi
  if iw phy "$phy" info 2>/dev/null | grep -qE "managed.*AP|AP.*managed"; then
    echo "OK: $sta ($phy) supports concurrent managed + AP mode."
    return 0
  fi
  echo "WARN: Concurrent managed + AP mode not confirmed in iw phy $phy info." >&2
  return 1
}

detect_channel() {
  local sta="$1"
  iw dev "$sta" info 2>/dev/null | awk '/channel/{print $2; exit}'
}

_tun_ready() {
  local tun="$1"
  [[ -n "$tun" ]] || return 1
  ip link show "$tun" >/dev/null 2>&1 || return 1
  ip link show "$tun" 2>/dev/null | grep -q "UP" || return 1
  ip -4 addr show dev "$tun" 2>/dev/null | grep -q "inet " || ip -4 route show dev "$tun" 2>/dev/null | grep -q . || return 1
  return 0
}

_wait_ap_ip_ready() {
  local iface="$1"
  local ip_addr="$2"
  local timeout_iters="${3:-30}" # 30 * 0.1s = 3s max
  local i line
  for ((i = 0; i < timeout_iters; i++)); do
    if ip link show "$iface" >/dev/null 2>&1; then
      line="$(ip -4 -o addr show dev "$iface" 2>/dev/null | grep -F " ${ip_addr}/" | head -n1 || true)"
      if [[ -n "$line" && "$line" != *" tentative"* ]]; then
        return 0
      fi
    fi
    sleep 0.1
  done
  echo "Error: AP interface '$iface' failed to hold IPv4 address '${ip_addr}/24'." >&2
  return 1
}

_stop_rigel_process() {
  local pid_file="$1"
  local conf_path="$2"
  local label="$3"
  local -a pids=()

  if [[ -f "$pid_file" ]]; then
    local p
    p="$(cat "$pid_file" 2>/dev/null || true)"
    if [[ "$p" =~ ^[0-9]+$ ]] && kill -0 "$p" 2>/dev/null; then
      pids+=("$p")
    fi
  fi

  # Also catch any orphaned Rigel-owned process referencing our exact config path
  if [[ -n "$conf_path" ]] && command -v pgrep >/dev/null 2>&1; then
    local self_pid="${BASHPID:-$$}"
    while IFS= read -r opid; do
      [[ "$opid" =~ ^[0-9]+$ ]] || continue
      if [[ "$opid" == "$$" || "$opid" == "$self_pid" || "$opid" == "$PPID" ]]; then
        continue
      fi
      local seen=0
      if [[ ${#pids[@]} -gt 0 ]]; then
        local existing
        for existing in "${pids[@]}"; do
          [[ "$existing" == "$opid" ]] && seen=1 && break
        done
      fi
      [[ "$seen" -eq 0 ]] && pids+=("$opid")
    done < <(pgrep -f -- "$conf_path" 2>/dev/null || true)
  fi

  if [[ ${#pids[@]} -gt 0 ]]; then
    local p
    for p in "${pids[@]}"; do
      [[ "$p" =~ ^[0-9]+$ ]] || continue
      echo "Stopping stale/active $label (PID $p)..."
      kill -TERM "$p" 2>/dev/null || true
      for _ in $(seq 1 10); do
        kill -0 "$p" 2>/dev/null || break
        sleep 0.2
      done
      kill -KILL "$p" 2>/dev/null || true
    done
  fi
  rm -f "$pid_file"
}

_describe_socket_conflict() {
  local proto_port="$1"
  local bind_desc="$2"
  local ss_line="$3"
  local pids
  pids="$(echo "$ss_line" | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u | tr '\n' ' ')"
  echo "Error: Cannot start Rigel dnsmasq; $bind_desc ($proto_port) is already in use:" >&2
  echo "  $ss_line" >&2
  for p in $pids; do
    if [[ "$p" =~ ^[0-9]+$ ]]; then
      echo "  Conflicting process: $(ps -p "$p" -o pid=,ppid=,user=,args= 2>/dev/null || echo "PID $p")" >&2
    fi
  done
}

_verify_dhcp_dns_ports_free() {
  command -v ss >/dev/null 2>&1 || return 0
  local line
  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    local local_addr
    local_addr="$(echo "$line" | awk '{print $5}')"
    if [[ "$local_addr" == "${AP_IP}:53" || "$local_addr" == "${AP_IP}%${AP_IF}:53" || "$local_addr" == "0.0.0.0:53" || "$local_addr" == "*:53" || "$local_addr" == "[::]:53" ]]; then
      _describe_socket_conflict "port 53 (DNS)" "$local_addr" "$line"
      return 1
    fi
  done < <(ss -H -tulnp '( sport = :53 )' 2>/dev/null || true)

  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    local local_addr
    local_addr="$(echo "$line" | awk '{print $5}')"
    if [[ "$local_addr" == "0.0.0.0:67" || "$local_addr" == "*:67" || "$local_addr" == "0.0.0.0%${AP_IF}:67" || "$local_addr" == "${AP_IP}:67" || "$local_addr" == "${AP_IP}%${AP_IF}:67" ]]; then
      _describe_socket_conflict "UDP port 67 (DHCP)" "$local_addr" "$line"
      return 1
    fi
  done < <(ss -H -ulnp '( sport = :67 )' 2>/dev/null || true)
  return 0
}

_verify_dnsmasq_sockets_owned() {
  local dpid="$1"
  if [[ -z "$dpid" ]] || ! kill -0 "$dpid" 2>/dev/null; then
    echo "Error: Rigel dnsmasq failed to stay running." >&2
    return 1
  fi
  if command -v ss >/dev/null 2>&1; then
    local i dns_ok=0 dhcp_ok=0
    for ((i = 0; i < 15; i++)); do
      ss -H -ulnp '( sport = :53 )' 2>/dev/null | grep -q "pid=${dpid}" && dns_ok=1
      ss -H -ulnp '( sport = :67 )' 2>/dev/null | grep -q "pid=${dpid}" && dhcp_ok=1
      if [[ "$dns_ok" -eq 1 && "$dhcp_ok" -eq 1 ]]; then
        return 0
      fi
      kill -0 "$dpid" 2>/dev/null || break
      sleep 0.1
    done
    if [[ "$dns_ok" -ne 1 ]]; then
      echo "Error: dnsmasq (PID $dpid) did not bind DNS socket on ${AP_IP}:53." >&2
      return 1
    fi
    if [[ "$dhcp_ok" -ne 1 ]]; then
      echo "Error: dnsmasq (PID $dpid) did not bind DHCP socket on port 67." >&2
      return 1
    fi
  fi
  return 0
}

_apply_nftables() {
  local sta="$1"
  local mode="$2"
  local tun="$3"
  nft delete table inet rigel_hub >/dev/null 2>&1 || true

  if [[ "$mode" == "offline-lan" ]]; then
    nft -f - <<EOF
table inet rigel_hub {
    chain input_guard {
        type filter hook input priority -10; policy accept;
        iifname "lo" accept
        ct state established,related accept

        iifname "${sta}" tcp dport { 8000, 8081, 8082, 18081, 3000, 5354 } drop
        iifname "${sta}" ct state new,invalid drop

        iifname "${AP_IF}" meta nfproto ipv6 drop
        iifname "${AP_IF}" icmp type echo-request accept
        iifname "${AP_IF}" udp dport { 53, 67 } accept
        iifname "${AP_IF}" tcp dport { 53, 8000, 8081 } accept
        iifname "${AP_IF}" drop
    }

    chain forward_guard {
        type filter hook forward priority -10; policy accept;
        iifname "${AP_IF}" drop
        oifname "${AP_IF}" drop
    }
}
EOF
    return 0
  fi

  if [[ "$mode" == "gateway-lan" ]]; then
    sed -e "s|__STA_IF__|$sta|g" \
        -e "s|__AP_IF__|$AP_IF|g" \
        -e "s|__TUN_IF__|$tun|g" \
        -e "s|__AP_SUBNET__|$AP_SUBNET|g" \
        -e "s|__AP_IP__|$AP_IP|g" \
        "$GW_TPL_FILE" | nft -f -
    return 0
  fi

  sed -e "s|__STA_IF__|$sta|g" \
      -e "s|__AP_IF__|$AP_IF|g" \
      -e "s|__AP_SUBNET__|$AP_SUBNET|g" \
      -e "s|__AP_IP__|$AP_IP|g" \
      "$TPL_FILE" | nft -f -
}

_write_dnsmasq_servers() {
  local active="$1"
  local adguard_dns="$2"
  local servers_file="$STATE_DIR/dnsmasq-servers.conf"
  if [[ "$active" == "1" && -n "$adguard_dns" ]]; then
    echo "server=${adguard_dns}" > "$servers_file"
  else
    : > "$servers_file"
  fi
}

_start_killswitch_watchdog() {
  local tun="$1"
  local adguard_dns="$2"
  local dpid="$3"
  local ks_script="$STATE_DIR/killswitch-watchdog.sh"
  cat > "$ks_script" <<'EOS'
#!/usr/bin/env bash
set -u
STATE_DIR="$1"
TUN_IF="$2"
ADGUARD_DNS="$3"
DMASQ_PID="$4"
SERVERS_FILE="$STATE_DIR/dnsmasq-servers.conf"
PREV_STATE="up"
echo "armed:up" > "$STATE_DIR/killswitch.state"

_is_up() {
  ip link show "$TUN_IF" 2>/dev/null | grep -q "UP" && \
    (ip -4 addr show dev "$TUN_IF" 2>/dev/null | grep -q "inet " || ip -4 route show dev "$TUN_IF" 2>/dev/null | grep -q .)
}

while kill -0 "$DMASQ_PID" 2>/dev/null; do
  if _is_up; then
    if [[ "$PREV_STATE" != "up" ]]; then
      if [[ -n "$ADGUARD_DNS" ]]; then
        echo "server=${ADGUARD_DNS}" > "$SERVERS_FILE"
        kill -HUP "$DMASQ_PID" 2>/dev/null || true
      fi
      sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true
      PREV_STATE="up"
      echo "armed:up" > "$STATE_DIR/killswitch.state"
    fi
  else
    if [[ "$PREV_STATE" != "down" ]]; then
      sysctl -w net.ipv4.ip_forward=0 >/dev/null 2>&1 || true
      : > "$SERVERS_FILE"
      kill -HUP "$DMASQ_PID" 2>/dev/null || true
      PREV_STATE="down"
      echo "tripped:down" > "$STATE_DIR/killswitch.state"
    fi
  fi
  sleep 2
done
EOS
  chmod 700 "$ks_script"
  nohup bash "$ks_script" "$STATE_DIR" "$tun" "$adguard_dns" "$dpid" >/dev/null 2>&1 &
  echo "$!" > "$STATE_DIR/killswitch-watchdog.pid"
}

cmd_check() {
  local sta
  sta="$(detect_sta_iface)"
  if [[ -z "$sta" ]]; then
    echo "No active Wi-Fi managed interface detected."
    return 1
  fi
  echo "Managed Wi-Fi interface: $sta"
  local chan
  chan="$(detect_channel "$sta" || true)"
  echo "Current channel: ${chan:-unknown}"
  check_ap_sta_support "$sta"
  if _tun_ready "$TUN_IF_DEFAULT"; then
    echo "Gateway tunnel: $TUN_IF_DEFAULT UP"
  else
    echo "Gateway tunnel: $TUN_IF_DEFAULT INACTIVE"
  fi
}

cmd_check_tun() {
  local tun="${RIGEL_TUN_IF:-$TUN_IF_DEFAULT}"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --tun) shift; tun="${1:-$tun}" ;;
      *) echo "Unknown check-tun flag: $1" >&2; exit 2 ;;
    esac
    shift
  done
  if _tun_ready "$tun"; then
    echo "OK: Gateway tunnel '${tun}' is UP and routable."
    return 0
  fi
  echo "Error: Gateway LAN requires active tunnel interface '${tun}' (Happ/Xray VPN not UP or has no IPv4 route)." >&2
  return 1
}

cmd_health() {
  local mode="inactive"
  if [[ -f "$STATE_DIR/mode" ]]; then
    mode="$(cat "$STATE_DIR/mode" 2>/dev/null || echo "inactive")"
  elif [[ -f "$STATE_DIR/offline_mode" ]]; then
    mode="$([[ "$(cat "$STATE_DIR/offline_mode" 2>/dev/null)" == "1" ]] && echo "offline-lan" || echo "private-lan")"
  fi
  local ap_up="no" ap_type="none" ap_ip_ok="no"
  if ip link show "$AP_IF" >/dev/null 2>&1; then
    ip link show "$AP_IF" | grep -q "UP" && ap_up="yes"
    ap_type="$(iw dev "$AP_IF" info 2>/dev/null | awk '/type/{print $2; exit}')"
    ip -4 addr show dev "$AP_IF" 2>/dev/null | grep -q "${AP_IP}/" && ap_ip_ok="yes"
  fi
  local hostapd_alive="no" dnsmasq_alive="no"
  if [[ -f "$STATE_DIR/hostapd.pid" ]] && kill -0 "$(cat "$STATE_DIR/hostapd.pid" 2>/dev/null)" 2>/dev/null; then
    hostapd_alive="yes"
  fi
  if [[ -f "$STATE_DIR/dnsmasq.pid" ]] && kill -0 "$(cat "$STATE_DIR/dnsmasq.pid" 2>/dev/null)" 2>/dev/null; then
    dnsmasq_alive="yes"
  fi
  local dns_bound="no" dhcp_bound="no"
  if command -v ss >/dev/null 2>&1; then
    ss -H -ulnp '( sport = :53 )' 2>/dev/null | grep -q "${AP_IP}:53" && dns_bound="yes"
    ss -H -ulnp '( sport = :67 )' 2>/dev/null | grep -qE "0\.0\.0\.0%${AP_IF}:67|${AP_IP}.*:67|0\.0\.0\.0:67" && dhcp_bound="yes"
  fi
  local tun="$TUN_IF_DEFAULT"
  [[ -f "$STATE_DIR/tun_iface" ]] && tun="$(cat "$STATE_DIR/tun_iface" 2>/dev/null || echo "$TUN_IF_DEFAULT")"
  local tun_up="no"
  _tun_ready "$tun" && tun_up="yes"
  local ks="no"
  [[ -f "$STATE_DIR/killswitch" && "$(cat "$STATE_DIR/killswitch" 2>/dev/null)" == "1" ]] && ks="yes"
  local ks_state="none"
  [[ -f "$STATE_DIR/killswitch.state" ]] && ks_state="$(cat "$STATE_DIR/killswitch.state" 2>/dev/null || echo "none")"
  local ip_fwd
  ip_fwd="$(sysctl -n net.ipv4.ip_forward 2>/dev/null || echo "0")"
  echo "mode=${mode} ap_if=${AP_IF} ap_up=${ap_up} ap_type=${ap_type:-none} ap_ip=${ap_ip_ok} hostapd=${hostapd_alive} dnsmasq=${dnsmasq_alive} dns_53=${dns_bound} dhcp_67=${dhcp_bound} tun_if=${tun} tun_up=${tun_up} kill_switch=${ks} kill_switch_state=${ks_state} ip_forward=${ip_fwd}"
}

cmd_start() {
  local mode="private-lan"
  local kill_switch="${RIGEL_KILL_SWITCH:-0}"
  local tun="${RIGEL_TUN_IF:-$TUN_IF_DEFAULT}"
  local adguard_dns="${RIGEL_ADGUARD_DNS:-}"

  [[ "${RIGEL_OFFLINE_LAN:-0}" == "1" ]] && mode="offline-lan"
  [[ "${RIGEL_GATEWAY_LAN:-0}" == "1" ]] && mode="gateway-lan"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --offline) mode="offline-lan" ;;
      --private) mode="private-lan" ;;
      --gateway) mode="gateway-lan" ;;
      --kill-switch) kill_switch="1" ;;
      --tun) shift; tun="${1:-$tun}" ;;
      --adguard-dns) shift; adguard_dns="${1:-}" ;;
      *) echo "Unknown start flag: $1" >&2; exit 2 ;;
    esac
    shift
  done

  if [[ "${EUID}" -ne 0 && !( "${RIGEL_NET_TEST_MODE:-0}" == "1" && "$STATE_DIR" != "/run/rigel-hub-net" ) ]]; then
    echo "Error: rigel-net.sh start requires root privileges (run via sudo)." >&2
    exit 1
  fi
  if [[ "${RIGEL_NET_CONFIRM:-0}" != "1" ]]; then
    echo "Refusing to modify network/firewall without explicit confirmation (RIGEL_NET_CONFIRM=1)." >&2
    exit 1
  fi
  local psk="${RIGEL_AP_PSK:-}"
  if [[ ${#psk} -lt 8 || ${#psk} -gt 63 ]]; then
    echo "Error: Set RIGEL_AP_PSK (8-63 characters) before starting private AP." >&2
    exit 1
  fi

  if [[ "$mode" == "gateway-lan" ]]; then
    if ! _tun_ready "$tun"; then
      echo "Error: Gateway LAN requires active tunnel interface '${tun}' (Happ/Xray VPN not UP or has no IPv4 route)." >&2
      exit 1
    fi
  fi

  if ! command -v dnsmasq >/dev/null 2>&1; then
    echo "Error: dnsmasq is required for AP DHCP/DNS but is not installed." >&2
    exit 1
  fi
  if ! command -v hostapd >/dev/null 2>&1 && ! command -v nmcli >/dev/null 2>&1; then
    echo "Error: Neither hostapd nor nmcli is available. Install hostapd (sudo apt install hostapd)." >&2
    exit 1
  fi

  local sta
  sta="$(detect_sta_iface)"
  if [[ -z "$sta" ]]; then
    echo "Error: Could not detect any Wi-Fi interface." >&2
    exit 1
  fi
  check_ap_sta_support "$sta"

  local chan="${RIGEL_AP_CHANNEL:-$(detect_channel "$sta" || echo 6)}"
  [[ -z "$chan" || "$chan" == "0" ]] && chan="6"

  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"

  local tx_active=1
  _rollback_tx() {
    if [[ "${tx_active:-0}" -eq 1 ]]; then
      echo "Startup aborted; rolling back Rigel networking resources..." >&2
      tx_active=0
      cmd_stop >/dev/null 2>&1 || true
    fi
  }
  trap '_rollback_tx' ERR

  # Stage 1: Clean stale Rigel processes & confirm AP DNS/DHCP sockets are free before touching interfaces
  _stop_rigel_process "$STATE_DIR/killswitch-watchdog.pid" "$STATE_DIR/killswitch-watchdog.sh" "Rigel kill-switch watchdog"
  _stop_rigel_process "$STATE_DIR/hostapd.pid" "$STATE_DIR/hostapd.conf" "Rigel hostapd"
  _stop_rigel_process "$STATE_DIR/dnsmasq.pid" "$STATE_DIR/dnsmasq.conf" "Rigel dnsmasq"
  _verify_dhcp_dns_ports_free

  echo "$sta" > "$STATE_DIR/sta_iface"
  echo "$AP_IF" > "$STATE_DIR/ap_iface"
  echo "$mode" > "$STATE_DIR/mode"
  echo "$([[ "$mode" == "offline-lan" ]] && echo 1 || echo 0)" > "$STATE_DIR/offline_mode"
  echo "$tun" > "$STATE_DIR/tun_iface"
  echo "$kill_switch" > "$STATE_DIR/killswitch"
  sysctl -n net.ipv4.ip_forward > "$STATE_DIR/prev_ip_forward"

  # Stage 2: Create & configure AP interface ($AP_IF) and assign gateway IP ($AP_IP/24)
  if ip link show "$AP_IF" >/dev/null 2>&1; then
    if command -v nmcli >/dev/null 2>&1; then
      nmcli con down "rigel-hub-ap" >/dev/null 2>&1 || true
      nmcli dev set "$AP_IF" managed no >/dev/null 2>&1 || true
    fi
    ip link set "$AP_IF" down >/dev/null 2>&1 || true
    iw dev "$AP_IF" del >/dev/null 2>&1 || ip link delete "$AP_IF" >/dev/null 2>&1 || true
  fi

  local sta_mac ap_mac=""
  sta_mac="$(cat "/sys/class/net/$sta/address" 2>/dev/null || true)"
  if [[ "$sta_mac" =~ ^([0-9a-fA-F]{2}):(.+)$ ]]; then
    local b0_hex=$(( (0x${BASH_REMATCH[1]} | 0x02) ^ 0x04 ))
    b0_hex=$(( b0_hex & 0xFE ))
    ap_mac="$(printf '%02x:%s' "$b0_hex" "${BASH_REMATCH[2]}")"
  fi

  if [[ -n "$ap_mac" ]]; then
    iw dev "$sta" interface add "$AP_IF" type __ap addr "$ap_mac" 2>/dev/null || {
      iw dev "$sta" interface add "$AP_IF" type __ap
      ip link set dev "$AP_IF" address "$ap_mac"
    }
  else
    iw dev "$sta" interface add "$AP_IF" type __ap
  fi

  if command -v hostapd >/dev/null 2>&1; then
    if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then
      mkdir -p /run/NetworkManager/conf.d
      cat > "$NM_UNMANAGED_CONF" <<EOF
[keyfile]
unmanaged-devices=interface-name:${AP_IF}
EOF
      nmcli general reload >/dev/null 2>&1 || true
      nmcli dev set "$AP_IF" managed no >/dev/null 2>&1 || true
    fi
    iw dev "$AP_IF" set type __ap >/dev/null 2>&1 || true
    ip link set "$AP_IF" up
  fi

  ip addr replace "$AP_IP/24" dev "$AP_IF"
  _wait_ap_ip_ready "$AP_IF" "$AP_IP"

  # Stage 3: Apply nftables firewall & IPv4 forwarding policy BEFORE exposing the AP SSID
  if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw allow in on "$AP_IF" >/dev/null 2>&1 || true
  fi

  if [[ "$mode" == "gateway-lan" ]]; then
    sysctl -w net.ipv4.ip_forward=1 >/dev/null
  else
    sysctl -w net.ipv4.ip_forward=0 >/dev/null 2>&1 || true
  fi

  _apply_nftables "$sta" "$mode" "$tun"

  if command -v iptables >/dev/null 2>&1 && iptables -L DOCKER-USER >/dev/null 2>&1; then
    iptables -C DOCKER-USER -i "$sta" -p tcp -m multiport --dports 8000,8081,8082,18081,3000,5354 -m comment --comment "rigel_hub_wan_block" -j DROP >/dev/null 2>&1 || \
      iptables -I DOCKER-USER -i "$sta" -p tcp -m multiport --dports 8000,8081,8082,18081,3000,5354 -m comment --comment "rigel_hub_wan_block" -j DROP
  fi

  # Stage 4: Start hostapd (or NetworkManager AP fallback) and re-confirm AP address state
  if command -v hostapd >/dev/null 2>&1; then
    local ap_hw_mode="g"
    if [[ "$chan" -gt 14 ]] 2>/dev/null; then
      ap_hw_mode="a"
    fi
    cat > "$STATE_DIR/hostapd.conf" <<EOF
interface=$AP_IF
driver=nl80211
ssid=$AP_SSID
hw_mode=$ap_hw_mode
channel=$chan
ieee80211n=1
wmm_enabled=1
wpa=2
wpa_passphrase=$psk
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
EOF
    chmod 600 "$STATE_DIR/hostapd.conf"
    hostapd -B -P "$STATE_DIR/hostapd.pid" "$STATE_DIR/hostapd.conf"
    local hpid="" h_ok=0 i
    for ((i = 0; i < 20; i++)); do
      hpid="$(cat "$STATE_DIR/hostapd.pid" 2>/dev/null || true)"
      if [[ -n "$hpid" ]] && kill -0 "$hpid" 2>/dev/null; then
        h_ok=1
        break
      fi
      sleep 0.1
    done
    if [[ "$h_ok" -ne 1 ]]; then
      echo "Error: hostapd failed to stay running on $AP_IF." >&2
      false
    fi
    ip addr replace "$AP_IP/24" dev "$AP_IF"
    _wait_ap_ip_ready "$AP_IF" "$AP_IP"
  else
    echo "Note: hostapd not installed; attempting NetworkManager AP profile on $AP_IF (channel $chan)."
    for _ in $(seq 1 10); do
      nmcli -t -f DEVICE dev 2>/dev/null | grep -qx "$AP_IF" && break
      sleep 0.2
    done
    local band="bg"
    if [[ "$chan" -gt 14 ]] 2>/dev/null; then
      band="a"
    fi
    nmcli con delete "rigel-hub-ap" >/dev/null 2>&1 || true
    nmcli dev set "$AP_IF" managed yes >/dev/null 2>&1 || true
    nmcli con add type wifi ifname "$AP_IF" con-name "rigel-hub-ap" autoconnect no ssid "$AP_SSID" \
      mode ap wifi.band "$band" wifi.channel "$chan" \
      ipv4.method manual ipv4.addresses "$AP_IP/24" \
      wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$psk" >/dev/null
    nmcli con up "rigel-hub-ap"
    ip addr replace "$AP_IP/24" dev "$AP_IF"
    _wait_ap_ip_ready "$AP_IF" "$AP_IP"
  fi

  # Stage 5: Start dnsmasq DHCP/DNS strictly bound to $AP_IP on $AP_IF
  if [[ "$mode" == "offline-lan" ]]; then
    _write_dnsmasq_servers 0 ""
  else
    _write_dnsmasq_servers 1 "$adguard_dns"
  fi

  cat > "$STATE_DIR/dnsmasq.conf" <<EOF
interface=$AP_IF
except-interface=lo
bind-interfaces
listen-address=$AP_IP
no-resolv
servers-file=$STATE_DIR/dnsmasq-servers.conf
dhcp-range=10.77.0.10,10.77.0.200,255.255.255.0,12h
dhcp-option=option:router,$AP_IP
dhcp-option=option:dns-server,$AP_IP
dhcp-leasefile=$STATE_DIR/dnsmasq.leases
pid-file=$STATE_DIR/dnsmasq.pid
address=/rigel.local/$AP_IP
EOF
  if [[ "$mode" == "gateway-lan" || ( -n "$adguard_dns" && "$mode" == "private-lan" ) ]]; then
    echo "add-subnet=32" >> "$STATE_DIR/dnsmasq.conf"
  fi
  dnsmasq --conf-file="$STATE_DIR/dnsmasq.conf"
  local dpid="" d_i
  for ((d_i = 0; d_i < 20; d_i++)); do
    dpid="$(cat "$STATE_DIR/dnsmasq.pid" 2>/dev/null || true)"
    if [[ -n "$dpid" ]] && kill -0 "$dpid" 2>/dev/null; then
      break
    fi
    sleep 0.1
  done
  _verify_dnsmasq_sockets_owned "$dpid"

  # Stage 6: Arm kill-switch watchdog if configured
  if [[ "$mode" == "gateway-lan" && "$kill_switch" == "1" ]]; then
    _start_killswitch_watchdog "$tun" "$adguard_dns" "$dpid"
  fi

  tx_active=0
  trap - ERR
  local mode_lbl="Private AP"
  [[ "$mode" == "offline-lan" ]] && mode_lbl="Offline LAN AP"
  [[ "$mode" == "gateway-lan" ]] && mode_lbl="Gateway LAN AP (via $tun$([[ "$kill_switch" == "1" ]] && echo ', kill-switch armed'))"
  echo "${mode_lbl} ready on $AP_IF ($AP_IP) sharing radio channel $chan with $sta."
}

cmd_stop() {
  if [[ "${EUID}" -ne 0 && !( "${RIGEL_NET_TEST_MODE:-0}" == "1" && "$STATE_DIR" != "/run/rigel-hub-net" ) ]]; then
    echo "Error: rigel-net.sh stop requires root privileges (run via sudo)." >&2
    exit 1
  fi
  local sta=""
  [[ -f "$STATE_DIR/sta_iface" ]] && sta="$(cat "$STATE_DIR/sta_iface" 2>/dev/null || true)"

  _stop_rigel_process "$STATE_DIR/killswitch-watchdog.pid" "$STATE_DIR/killswitch-watchdog.sh" "Rigel kill-switch watchdog" || true
  rm -f "$STATE_DIR/killswitch-watchdog.sh" "$STATE_DIR/killswitch.state"

  _stop_rigel_process "$STATE_DIR/hostapd.pid" "$STATE_DIR/hostapd.conf" "Rigel hostapd" || true
  rm -f "$STATE_DIR/hostapd.conf"

  if command -v nmcli >/dev/null 2>&1; then
    nmcli con down "rigel-hub-ap" >/dev/null 2>&1 || true
    nmcli con delete "rigel-hub-ap" >/dev/null 2>&1 || true
  fi

  _stop_rigel_process "$STATE_DIR/dnsmasq.pid" "$STATE_DIR/dnsmasq.conf" "Rigel dnsmasq" || true
  rm -f "$STATE_DIR/dnsmasq.conf" "$STATE_DIR/dnsmasq-servers.conf" "$STATE_DIR/dnsmasq.leases"

  nft delete table inet rigel_hub >/dev/null 2>&1 || true
  if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw delete allow in on "$AP_IF" >/dev/null 2>&1 || true
  fi
  if [[ -n "$sta" ]] && command -v iptables >/dev/null 2>&1; then
    iptables -D DOCKER-USER -i "$sta" -p tcp -m multiport --dports 8000,8081,8082,18081,3000,5354 -m comment --comment "rigel_hub_wan_block" -j DROP >/dev/null 2>&1 || true
  fi
  if [[ -f "$STATE_DIR/prev_ip_forward" ]]; then
    sysctl -w "net.ipv4.ip_forward=$(cat "$STATE_DIR/prev_ip_forward")" >/dev/null 2>&1 || true
    rm -f "$STATE_DIR/prev_ip_forward"
  fi
  if ip link show "$AP_IF" >/dev/null 2>&1; then
    ip link set "$AP_IF" down >/dev/null 2>&1 || true
    iw dev "$AP_IF" del >/dev/null 2>&1 || ip link delete "$AP_IF" >/dev/null 2>&1 || true
  fi
  if [[ -f "$NM_UNMANAGED_CONF" ]]; then
    rm -f "$NM_UNMANAGED_CONF"
    command -v nmcli >/dev/null 2>&1 && nmcli general reload >/dev/null 2>&1 || true
  fi
  rm -f "$STATE_DIR/sta_iface" "$STATE_DIR/ap_iface" "$STATE_DIR/mode" "$STATE_DIR/offline_mode" "$STATE_DIR/tun_iface" "$STATE_DIR/killswitch"
  echo "Rigel Hub networking resources cleaned up."
}

case "${1:-}" in
  check) cmd_check ;;
  check-tun) shift; cmd_check_tun "$@" ;;
  health) cmd_health ;;
  start) shift; cmd_start "$@" ;;
  stop) cmd_stop ;;
  *)
    echo "Usage: $0 {check|check-tun [--tun IFACE]|health|start [--offline|--private|--gateway] [--kill-switch] [--tun IFACE] [--adguard-dns HOST#PORT]|stop}" >&2
    exit 2
    ;;
esac
