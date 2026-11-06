# kube-vip API VIP

This cluster uses kube-vip static pods to advertise the Kubernetes API VIP.

- VIP: `192.168.1.11`
- DNS: `k8s-api.lab.home`
- Interface: `enp5s0f1np1` on Eva 1–3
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
kubectl --server=https://k8s-api.lab.home:6443 get --raw=/readyz
```

## Converged Eva control plane

Eva 1–3 each run this manifest on their 10 Gb `enp5s0f1np1` interface.
`eva-1.yaml` is retained as an identical compatibility copy. Eva 4 is a
storage-only worker and must not receive control-plane static pods.

The bootstrap inventories are `../nodes/eva-{1,2,3,4}.yaml`. Eva 1–3 retain
`homelab.rcrumana.xyz/node-plane=storage` for storage placement and also carry
`node-role.kubernetes.io/control-plane`. They are untainted. Eva 4 retains the
storage NoSchedule taint. Application placement selects the standard control
role independently of the storage label.

Host configuration is now authoritative in the private
[cluster-node repository](https://git.rcrumana.xyz/rcrumana/cluster-node).
Its NixOS modules provide scoped API/etcd firewall rules, the Cilium proxy mark
exception for reverse-path and input filters, `nsenter` in containerd's PATH,
and copy-if-absent Cilium CNI bootstrap configuration. The temporary Eva 1
systemd bridges have been removed from the running host. Files under
`../nixos/` and the two `../nodes/eva-1-*-override.conf` files are historical
recovery references, not installation instructions for the current hosts.

`k8s-api.lab.home` must resolve to `192.168.1.11`. The API certificate covers
this DNS name; it does not cover `IP:192.168.1.11`.

Kubeadm adds `node.kubernetes.io/exclude-from-external-load-balancers` during
promotion. Remove that label on hybrid Evas, as the role-aware host script does,
so MetalLB can advertise LAN service addresses from their storage interfaces.
