http:
  pprof:
    port: 6060
    enabled: false
  address: 0.0.0.0:__ADGUARD_WEB_PORT__
  session_ttl: 720h
users:
  - name: __ADGUARD_USER__
    password: __ADGUARD_PASSWORD_HASH__
auth_attempts: 5
block_auth_min: 15
theme: auto
dns:
  bind_hosts:
    - 0.0.0.0
  port: __ADGUARD_DNS_PORT__
  anonymize_client_ip: false
  ratelimit: 30
  blocking_mode: default
  edns_client_subnet:
    custom_ip: ""
    enabled: true
    use_custom: false
  upstream_dns:
__ADGUARD_UPSTREAMS_YAML__
  bootstrap_dns:
__ADGUARD_BOOTSTRAP_YAML__
  all_servers: false
  fastest_addr: false
  cache_size: 4194304
  cache_ttl_min: 60
  cache_ttl_max: 86400
  cache_optimistic: true
  use_private_ptr_resolvers: false
filtering:
  blocking_mode: default
  protection_enabled: true
  filtering_enabled: true
  rewrites:
    - domain: rigel.local
      answer: __AP_GATEWAY__
filters:
  - enabled: true
    url: https://adguardteam.github.io/HostlistsRegistry/assets/filter_1.txt
    name: AdGuard DNS filter
    id: 1
log:
  enabled: true
  file: ""
  max_backups: 0
  max_size: 100
  max_age: 3
  compress: false
  local_time: false
  verbose: false
schema_version: 29
