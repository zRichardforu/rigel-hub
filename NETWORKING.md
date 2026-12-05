# Networking, Gateway LAN & AdGuard Home Architecture

## Operating Modes & Startup Dependency Graph (`./start.sh`)
- **Strict Dependency Sequence (`--gateway-lan` / `--private-lan` / `--offline-lan`):**
  1. Register `trap cleanup EXIT INT TERM` **before** mutating containers or networking state so any partial failure rolls back only resources owned by this startup invocation.
  2. For `--gateway-lan`: preflight `happ-xray` (`rigel-net.sh check-tun --tun "$TUN_IF"`) and prompt/validate `RIGEL_AP_PSK` before touching Compose containers or host interfaces.
  3. When AdGuard Home is active: render `data/adguard/conf/AdGuardHome.yaml`, start **only** `adguardhome` (`podman compose --profile adguard up -d adguardhome`), and wait until `127.0.0.1:5354` resolves `rigel.local` before proceeding.
  4. Configure AP networking via `sudo bash infrastructure/networking/rigel-net.sh start ...`:
     - Clean stale Rigel processes and verify DNS/DHCP ports (`53`/`67`) are free;
     - Create `uap0`, apply `10.77.0.1/24`, and verify non-tentative kernel IPv4 address ownership (`_wait_ap_ip_ready`);
     - Apply `net.ipv4.ip_forward` + `table inet rigel_hub` firewall policy **before** starting `hostapd`;
     - Start `hostapd` (or NetworkManager AP fallback), re-verify `uap0` IPv4 ownership (`_wait_ap_ip_ready`), then start `dnsmasq` (`10.77.0.1:53`, `--no-resolv`, `127.0.0.1#5354`) and confirm `ss` socket ownership (`_verify_dnsmasq_sockets_owned`);
     - Arm `killswitch-watchdog` when `--gateway-lan --kill-switch` is set.
  5. Re-verify `$PERSONAL_BIND` (`10.77.0.1`) readiness via `_wait_bind_ip_ready` on `start.sh` side.
  6. Start `searxng-agent` (`127.0.0.1:8082`) and then `searxng-personal` (`${PERSONAL_BIND}:8081`) **independently**, verifying container state and HTTP `/healthz` per service with service-specific error reporting and full transactional rollback on failure.
  7. Start `uvicorn` on `${BIND_HOST}:8000` and verify `/healthz`.

- **`--local` (default):** Binds Hub strictly to `127.0.0.1:8000` (local inference `127.0.0.1:18081`, Agent SearXNG `127.0.0.1:8082`, Personal SearXNG `127.0.0.1:8081`).
- **`--offline-lan`:** Brings up private Wi-Fi AP (`uap0`, `10.77.0.0/24`, gateway `10.77.0.1`) with `ip_forward=0`, local DHCP/DNS (`rigel.local -> 10.77.0.1`, `no-resolv`), Hub (`10.77.0.1:8000`), and strict default-deny `table inet rigel_hub` firewalling. Starts without failing if containers are unavailable.
- **`--private-lan`:** Private Wi-Fi AP serving local Hub (`10.77.0.1:8000`) and Personal SearXNG (`10.77.0.1:8081`, server-side retrieval). Renders `infrastructure/networking/nftables.conf.tpl` which explicitly drops client IPv4/IPv6 forwarding across WAN (`wlo1`) so AP clients stay isolated on local services.
- **`--gateway-lan [--kill-switch]`:**
  - Preflights the encrypted Happ/Xray TUN interface (`tun_interface = "happ-xray"`, default route `dev happ-xray`). Fails safely before changing firewall/AP state if missing.
  - Renders `infrastructure/networking/nftables-gateway.conf.tpl` scoped exclusively to `table inet rigel_hub`:
    - Forwards and masquerades AP client IPv4 traffic **only** across `oifname "happ-xray"`.
    - Explicitly drops `iifname "uap0" oifname "wlo1"`, IPv6 forwarding, and inbound WAN/TUN access to Hub/SearXNG/AdGuard/Inference.
    - Blocks AP clients from internal services (`8082`, `18081`, AdGuard UI `3000`, AdGuard DNS `5354`).
  - With `--kill-switch`: arms `killswitch-watchdog` to drop `ip_forward=0` and flush `dnsmasq-servers.conf` (`SIGHUP` to `dnsmasq`) within ~2s if `happ-xray` disappears—halting client forwarding and upstream DNS resolution without breaking `rigel.local` or host DNS, then cleanly restoring forwarding on tunnel recovery.

## Dedicated AdGuard Home DNS (`--adguard` / Gateway LAN default)
- Runs as rootless Podman container `rigel-adguard` (`docker.io/adguard/adguardhome@sha256:53ab56791bd418ba6675f8a57ff48e4c24333cfe01dd522af9373d33527ce54d`, profile `adguard`).
- Binds strictly to `127.0.0.1:5354` (DNS TCP/UDP) and `127.0.0.1:3000` (bcrypt-protected Admin Web UI; generated credentials in `data/adguard.env`, chmod `0600`).
- `dnsmasq` (`10.77.0.1:53`) serves ONLY the AP subnet (`--no-resolv`, `address=/rigel.local/10.77.0.1`, `--servers-file` pointing to `127.0.0.1#5354` with `--add-subnet=32`).
- Ubuntu host DNS (`/etc/resolv.conf`, `systemd-resolved`, NetworkManager) is never modified.

## Proxy Safety & Manual Verification
- Hub internal HTTP clients (`InferenceClient`, `SearXNGClient`, Playwright browser/health checks) enforce `trust_env=False` or `--noproxy '*'`. `start.sh` merges local/LAN exclusions (`127.0.0.1,localhost,::1,10.77.0.1,10.77.0.0/24,rigel.local`) into `NO_PROXY`, while `PySocks` is installed cleanly for external proxy compatibility.
- Personal SearXNG always binds either `127.0.0.1:8081` (`--local`) or verified `10.77.0.1:8081` (LAN modes) — never `0.0.0.0`, and `net.ipv4.ip_nonlocal_bind` remains `0`.

### Manual Host Verification Commands (Gateway LAN + Kill Switch)
```bash
./stop.sh
./start.sh --gateway-lan --kill-switch
# In another terminal once Hub healthz OK prints:
ip -br addr show uap0
podman ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
ss -tulnp | grep -E '53|67|3000|5354|8000|8081|8082'
sudo bash infrastructure/networking/rigel-net.sh health
sudo nft list table inet rigel_hub
./stop.sh
```


## Work continuation (2026-12-03)

Work uses network=none even when vpn_egress is selected and Happ is up. Rootless networking enforcement is unverified, so no slirp or host networking fallback is permitted. Existing Gateway LAN, DNS, SearXNG and firewall scripts were not changed during this continuation.

Phase 10 continuation retains network=none for Work. No changes were made to production tunnel, DNS, AP, kill-switch, SearXNG, startup or rollback scripts. The Phase 7H test shim writer was fixed to flush/fsync JSON before releasing its exclusive file lock, and helper cleanup now terminates its own failed-test subprocess. These are harness fixes; startup-order and ownership assertions remain intact.
