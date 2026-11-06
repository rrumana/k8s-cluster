#!/bin/sh
# Temporary persistent bridge until the original NixOS profile is available.
# Install as root on a promoted Eva; hook into nftables.service start and reload.
set -eu

nft=/run/current-system/sw/bin/nft
grep=/run/current-system/sw/bin/grep
chain=$($nft list chain inet nixos-fw input-allow)

if ! printf '%s\n' "$chain" | "$grep" -Fq 'eva-control-plane-etcd'; then
  "$nft" add rule inet nixos-fw input-allow \
    ip saddr 192.168.1.0/24 tcp dport '{ 2379, 2380 }' \
    accept comment '"eva-control-plane-etcd"'
fi

# Cilium's transparent DNS proxy receives untracked replies for pod addresses
# on the host. Its 0x200 mark selects the proxy's local routing table, which
# otherwise fails NixOS's strict reverse-path check on the physical interface.
for proxy_chain in rpfilter-allow input-allow; do
  if ! "$nft" list chain inet nixos-fw "$proxy_chain" | "$grep" -Fq 'eva-cilium-proxy'; then
    "$nft" add rule inet nixos-fw "$proxy_chain" \
      ip saddr 10.44.0.0/16 ip daddr 10.44.0.0/16 \
      meta mark '&' 0x00000f00 == 0x00000200 \
      accept comment '"eva-cilium-proxy"'
  fi
done

if ! printf '%s\n' "$chain" | "$grep" -Fq 'eva-control-plane-api'; then
  "$nft" add rule inet nixos-fw input-allow \
    ip saddr '{ 192.168.1.0/24, 10.44.0.0/16 }' tcp dport 6443 \
    accept comment '"eva-control-plane-api"'
fi
