{ lib, ... }:
{
  # Import into each promoted Eva's original configuration when it is recovered.
  # The existing cluster-node profile uses the nftables firewall backend.
  networking.firewall.extraInputRules = lib.mkAfter ''
    ip saddr 192.168.1.0/24 tcp dport { 2379, 2380 } accept comment "eva-control-plane-etcd"
    ip saddr { 192.168.1.0/24, 10.44.0.0/16 } tcp dport 6443 accept comment "eva-control-plane-api"
    ip saddr 10.44.0.0/16 ip daddr 10.44.0.0/16 meta mark & 0x00000f00 == 0x00000200 accept comment "eva-cilium-proxy"
  '';
  # Cilium marks replies destined for its transparent DNS proxy as 0x200.
  # That local policy route intentionally differs from the physical ingress.
  networking.firewall.extraReversePathFilterRules = lib.mkAfter ''
    ip saddr 10.44.0.0/16 ip daddr 10.44.0.0/16 meta mark & 0x00000f00 == 0x00000200 accept comment "eva-cilium-proxy"
  '';
}
