# Eva 4 IPv6 egress canary

This canary adds IPv6 to Cilium only on `eva-4`, keeping Kubernetes IPAM,
`10.44.0.0/24` on that Node, native IPv4 routing, DSR and the existing Linkerd CNI
chain. The cluster-wide Cilium Helm values stay IPv4-only. Existing application
pods keep their IPv4 addresses; the shared SearXNG pod is recreated to acquire
IPv6. Restarting the one Cilium agent still regenerates its existing
endpoints, so verify their recovery and application connectivity immediately.

## Addressing and ownership

| Purpose | Address |
| --- | --- |
| Eva 4 egress interface | `enp5s0f0np0` |
| Eva 4 global source | `2600:6c4e:187f:18fb::e4:1/64` |
| OPNsense link-local next hop | `fe80::3612:78ff:fe56:100` on that interface |
| Private pod allocation aggregate | `fd6b:6739:b134::/48` |
| Eva 4 private pod allocation | `fd6b:6739:b134:4::/64` |

NixOS owns the interface address, route, forwarding and host firewall. The
`cilium-ipv6-egress-canary` Argo Application owns a minimal Node metadata manifest
containing only `network.cilium.io/ipv6-pod-cidr`; it never declares the Node's
spec or status. Node pruning and deletion are disabled. Kubernetes retains its
existing immutable IPv4 `spec.podCIDRs`. Cilium's documented annotation fallback
supplies the missing IPv6 range, and Cilium may publish other host/health
annotations without Argo declaring them.

The annotation fallback requires `annotate-k8s-node=true`, which is false in the
existing agents. The per-node override enables it on Eva 4 only. A supplemental
ClusterRole allows the existing Cilium ServiceAccount to patch `nodes/status`
only for `eva-4`, matching the upstream annotation update method. The existing
Cilium role already permits list/watch of CEGP and NodeConfig objects. No
operator restart or global Helm change is required for these resources.

The CEGP CRD is vendored unchanged from Cilium `v1.20.4`:
<https://raw.githubusercontent.com/cilium/cilium/v1.20.4/pkg/k8s/apis/cilium.io/client/crds/v2/ciliumegressgatewaypolicies.yaml>.
Kustomize adds Argo ordering and retention annotations. Retaining that API schema
on rollback prevents deletion of unrelated policies. The existing NodeConfig CRD
is reused. `CiliumNodeConfig` is namespaced in `kube-system`; its hostname selector
matches only Eva 4 and all override values are strings.

The root Argo Application reaches the canary through
`cluster/platform/gitops/argocd/apps/kustomization.yaml`. Resource order is CRD,
Node annotation/RBAC, NodeConfig, then the policy. Sync does not restart agents;
Cilium consumes NodeConfig when its pod is next created. Keep the host underlay
ready before syncing this Application, since a later unrelated agent restart
will also consume the configured IPv6 settings.

## Bounded rollout

1. Confirm the stable global address and default route survive NixOS activation;
   test a single IPv6 request bound to `2600:6c4e:187f:18fb::e4:1`.
2. Record Eva 4's Cilium pod name, endpoint count, existing pod health and several
   IPv4 Service/DNS/application checks. Confirm `RestoreState=true`, persistent
   `/var/run/cilium` and bpffs, and absent `clean-cilium-state` and
   `clean-cilium-bpf-state` keys. Preserve the CNI conflist.
3. Sync the canary Application. Verify CRD Established, annotation, scoped RBAC
   and exact NodeConfig selector before restarting anything.
4. Delete only the Cilium pod whose `spec.nodeName` is `eva-4`; leave the DaemonSet,
   operator and application pods running. Wait for that replacement agent to be
   Ready, with every restored endpoint ready and no restore/regeneration errors.
5. Verify the replacement's effective configuration: IPv4 and IPv6 enabled,
   `IPAM=kubernetes`, `RestoreState=true`, `AnnotateK8sNode=true`, the expected
   IPv6 allocation/native-routing range and global node address, and egress
   gateway/BPF masquerading enabled. Recheck the recorded IPv4 paths and existing
   application pods before creating the probe.
