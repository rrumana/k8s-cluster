# Disposable 1.37 / kagent 1.0.0 fixtures

Run only inside the guarded `linkerd137-lab` VM. Every mutation must name the
lab kubeconfig and context explicitly. Never copy production kubeconfigs,
provider keys, Vault tokens, or registry passwords into this environment.

`kind.yaml` enables only the beta certificate API compatibility endpoint needed
by the tagged Substrate 1.0.0 clients, alongside Kubernetes 1.37's GA API.
Install Cilium 1.20.4 using the actual fresh control-plane Docker IP, then use
the pinned kagent 1.0.0 installer with synthetic OpenAI credentials and
`providers.openAI.config.baseUrl=http://llm-stub.kagent.svc.cluster.local:8000/v1`.
Disable bundled kagent-tools. WorkerPool replicas/resources must be explicitly
bounded. `llm-stub.py` never forwards a request; create its ConfigMap from the
file, apply `llm-stub.yaml`, then apply `agent.yaml`.

Two additional setup requirements came from running the fixtures:

- Set `config.sandboxes.guestImage` to the published 1.0.0 digest
  `ghcr.io/kagent-dev/kagent/sandbox-guest@sha256:354825706868fc4d39300fe7795f4fa04d1eb53c3c93fb5b65b5da76f8222db7`.
- The kind/Docker bridge resolver refused external DNS queries. A lab-only
  CoreDNS forwarder override to reachable public resolvers restored them.
  Mirror both enabled gVisor asset versions to the synthetic S3 service before
  Actor creation; preserve original SHA256 hashes. The runtime index warms
  every enabled version, so mirroring only its default version is insufficient.

With these prerequisites, the native Harness streamed `LAB_OK`; a standalone
gVisor sandbox ran a shell command and preserved a file across S3 checkpoint,
suspend and resume. This did not force a different worker or test production
identity, GLM, external PostgreSQL TLS, or physical host compatibility.

`upgrade-rehearsal.sh` is a separate, explicitly guarded three-control-plane plus
one-worker kind test. It expects a fresh `kagent-upgrade` cluster at 1.36.6 with
etcd 3.6.16-0, and the extracted 1.37.2 kubeadm/kubelet binaries under `/root/lab`.
It exercises the explicit etcd 3.7.0-0 pin and certificate beta API setting, keeps
all old kubelets until every API server advances, then drains and advances one
kubelet at a time. The first run exposed a fixture race: Ready can remain true
while the Node object still reports the previous kubelet version. The retained
script now waits for the new reported version before checking it. Temporary
kind API-server authorization failures during restart must settle before moving
on; do not translate a local fixture retry into permission to ignore production
API/RBAC failures.

These files document the minimal exercised fixtures, not a complete installer or
production runbook. See the dated handoff and JSON receipts for actual coverage
and unfinished gates. The upstream public docs and immutable chart packages
remain the source for the full release installation sequence.
