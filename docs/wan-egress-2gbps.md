# Bulk egress QoS for a 2 Gbit/s WAN

This policy is managed through GitOps by the `egress-qos` Argo CD application.

## Change

The `kube-system/egress-qos` DaemonSet raises the ARR stack's bulk egress
ceiling from 950 to 1,950 Mbit/s for a 2 Gbit/s WAN while preserving the
existing absolute bandwidth allowances:

| Setting | Previous 1 Gbit/s WAN | 2 Gbit/s WAN |
| --- | --- | --- |
| `BULK_RATE`, configured HTB base rate | 700 Mbit/s | 1,700 Mbit/s |
| `BULK_CEIL`, maximum including borrowing | 950 Mbit/s | 1,950 Mbit/s |
| Nominal WAN capacity minus bulk base | 300 Mbit/s | 300 Mbit/s |
| Nominal WAN capacity minus bulk ceiling | 50 Mbit/s | 50 Mbit/s |
| Borrowing above the bulk base | 250 Mbit/s | 250 Mbit/s |
| `LINK_CEIL`, physical node link | `auto` | `auto` |
| Bulk burst / ceiling burst | 64 KiB | 64 KiB |
| HTB quantum | 15,140 bytes | 15,140 bytes |
| Leaf queuing | FQ-CoDel | FQ-CoDel |

Bulk traffic can borrow from its 1,700 Mbit/s base up to 1,950 Mbit/s when the
parent has capacity. The borrowing window stays at 250 Mbit/s. The nominal
allowances for other traffic stay at 300 Mbit/s before borrowing and 50 Mbit/s
at the bulk ceiling; the percentages are intentionally not preserved. The
effective bulk cap is 1.95 Gbit/s on the nominal 2 Gbit/s WAN.

Both the DaemonSet environment and script defaults change together. The pod
configuration annotation advances from version 6 to 7. The script is mounted
using `subPath` and initializes `tc` on startup, so the rollout is necessary
for the updated configuration to take effect.

## Scope and borrowing

Keep the existing HTB hierarchy, priorities, quantum, FQ-CoDel leaves, pod
selector (`traffic-tier=bulk-seed`), fwmark classifier, and outer WireGuard
UDP/51820 classifier. The ARR pod already has the bulk label. No ARR image,
VPN, torrent preference, storage, or application configuration changes are
needed.

`LINK_CEIL=auto` and the default class retain the node NIC's negotiated rate.
For example, `eva-3` keeps its 10 Gbit/s default class for ordinary LAN and Ceph
traffic. Setting that root class to 2 Gbit/s would also throttle LAN traffic.

This is a per-node bulk policy, not an aggregate 2 Gbit/s limit shared by all
eight nodes or all WAN users. Ordinary cluster egress has no separate 1 Gbit/s
cap in this hierarchy. The configured bulk base is not a reservation enforced
at the shared WAN bottleneck. A router-level shared WAN scheduler would be a
separate design change; this configuration preserves the current mechanism.

## Observations before rollout on 2026-11-04

- The application was synced to revision
  `1a318d9da94d1c2dcb9b8eb3146dad3c58090ba4`; all eight QoS pods were ready.
- ARR runs on `eva-3`; its `enp5s0f1np1` link reports 10,000 Mbit/s.
- Its previous class `1:20` was `rate 700Mbit ceil 950Mbit`, with nonzero borrowing
  counters. Classes `1:1` and `1:10` are 10 Gbit/s.
- qBittorrent reports unlimited active upload and download rates and remains
  bound to `tun0`.
- OPNsense's live API identifies `ix0` as WAN and reports a 10 Gbit/s link;
  LAN `ix1` also reports 10 Gbit/s. The former `igb0` fallback is unassigned.
- OPNsense reports no traffic-shaper pipes or queues.

The router's reported SFP-side link speed does not verify the modem-side copper
negotiation or ISP provisioning. This policy assumes that **upload** supports
2 Gbit/s; a 2 Gbit/s download plan alone does not establish that.
No saturation tests or firewall changes were made while preparing this change.

## Validation completed

- `kubectl kustomize cluster/platform/base/networking/egress-qos` succeeds.
- Rendered resources pass Kubernetes server-side strict validation with
  `kubectl apply --dry-run=server --validate=strict -f -`.
- The extracted `setup.sh` passes `bash -n`.
- Offline execution of the existing reconciliation functions with a mocked
  `tc` command produces exactly the previous commands with only the bulk
  rate/ceiling replaced, for both 2.5 Gbit/s and 10 Gbit/s node links. This
  checks preservation of the default class, WireGuard classifier, fwmark
  classifier, and borrowing hierarchy without modifying a live qdisc.
- `git diff --check` succeeds.

## Rollout and rollback

Merge through the normal GitOps workflow. Argo CD's automated synchronization
updates the ConfigMap and rolls the `egress-qos` DaemonSet. Do not apply these
manifests directly to the cluster. ARR containers do not need a rollout,
though QoS pods briefly rebuild
the node qdisc during their restart.

After synchronization:

1. Verify all eight QoS pods return to Ready.
2. On the ARR node, inspect `tc -s class show dev enp5s0f1np1`: class `1:20`
   should report `rate 1700Mbit ceil 1950Mbit`, and classes `1:1` and `1:10`
   should still report 10 Gbit/s. Verify both classifiers still target `1:20`.
3. During a controlled transfer with enough willing peers and a VPN endpoint
   that can sustain the rate, check throughput and latency under contention.
   The new ceiling is a permitted maximum, not a promise of torrent throughput.
4. Confirm ordinary LAN/Ceph traffic retains its prior link-rate behavior.

To roll back, revert this configuration change on `main` and allow Argo CD to sync
and roll the QoS pods again. That restores the 700/950 Mbit/s bulk settings
and the previous configuration annotation.
