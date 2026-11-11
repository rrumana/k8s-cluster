# Workload placement audit

Read-only comparison of live Deployment/StatefulSet/DaemonSet/Job templates,
bound PV constraints and current GitOps source on 2026-11-11.

Beyond the explicitly retained Immich ML, Jellyfin and two vLLM rank placements,
the only application Deployments hard-pinned to named hosts are:

| Deployment | Host | Dependencies | Recommendation |
| --- | --- | --- | --- |
| media/plex | eva-2 | Ceph RBD config and shared CephFS media; no hostPath or GPU request | Replace hostname with storage-plane selector, permitting all four Evas |
| media/arr-stack | eva-3 | eva-3-affine static CephFS alias; hostPath `/var/lib/qbit-temp`; `/dev/net/tun` | Prepare portable CephFS alias preserving 32 KiB readahead and evaluate scratch paths before removing hostname |

The ARR scratch directory currently contains only a `logs` directory (3.2 MB),
but its configuration still permits future host-local scratch use. Merely deleting
the Deployment selector leaves the bound PV's eva-3 affinity in force. A second
retained eva-2 CephFS alias also has node affinity, but is not mounted by the
current ARR Deployment. Both aliases refer to the same shared CephFS root;
node affinity is a scheduling policy here, not physical Ceph data locality.

Other constraints are groups, architecture/OS, replica separation, or storage
daemon identity. Storage-plane selectors permit eva-1 through eva-4. Control-plane
selectors (Vault, CNPG/CSI controllers, Cilium operator, GPU operator and VPA
components) permit eva-1 through eva-3. Authentik has a redundant required storage
node affinity plus storage selector, but no hostname pin. Hostname topology keys
in pod anti-affinity and spread constraints separate replicas; they do not pin
them to named nodes. Rook's OSD/monitor/exporter/crashcollector pins are generated
by its operator for local disks/daemon state and should remain under Rook control.

The owner authorized both changes. Plex now uses the storage-plane selector and
was scheduled on eva-4. ARR was stopped through GitOps before the copy. A temporary
GitOps Job copied and SHA-256 verified all 49 scratch files (3,202,950 bytes) into
`Torrent/.incomplete` on CephFS; the original host copy is preserved. ARR now uses
a new, portable static alias to the same CephFS root, retaining `noatime` and
`rasize=32768`; `/temp` mounts that durable subdirectory. Both old bound aliases
are retained, avoiding deletion or immutable PV/PVC changes. The temporary copy
Job is retired after successful ARR startup. No application hostname pins remain
beyond the explicitly retained GPU placements.

Acceptance: Plex and ARR both became Ready on eva-4. The live ARR mount table
confirmed CephFS for both `/media` and `/temp`, with `noatime,rasize=32768` on
both mounts. The one-time scratch copy Job is removed from desired resources.
