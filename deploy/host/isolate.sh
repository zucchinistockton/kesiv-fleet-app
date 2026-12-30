#!/bin/bash
# Runs inside the controller container: no way from it to its neighbours on the bridge, and none
# back (issue #18). The console is not affected: it arrives over the container's own loopback.
set -euo pipefail
# It replaces every firewall rule of the machine it runs on. On the host that would be a disaster.
systemd-detect-virt --container --quiet || { echo "Only for inside the controller container." >&2; exit 1; }
command -v nft >/dev/null || { apt-get -q update >/dev/null; DEBIAN_FRONTEND=noninteractive apt-get -qy install --no-install-recommends nftables >/dev/null; }
gateway=$(ip -4 route show default | awk '{ print $3; exit }')
cat > /etc/nftables.conf <<NFT
#!/usr/sbin/nft -f
# Written by deploy/host/isolate.sh at every update.
flush ruleset
table inet kesiv_isolate {
  set private4 {
    type ipv4_addr; flags interval
    elements = { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 }
  }
  # Addresses of connected servers, kept up to date by deploy/agent-port.sh. Empty: nobody.
  set nodes4 { type ipv4_addr; }
  set nodes6 { type ipv6_addr; }
  chain input {
    type filter hook input priority filter; policy drop;
    iif "lo" accept
    ct state established,related accept
    udp sport 67 udp dport 68 accept
    tcp dport 8443 ip saddr @nodes4 accept
    tcp dport 8443 ip6 saddr @nodes6 accept
    icmpv6 type { nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert } accept
  }
  chain output {
    type filter hook output priority filter; policy accept;
    oif "lo" accept
    ct state established,related accept
    # The host answers DNS and DHCP on the bridge; everything else private is off limits.
    ip daddr ${gateway:?no default route} meta l4proto { tcp, udp } th dport 53 accept
    udp dport 67 accept
    icmpv6 type { nd-router-solicit, nd-neighbor-solicit, nd-neighbor-advert } accept
    ip daddr @private4 counter reject
    ip6 daddr { fc00::/7, fe80::/10 } counter reject
  }
}
NFT
systemctl enable -q nftables.service
systemctl restart nftables.service
if systemctl is-active -q kesiv-fleet-door.timer; then systemctl start kesiv-fleet-door.service; fi
