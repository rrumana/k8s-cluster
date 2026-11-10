# RGW network stability: operating baseline and investigation

The owner approved Experiment 1 (combined fixes, no storage source cap) as the operating baseline on 2026-11-09/10. Promotion is being verified; this document will contain the final rollout result and consolidated findings. Do not interpret it as proof that every residual failure is resolved.

## Active policy

- Retain Hypermind pod networking, fq default-class TCP pacing, safe queue reconciliation/native ARM tooling, and the existing health-gated RX2048/TX512 policy on Eva1–4.
- `cluster/platform/base/networking/egress-qos/lan-tcp-policy.py` reconciles eligible OSD data and RGW/HAProxy LAN user-process TCP sockets to CUBIC. The dedicated `lan-tcp-policy` DaemonSet is managed by the existing egress-qos Argo application. Host TCP defaults, kernel-owned CephFS/RBD sockets, and public WAN sockets are not changed. LAN client scope includes the node LAN192.168.1.0/24 and pod network10.44.0.0/16. The tested workstation case is generalized to other LAN clients.
- The controller is persistent, stateless, and reconciles after process/socket replacement every0.5s. There is no experiment expiry, per-socket history, host journal, or source-rate class. Brief BBR windows on newly created sockets remain as in the experiment. Privileged host-PID access is required for safe pidfd-based socket access; the controller has no Kubernetes API token or writable host mounts.
- A declared CNPG additional primary Service, `databases/pg-platform-authentik-rw` at10.45.0.32, tracks the current platform primary. Native Authentik `global.hostAliases` maps only `pg-platform-rw.databases.svc.cluster.local` to this Service in server/worker Pods. It does not pin a database Pod IP.
- Original NIC offloads, MTU, coalescing, channels, and PAUSE-off settings remain. Existing WAN seed shaping remains; no Ceph/OSD/RGW source cap is deployed. The workstation RX2048 setting remains the user-applied runtime setting; workstation boot configuration is outside cluster GitOps.
- Authentik's chart/image version and one-second proxy connect timeout remain unchanged. Its automatic Argo sync stays disabled. Only its server/worker Deployments are selectively synced for native host aliases, avoiding migration hooks.

## Rollback

Pre-promotion main is40418189d0dcfd0d413d2b913a10814881308a9b.

1. Change `POLICY_CC` in the lan-tcp-policy DaemonSet to `bbr`, push through GitOps, and verify its read-only `--audit` reports BBR for eligible sockets. Then remove the policy DaemonSet, generated ConfigMap, and Kustomization entries. Deleting the controller alone intentionally leaves existing sockets' chosen algorithm until they close.
2. Remove Authentik hostAliases, selectively sync server/worker Deployments from the new Git revision, and verify they resolve the normal Service10.45.35.190. Only then remove the CNPG additional Service block; the operator deletes the extra Service. Preserve the existing primary Service.
3. Prior approved Hypermind/fq/RX-ring repairs predate this promotion and remain separate. Do not restore fq_codel as the default leaf: that reintroduces the demonstrated pacing handoff defect.

No mutating kubectl commands are permitted. Configuration and rollback use GitOps. Diagnostic requests, socket audits, and health reads are read-only.
