# Dedicated nftables ruleset for Rigel AI Hub Gateway LAN mode (Happ/Xray TUN egress only).
# Scoped exclusively to `table inet rigel_hub` so existing host firewall rules are preserved.
# Placeholders: __STA_IF__, __AP_IF__, __TUN_IF__, __AP_SUBNET__, __AP_IP__

table inet rigel_hub {
    chain input_guard {
        type filter hook input priority -10; policy accept;

        iifname "lo" accept
        ct state established,related accept

        # Block inbound access to Hub, SearXNG, inference, and AdGuard from STA and TUN interfaces
        iifname { "__STA_IF__", "__TUN_IF__" } tcp dport { 8000, 8081, 8082, 18081, 3000, 5354 } drop
        iifname { "__STA_IF__", "__TUN_IF__" } udp dport 5354 drop
        iifname { "__STA_IF__", "__TUN_IF__" } ct state new,invalid drop

        # Allow AP clients only to local DHCP (67), DNS (53), ICMP, Hub (8000), and Personal Search (8081)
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

        # Prevent IPv6 forwarding leaks on AP
        iifname "__AP_IF__" meta nfproto ipv6 drop
        oifname "__AP_IF__" meta nfproto ipv6 drop

        # Permit AP client traffic ONLY across the encrypted TUN interface (never directly to __STA_IF__)
        iifname "__AP_IF__" oifname "__TUN_IF__" ip saddr __AP_SUBNET__ accept
        iifname "__TUN_IF__" oifname "__AP_IF__" ct state established,related accept

        # Explicit fail-closed drop for STA leaks and any non-tunnel AP forwarding
        iifname "__AP_IF__" oifname "__STA_IF__" drop
        iifname "__STA_IF__" oifname "__AP_IF__" drop
        iifname "__AP_IF__" drop
        oifname "__AP_IF__" drop
    }

    chain nat_post {
        type nat hook postrouting priority srcnat; policy accept;
        ip saddr __AP_SUBNET__ oifname "__TUN_IF__" masquerade
    }
}
