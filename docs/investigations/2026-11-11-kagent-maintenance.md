# Kubernetes 1.37.2 and kagent maintenance result

All six nodes are upgraded to **Kubernetes 1.37.2**, Ready and uncordoned. The
community Linkerd edge-26.11.1 passed the six-host compatibility and identity
checks. kagent 1.0.0/Substrate 1.0.0 are live at **https://agents.rcrumana.xyz** behind
owner-only Authentik. The owner confirmed login/chat and useful paper research.
The steady fleet is assistant, researcher and SRE, with bounded read-only tools
and qualified local memory. Permanent changes were committed to authoritative
Gitea repositories and reconciled by Argo.

The owner authorized a twelve-hour window from approximately 03:05 UTC to 15:05 UTC
on 2026-11-11 (19:05 PST Nov 10 to 07:05 PST Nov 11), allowing interruptions and SSH node
upgrades/reboots. Temporary kubectl maintenance was permitted and reverted.
No reboot was needed: the Eva kernel 7.3.1, Spark kernel 7.0.0-1025-nvidia, containerd
and NVIDIA driver were preserved. Both Sparks retain three GPU sharing slots and
held kubeadm/kubelet/kubectl 1.37.2-1.1 packages. Node source commit 48f74b0 is pushed.

## Upgrade and storage evidence

Baseline was 1.36.6, etcd 3.6.16, Ceph HEALTH_OK with 409 active+clean PGs and 15 OSDs,
and all five CNPG clusters at three ready instances. The three control planes
were upgraded before any 1.37 kubelet. Every direct API passed three consecutive
readyz/authenticated-node checks. etcd is 3.7.0-0 and CoreDNS remains 1.14.6.
Only certificates.k8s.io/v1beta1=true was added for the pinned Substrate client;
the GA API remains available. kube-proxy remains absent with Cilium replacement.

Normal PDBs were honored. Disk-bound OSD/mon/MDS Pods remained running during
kubelet-only maintenance. CNPG failovers settled to three instances before each
next host. Stalled old local API mirror-Pod work during local etcd replacement
was released by gracefully stopping that old API container over SSH, with other
APIs healthy. Startup Node-authorizer warmup settled before advancement; no
credential/RBAC bypass was used.

Plex and ARR hostname pins were removed as separately recorded in
[the placement audit](2026-11-11-workload-placement-audit.md). ARR's host-local
scratch was inspected and 49 files/3,202,950 bytes were copied and hash-verified
before migration to shared CephFS. Its noatime/rasize 32768 tuning is preserved;
original source data and retained static PV aliases were not deleted.

## Runtime, security and recovery

Gateway API v1.5.1 adoption retained current stored versions and passed existing
resource schema/server validation. Six-node Linkerd fixtures passed allowed
mTLS, wrong-SA/plaintext/forged-identity denial and admission/proxy/viz checks.
Linkerd uses the existing service-mesh namespace for both control plane and CNI.

All Eva atelets, Substrate controllers/IdP/router/egress and two native workers
are Ready. Private mirrored images and sandbox assets are digest/hash pinned.
Sandbox state was suspended on eva-3 and restored onto eva-4 with exact sentinel
bytes intact. The temporary worker exclusion was reverted. Sessions pin their
compiled revision; new chats adopt credential/tool changes.

The public UI passed TLS, PKCE, owner policy and forged/missing identity checks.
Definition-management RPCs and /mcp remain blocked. Controller management RBAC is
disabled, and the read-only SRE service cannot read Secrets/ConfigMaps, logs,
exec, proxy nodes, create tokens or mutate resources. The SRE produced a live
incident report from cluster/storage tools. Public research uses our own MCP
service and SearXNG; private/metadata/LAN access failed both application and
network checks. Source-reader navigation truncation was corrected. Public search
rate limits and stale sources remain visible limitations.

Native GLM conversations and multi-turn state passed. Live cancellation rejected
another user, persisted CANCELED, and accepted the owner cancel in 0.13 seconds.
Two actual model streams occupied the two-slot limit, a third request got 429,
and disconnection released capacity for a successful response in 2.646 seconds.
This does not establish foreground/background scheduling or OpenWebUI latency SLOs.

Local offline BGE embeddings return 768-dimensional vectors with expected semantic
similarity. Native save/new-conversation recall passed; another agent and owner
could not retrieve the fact. Upstream expiry semantics were corrected for the
owner's 30-day lifetime using isolated-tested database policies and bounded cleanup.
Live runtime SQL, authenticated memory List and native lookup excluded a stored
expired sentinel, and cleanup removed it. Session history remains until deletion.
TEI initially logged the dedicated inference key during startup; the key was
rotated through a CAS-protected GitOps Job, old values were rejected, and TEI now
has no credential. The shared model master was not exposed by that issue.

Pre-upgrade etcd native restore passed. Native Vault snapshot SHA256 manifests
passed. Independent kagent PostgreSQL restores passed twice: initially the SRE
transcript/events, then vector memory/transcripts with source owners, ACLs,
policies and exact data hashes. Restore fixtures had no network or service-account
token, used memory-backed scratch, and roles were NOLOGIN stand-ins.

Metrics are scraped by existing Prometheus with verified internal TLS and
service-account authorization. Missing, malformed and unprivileged callers get
no metric data; malformed TokenReview failures currently return 500 upstream.
Platform availability and memory-cleanup alerts use verified existing metrics.

## Completion and deferred work

Test Sessions/Sandboxes, test agents, bootstrap/root inputs, owner-credential
projections and qualification Applications were removed through the approved
operational/GitOps paths. Only the three steady agents remain. Spark staging
files were removed. Temporary independent PC recovery copies are removed after
verification; pre-existing owner recovery material and dirty original checkouts
are preserved. Public receipts are in [2026-11-11-kagent/](2026-11-11-kagent/).

Gmail, Calendar and Nextcloud are disabled by the owner's choice; preparation is
in [account setup](../kagent-account-setup.md). No personal messages, external
writes, schedules or autonomous incident dispatch were enabled. Foreground/
background admission and the seven-day soak remain gates for unattended work.
Standing backups stay paused pending the owner's independent backup destination.
See [operations](../kagent-operations.md) for retention, migrations and stop/recovery.

Final health and scratch cleanup receipts passed at 05:45–05:48 UTC. About
439 MB of encrypted recovery scratch, the temporary encryption identity, registry
authentication, sudo input and loopback proxies/tunnels were removed. The stopped
23 GB lab VM and its generated SSH key were removed as well. The authoritative source is Gitea main; work was performed in
/tmp/kagent-rollout-20261110 to preserve the owner's dirty original checkout.
