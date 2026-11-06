# Cilium bootstrap and upgrades

Cilium remains day-0 infrastructure, upgraded manually with Helm independently
of Argo CD. The canonical values are
`cluster/platform/base/networking/cilium/values.yaml`. They now represent the
live native routing, Kubernetes IPAM, DSR service forwarding, API VIP DNS name,
and Cilium/Linkerd CNI integration. The old Helm release metadata did not record
those imperative settings; do not reuse empty historical release values.

Stage upgrades one supported minor at a time, starting with the latest patch
in the existing minor. The completed 2026-11-06 upgrade was 1.18.4 → 1.18.16 →
1.19.10 → 1.20.4. All six agents, Envoy pods and both operators passed. Check upstream upgrade notes and exact supported versions at
each step rather than skipping minor versions.

Before Linux 7.2+ is booted, Cilium must include the BPF helper-probe fix for
[upstream issue #48016](https://github.com/cilium/cilium/issues/48016).
The Eva 4 canary demonstrated the failure on Linux 7.3.1 with Cilium 1.18.4;
rolling back to Linux 7.1.2 restored the data path. Node Ready alone is not a
successful upgrade check: require healthy Cilium, CSI, DNS/service access, and
a real PVC-backed workload before advancing to another node.

For a reviewed version, render first and compare `cilium-config` with the live
ConfigMap. Preserve `loadBalancer.mode=dsr`, the pod CIDR, and the chained CNI.
Pre-pull the pinned agent and Envoy images before changing the live release.
Then run from an independent administrator workstation:

```sh
helm upgrade cilium cilium --repo https://helm.cilium.io \
  --namespace kube-system --version 1.20.4 --reset-values \
  -f cluster/platform/base/networking/cilium/values.yaml \
  --timeout 15m
kubectl -n kube-system rollout status ds/cilium --timeout=15m
kubectl -n kube-system rollout status ds/cilium-envoy --timeout=15m
kubectl -n kube-system rollout status deploy/cilium-operator --timeout=10m
```

Do not use `--atomic` as a substitute for a reviewed CNI recovery procedure.
Keep copies of the previous manifest, ConfigMap, values and image digests on
the administrator PC. Verify all six agents and Envoy pods, both operators,
service traffic, CNI chain hashes, and application health after each step.
Never remove kube-proxy replacement or apply an old generic bootstrap command
to an existing cluster during an upgrade.
