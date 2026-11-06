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

if ! printf '%s\n' "$chain" | "$grep" -Fq 'eva-control-plane-api'; then
  "$nft" add rule inet nixos-fw input-allow \
    ip saddr '{ 192.168.1.0/24, 10.44.0.0/16 }' tcp dport 6443 \
    accept comment '"eva-control-plane-api"'
fi
