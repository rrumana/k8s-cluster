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

No placement changes were made by the audit itself. Owner's cleanup preference
is pending separately from the Kubernetes upgrade.