6. Run the optional nonmeshed probe once:

   ```sh
   kubectl apply -f cluster/platform/base/networking/cilium/ipv6-egress-canary/probe/job.yaml
   kubectl -n kube-system wait --for=condition=complete --timeout=90s job/cilium-ipv6-egress-eva-4-probe
   kubectl -n kube-system logs job/cilium-ipv6-egress-eva-4-probe
   ```

   The Job has no API token, allows no retry, expires after ten minutes and sends
   one IPv4 API Service request and one IPv6 source observation request. It waits
   briefly for CEGP propagation. Check its two Pod IPs and the Cilium egress map
   as well: ordinary node masquerading can produce the same observed source, so
   the echo result alone does not prove that CEGP matched.

The policy selects only pods in `kube-system` bearing
`homelab.rcrumana.xyz/ipv6-egress-canary=eva-4` and running on Eva 4. It applies to
IPv6 destinations only, excluding the public LAN `/64`, ULA, link-local and
multicast ranges. It does not capture GPT Researcher, browser workers,
storage/database workloads or ordinary IPv4 requests. Production workload opt-in
is enabled by `production/kagent-search-egress-policy.yaml`. Install that policy
before recreating the opted-in search pod. It requires namespace
`agent-research`, `app=kagent-search`, `homelab.rcrumana.xyz/ipv6-egress=eva-4`,
and Eva 4 placement; it does not match GPT Researcher itself. The existing IPv4
Service remains unchanged. SearXNG's native HTTP client uses Happy Eyeballs with
IPv4 fallback; DuckDuckGo's configured endpoints currently lack IPv6. Its egress
network policy permits public IPv6 HTTP(S), excluding the home LAN. Native
SearXNG metrics are enabled for engine success, latency and error comparisons.

## Rollback

First remove SearXNG's IPv6 label, hostname pin and IPv6 egress permission from
desired configuration. Remove both egress policies and the NodeConfig from desired
resources, sync that change, and verify their absence. Keep the Node annotation
and supplemental RBAC in place during this first rollback stage. Restart only Eva 4's Cilium agent to restore its
inherited IPv4-only configuration; check original endpoint and application
health again. Recreate SearXNG after disabling IPv6 to restore IPv4-only addressing.
Delete the optional probe Job. After the agent is healthy with IPv6 disabled, remove `node-addressing.yaml`
from the Kustomization and sync. Its `Prune=false,Delete=false` protection keeps
the existing Node alive. Then remove only the fallback annotation explicitly:

```sh
kubectl annotate node eva-4 network.cilium.io/ipv6-pod-cidr-
```

Remove `rbac.yaml` from desired resources and sync only after the restarted
agent no longer writes annotations. Never delete the Node resource. Keep the CRD and host global IPv6 underlay;
they are independent of the Cilium canary. Do not remove IPv4 PodCIDRs, flush
BPF maps or clear Cilium state as a rollback step.

## Operational limits

Cilium 1.20.4 supports IPv6 CEGP and explicit IPv6 egress addresses, while still
requiring the IPv4 underlay. IPv6 BPF masquerading is documented as beta. This is
a controlled use of documented per-node configuration and Kubernetes-IPAM
annotation mechanisms, not a documented full-cluster mixed-family migration.
Existing pods gain no IPv6 address until recreated. Policies provide stable
source addressing, not request-by-request rotation, portable-IP failover or any
guarantee of provider quota. Source IP is one possible dimension of service
limits; bounded concurrency, caching and provider backoff remain necessary.
The ISP prefix's renewal stability is unverified. These static addresses and LAN
exclusions must be updated if OPNsense receives a different LAN prefix.

References:

- <https://docs.cilium.io/en/stable/network/egress-gateway/egress-gateway/>
- <https://docs.cilium.io/en/stable/network/concepts/ipam/kubernetes/>
- <https://docs.cilium.io/en/stable/configuration/per-node-config/>
- <https://docs.cilium.io/en/stable/network/concepts/masquerading/>
- <https://github.com/cilium/cilium/blob/v1.20.4/pkg/k8s/node.go>
- <https://github.com/cilium/cilium/blob/v1.20.4/pkg/nodediscovery/k8s_node_annotate.go>
