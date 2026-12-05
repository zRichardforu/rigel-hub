# Dedicated nftables ruleset for Rigel AI Hub (Private LAN mode).
# Scoped exclusively to `table inet rigel_hub` so existing host firewall rules are preserved.
# Placeholders: __STA_IF__, __AP_IF__, __AP_SUBNET__, __AP_IP__

table inet rigel_hub {
    chain input_guard {
        type filter hook input priority -10; policy accept;

        # Always allow loopback and established/related flows
        iifname "lo" accept
        ct state established,related accept

        # Prevent public Wi-Fi / WAN clients from reaching private Rigel services (IPv4 & IPv6)
        iifname "__STA_IF__" tcp dport { 8000, 8081, 8082, 18081, 3000, 5354 } drop
        iifname "__STA_IF__" udp dport 5354 drop
        iifname "__STA_IF__" ct state new,invalid drop

        # Allow private AP clients only to DHCP, DNS, AI Hub (8000), and Personal Search (8081)
        iifname "__AP_IF__" tcp dport { 8082, 18081, 3000, 5354 } drop
        iifname "__AP_IF__" udp dport 5354 drop
        iifname "__AP_IF__" meta nfproto ipv6 drop
        iifname "__AP_IF__" icmp type echo-request accept
        iifname "__AP_IF__" udp dport { 53, 67 } accept
        iifname "__AP_IF__" tcp dport { 53, 8000, 8081 } accept
        iifname "__AP_IF__" drop
    }

    chain forward_guard {
        type filter hook forward priority -10; policy accept;

        # Private LAN isolates clients to local Hub + server-side search; no general client WAN forwarding.
        iifname "__AP_IF__" meta nfproto ipv6 drop
        oifname "__AP_IF__" meta nfproto ipv6 drop
        iifname "__AP_IF__" drop
        oifname "__AP_IF__" drop
    }
}
