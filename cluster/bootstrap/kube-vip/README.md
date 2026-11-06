# kube-vip API VIP

This cluster uses kube-vip static pods to advertise the Kubernetes API VIP.

- VIP: `192.168.1.11`
- DNS: `k8s-api.lab.home`
- Interface: `enp196s0`
- Mode: ARP with leader election
- Scope: control-plane VIP only; MetalLB still handles `LoadBalancer` services

The manifest in this directory is intentionally not applied by Argo CD. It uses
a dedicated local kubeconfig on each control-plane node:

```bash
sudo cp -a /etc/kubernetes/admin.conf /etc/kubernetes/kube-vip.conf
sudo sed -i 's#server: https://.*:6443#server: https://kubernetes:6443#' \
  /etc/kubernetes/kube-vip.conf
```

The pod maps `kubernetes` to `127.0.0.1`, which avoids a dependency loop where
kube-vip must use the VIP in order to elect the next VIP holder.

The static pod manifest must exist on each control-plane node at:

```text
/etc/kubernetes/manifests/kube-vip.yaml
```

Install or repair it on each control-plane node with:

```bash
sudo install -m 0644 -o root -g root \
  cluster/bootstrap/kube-vip/kube-vip.yaml \
  /etc/kubernetes/manifests/kube-vip.yaml
```

Verify:

```bash
kubectl -n kube-system get pods -o wide | grep kube-vip
kubectl -n kube-system get lease plndr-cp-lock -o wide
curl -k https://192.168.1.11:6443/readyz
```

## Eva 1 hybrid control plane

Eva 1 uses `eva-1.yaml`, with LAN interface `enp5s0f1np1`, instead of the
generic manifest above. Its kube-vip kubeconfig uses the same local API endpoint
and `kubernetes` host alias. Install the node-specific manifest only after the
local API server is ready.

The bootstrap inventory is `../nodes/eva-1.yaml`. Eva 1 retains
`homelab.rcrumana.xyz/node-plane=storage` for Ceph placement and also has the
standard `node-role.kubernetes.io/control-plane` label. Application placement
uses that independent control-plane label. Eva 1 is untainted, matching the
existing control nodes, so general applications and Vault can schedule there.

Until the original NixOS flake is recovered, the firewall bridge consists of
`scripts/eva-control-plane-firewall.sh` in `/root/eva1-promotion-20261105/` and
`../nodes/eva-1-nftables-override.conf` installed under
`/etc/systemd/system.control/nftables.service.d/90-control-plane.conf`.
The systemd control directory is writable while NixOS's normal unit directory
is a read-only store symlink. The bridge reapplies scoped API/etcd rules after
firewall start and reload. Import `../nixos/hybrid-control-plane-firewall.nix`
into the recovered host configuration before removing that bridge.

The firewall module and bridge also permit cluster-to-cluster packets marked
by Cilium for its transparent proxy (`0x200/0xf00`) through the reverse-path
and input filters. A packet trace on Eva 1 confirmed that strict reverse-path
filtering dropped DNS replies before they reached that proxy. This exception
keeps reverse-path checks for other traffic and leaves pod policies intact.
The mark is defined in [Cilium 1.18.4's source](https://github.com/cilium/cilium/blob/v1.18.4/pkg/datapath/linux/linux_defaults/mark.go).

Linkerd CNI also needs `nsenter` in containerd's `PATH`. The temporary service
override is `../nodes/eva-1-containerd-override.conf`, installed under
`/etc/systemd/system.control/containerd.service.d/90-cni-path.conf`. Its generated
environment file appends the kubelet closure's `nsenter` directory to the
existing runtime path. Import `../nixos/cni-helper-tools.nix` into the recovered
configuration and remove this override when switching to that declaration.

`k8s-api.lab.home` must resolve to `192.168.1.11`. Do not use
`https://192.168.1.11:6443` in kubeconfigs unless the apiserver certificate is
regenerated with `IP:192.168.1.11` in its SAN list.
