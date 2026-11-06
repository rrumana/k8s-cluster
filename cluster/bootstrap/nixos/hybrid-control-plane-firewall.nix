{ lib, ... }:
{
  # Import into each promoted Eva's original configuration when it is recovered.
  # The existing cluster-node profile uses the nftables firewall backend.
  networking.firewall.extraInputRules = lib.mkAfter ''
    ip saddr 192.168.1.0/24 tcp dport { 2379, 2380 } accept comment "eva-control-plane-etcd"
    ip saddr { 192.168.1.0/24, 10.44.0.0/16 } tcp dport 6443 accept comment "eva-control-plane-api"
  '';
}
