# Kubernetes 1.37.2 and kagent maintenance

The owner opened a new twelve-hour window on 2026-11-11 at approximately 03:05 UTC
(2026-11-10 19:05 PST), with service interruptions and SSH node upgrades/reboots
authorized. Use **15:05 UTC / 07:05 PST** as the conservative cutoff and reserve
recovery time. Temporary kubectl maintenance actions, including cordon/drain,
are now explicitly permitted and must be undone. Permanent desired-state changes
remain in the authoritative repositories and GitOps.

Baseline: all six nodes Ready at 1.36.6; every Argo Application Synced/Healthy;
Ceph HEALTH_OK, 409 active+clean PGs, 15/15 OSDs up/in, no remapping; all three
etcd members healthy at 3.6.16; all five CNPG clusters have three ready instances.
Storage maintenance and retirement are recorded in the existing storage runbook.

The reviewed target is Kubernetes 1.37.2, etcd 3.7.0-0, and the existing CoreDNS
1.14.6 pin. Enable only certificates.k8s.io/v1beta1=true for Substrate's pinned
clients, alongside the default GA API. The shared kube-system GitOps Application
now owns the kubeadm desired ClusterConfiguration. This changes the configuration
used for explicit SSH/kubeadm upgrades; it does not restart a control plane itself.
Stage/upgrade the three API servers before activating any 1.37 kubelet. Verify
readyz and an authenticated node GET on each direct API server before advancing,
including after kubelet restarts; do not ignore an unresolved authorization error.

Candidate NixOS profiles preserve the running 7.3.1 kernel and existing containerd
configuration. The node source is the reviewed cluster-node Kubernetes overlay;
source changes are committed before profiles are activated. Temporary independent
etcd/Vault/config copies are encrypted on this workstation, outside Ceph, and will
be removed after verified completion. Pre-existing recovery material stays intact.

Implementation and acceptance results will be appended as phases complete.

Pre-upgrade recovery verification completed: a native etcd 3.6.16 snapshot
(revision 189406909, 5,010 keys, approximately 211 MB) was encrypted on the PC;
`etcdutl` 3.6.16 successfully restored it into an isolated temporary local
directory, which was then removed. Vault's native Raft snapshot checksum list
was verified, and its three voting members showed one leader. Encrypted Vault
recovery metadata and all four Eva Kubernetes/CNI/kubelet configuration archives
were also created. The Vault active Service returned a standby redirect because
of a stale active label, so the snapshot used a loopback-only tunnel directly to
the verified Raft leader; no Vault configuration or membership was changed.
