# AI redesign: OpenWebUI + two-Spark vLLM

Status (2026-09-10): foundation commit `19ab97b` is pushed and live: the pg-ai
role/database, ESO prerequisites, and Valkey AI are healthy. An internal-only
OpenWebUI Application/root registration is pushed in `3602ebb` for staged startup;
it includes no Authentik, ingress, LiteLLM/gateway, or retirement change. Public
LibreChat remains unchanged. Full model downloads and the derived-image build are
running; vLLM remains unregistered until its gates pass. Migration, Qdrant
initialization, and three-control-node readiness are still tests, not completed
outcomes; no cluster-specific inference benchmark is claimed complete.

Latest live check: OpenWebUI's secrets are Ready and its 50Gi RWX PVC is Bound.
Its initial hooks have not executed: the Harbor proxy transfer of a 1.25GB
image layer ended with an unexpected EOF on one pull and Kubernetes is retrying.
Harbor is still filling its cache. Do not interpret this as a passed migration,
Qdrant initialization, or HA test; recheck the hooks after image pulls complete.
If their 30-minute deadline expires first, retry the Argo sync after resolving
the image transfer. Public LibreChat and the existing inference remain running.

The remaining cutover is staged on `ai/openwebui-mia-exl3`, not watched `main`.
Do not merge it yet: first finish/publish the runtime image, pin its digest,
verify model readiness, and separately register/qualify the vLLM Application.
This branch removes the old inference and chat manifests and changes identity
and public routing; merging it is not an inert preview.

## Placement and data ownership

| Component | Placement | State |
| --- | --- | --- |
| OpenWebUI v0.11.3 | 3 control nodes, 3 replicas, required anti-affinity, PDB minAvailable 2 | Internal-only staged startup: migration, Qdrant init, and three-node readiness pending; no public routing/auth change |
| LiteLLM | 2 control nodes | Existing master key and `llm-gateway:4000`; one GLM route; no redundant prompt cache |
| GLM-5.3-Flash EXL3 + DFlash | rank 0 spark-1, rank 1 spark-2 | Full pinned target checkpoint on each local NVMe, plus DFlash and Qwen assets; one TP2 engine after gates pass |
| Qwen3-Embedding-0.6B | spark-1 | Local pinned weights; OpenAI embeddings API, 1024 dimensions |
| Qwen3-Reranker-0.6B | spark-2 | Local pinned weights; vLLM classification adapter and `/rerank` API |
| Valkey AI | 3 control nodes, Sentinel quorum 2 | Dedicated password-protected tier; Ceph RBD AOF and Sentinel state |
| Qdrant | Existing storage-node cluster | Namespaced OpenWebUI collections, replication 2, on-disk vectors/payload indexes |
| Logs / metrics | Existing logging and monitoring tiers | JSON stdout to Fluent Bit/OpenSearch; vLLM/Valkey ServiceMonitors and availability alerts |

No MongoDB, Meilisearch, LibreChat RAG API, llama.cpp, llama-swap, or Ceph model
cache is needed by the new stack. LiteLLM's Application remains named
`llama-backend` temporarily to preserve Argo ownership; its path is now
`cluster/apps/ai/llm-gateway`. Its legacy selector label is intentional because
Deployment selectors are immutable.

## GLM implementation and limits

The [pinned Mia EXL3/DFlash runtime](https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks/tree/1caea9a10b26ae93b88d08e82d1e7abb0dc45a42)
is the build basis, not the former LimeChain/NVFP4 profile. Build with
`scripts/ai/build-mia-glm53.sh`; the intended derived image tag is
`exl3-1caea9a`, with its registry digest still pending. The runtime uses EXL3
target weights and DFlash7 speculative decoding: target TP2, draft TP2, and
automatic draft KV sizing. FP8 KV cache, prefix caching, and CUDA graphs are
enabled. Adaptive scheduling, dense-FP8 alternatives, and abliteration are
experimental and remain off.

The [DFlash2 model card](https://huggingface.co/incoai/GLM-5.3-Flash-DFlash2#license)
specifies CC BY-NC-ND 4.0 for research/evaluation. This is a hobby pilot, not a
commercial-use authorization. Review its terms before changing that use case;
the target weights and runtime dependencies retain their separate licenses.

The initial 131,072-token geometry is **UNVALIDATED**. It uses GPU-memory
utilization `0.82` with automatic KV sizing (no explicit KV-token cap), at most
four sequences, and 7,168 batched tokens. `skip-mm-profiling=true` is required
because upstream's maximum-size multimodal dummy allocation OOMs. Vision is
limited to two images and zero video; a memory test is required before relaxing
either limit. These are gate candidates, not a capacity promise.

Mia's published results are external reference material only: code-shaped decode
is about 63 tok/s, while prose is about 18–27 tok/s. They are workload-specific,
not interchangeable, and are **not** measurements of this cluster. The local
[SparkDash audit and bounded protocol](ai-sparkdash.md) defines the separate
1/4-concurrency, prefill/decode, and first-observed/warm measurement process.

Per host, plan for approximately 164 GiB for the complete target checkpoint,
plus DFlash, Qwen, image layers, and compiler caches; TP2 does not halve host
downloads. Model revision pins and `.ready` markers must match before serving
starts. GPU time-slicing is **not** GPU-memory isolation: unified-memory/cgroup
high-water marks, image encoding, prefill, and concurrent RAG must be measured
before fixing workload limits or sharing the remaining GPU claim with Immich ML
or Jellyfin. No model download, pip install, or network-fetched patch runs
during pod startup.

The provisional per-Spark requests are 100Gi/12 CPU for GLM and 3Gi/1 CPU for
one Qwen server, with respective memory limits of 110Gi and 6Gi. GPU fractions
are 0.82 and 0.04. A cgroup limit can OOM-kill a process; it does not instruct
vLLM to shrink its loaded weights or KV allocation. These values require live
peak-memory qualification before increasing concurrency or adding GPU tenants.

### Fabric and failure behavior

| Rail | HCA / interface | spark-1 | spark-2 |
| --- | --- | --- | --- |
| Primary | `rocep1s0f1` / `enp1s0f1np1` | 192.168.100.10 | 192.168.100.11 |
| Secondary | `roceP2p1s0f1` / `enP2p1s0f1np1` | 192.168.101.10 | 192.168.101.11 |

The launcher selects both HCAs by exact name, checks their IPv4 RoCEv2 GIDs,
and requires consistent GID indexes. Both hosts currently expose the expected
addresses at index 3. Empty sysfs GID slots can return EINVAL and are skipped.
NCCL data transport is forced to IB; bootstrap sockets use the primary private
interface and port 25053. The API binds to spark-1's LAN address, port 8000;
only rank 0 is selected by the ClusterIP service. The
[NCCL environment reference](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html)
documents exact HCA selection and rail-preserving `NCCL_CROSS_NIC=0`.

There is no claim yet that NCCL saturates both links. Compare dual-rail against
single-rail operation by removing `FABRIC_SECONDARY_HCA` and
`FABRIC_SECONDARY_IP` from **both** ranks in a test revision. Verify NCCL logs
show IB, not Socket fallback, and inspect both interface counters. Do not enable
NIC merging or force collectives/channel counts without measurements.

The ranks form one coupled service, not two HA inference replicas. Loss of either
host interrupts generation. Both Deployments use Recreate, so image/launcher
changes must roll both ranks together. Worker health follows the head endpoint;
failed workers/processes are restarted by Kubernetes. Allow long cold starts,
and explicitly test recovery when each rank is killed independently. If an
individual restart hangs, restart the pair as a unit; do not promise transparent
request resumption. Maintenance of either Spark is an inference outage.

The initial RDMA containers are privileged and host-networked. They do not use
host PID/IPC or mount the host root, but this remains a significant trust
exception. Standard NetworkPolicy does not isolate them. Before production,
review host firewall/Cilium host-policy coverage for LAN port 8000, private
distributed-process sockets, and RDMA traffic; do not expose any of these
through public ingress. Narrow device access with a qualified RDMA device-plugin
configuration after the pilot. The API has a generated bearer key; RAG pods
add ordinary namespace/pod network restrictions.

## OpenWebUI, identity, and RAG

OpenWebUI uses one worker per pod, a common session key, bounded PostgreSQL
pools (5 + 5 overflow per synchronous/asynchronous pool), and a dedicated role
limited to 80 connections. A single Sync-hook job waits for the database and
runs Alembic before application replicas start. Replicas have migrations
disabled. Future schema upgrades still require backup/compatibility review;
a PDB does not make arbitrary schema changes safe during a rolling update.

The application and WebSocket managers use Sentinel discovery with distinct
Valkey logical databases. Valkey data connections are authenticated; Sentinel
connections are intentionally unauthenticated behind NetworkPolicy because
the pinned OpenWebUI Sentinel client has no separate Sentinel-auth setting.
Sentinel state survives pod replacement. AOF and replication improve recovery,
but asynchronous replication can still lose recent coordination state.
Redis is not a durable job engine guaranteeing recovery of in-flight generations
or ingestion jobs. Browser reconnect/retry behavior must be tested.

The [pinned OpenWebUI source](https://github.com/open-webui/open-webui/tree/v0.11.3/backend/open_webui)
supports websocket-only transport, shared Redis coordination, external embedding
and reranker APIs, Qdrant, and OAuth. `/ready` checks application startup, Postgres,
and Redis; liveness deliberately checks only the process. No local SQLite or
Chroma deployment is used. TLS certificates for pg-ai and Qdrant are copied
through a named-secret-only ESO Kubernetes store; certificate verification stays
enabled. Pod restarts are required after environment-secret rotation and may be
needed after CA rotation; change the declarative pod revision when rotating.

Authentik owns the OpenWebUI provider/client with callback
`https://chat.rcrumana.xyz/oauth/oidc/callback`. Password login/public signups are
disabled; OAuth signups are allowed through provider policy. `platform-admins`
maps to admin, `app-openwebui` maps to user. **First login must be a platform
administrator, before anyone is added to app-openwebui:** upstream always makes
the first account admin. The new group starts empty; legacy app-librechat
memberships are preserved but do not grant access to the new application.
The Authentik pods explicitly require the refreshed OIDC secret key before
starting. Retiring the old Authentik application does not migrate existing
sessions; expect to sign in again.

RAG uses Qwen query instructions, 1024-dimensional cosine vectors, 1,000-character
chunks with 150 overlap, 20 retrieved candidates and five reranked results.
The [vLLM classification documentation](https://docs.vllm.ai/en/stable/models/pooling_models/classify/)
describes the original Qwen reranker conversion; the custom chat template is
necessary, not merely a model name swap. A separate Sync job initializes five
OpenWebUI collection namespaces and tenant/hash/file indexes before HA writers
start; it rejects incompatible existing vector dimensions without deleting data.
The application currently uses the existing Qdrant write key. A collection-scoped
JWT is a future hardening step, not a claim of current least-privilege access.

**FTS gap:** stock OpenWebUI's Qdrant adapter does not provide native server-side
hybrid keyword ranking. Durable documents/vectors are in the shared cluster,
but BM25 ranking runs transiently in OpenWebUI pods. Chat search uses the
Postgres-backed application path, not a new OpenSearch FTS index. Meeting a strict
requirement for all lexical ranking in OpenSearch/Qdrant requires a custom RAG
adapter or pipeline. No unsupported environment variables or fake OpenSearch
integration have been added. Benchmark corpus growth before increasing the
6Gi OpenWebUI limit; large hybrid retrievals can be memory-intensive.

Logging uses the existing collection pipeline. OpenWebUI defaults to WARNING
because its external-reranker implementation logs query text at INFO; vLLM
request logging is disabled. This reduces accidental content retention but is
not a guarantee that arbitrary future errors/extensions never log user data.

## Staged rollout and retirement

1. Review the custom runtime provenance and third-party notices. On a Spark,
   build with `scripts/ai/build-mia-glm53.sh`; publish only with explicit
   `--push`. The `exl3-1caea9a` image digest is a rollout gate and must be
   recorded in **both** rank manifests before registration.
   Verify the shared Harbor robot can pull from `apps-private` on both nodes.
   The RAG base image is separately digest-pinned and excludes the GLM overlay.
2. Create `/var/lib/ai/models` with suitable ownership on both hosts, then use
   `scripts/ai/download-models.sh --serving-stopped`. This is an explicit operator
   assertion: do not update weights underneath running inference processes.
   `HF_TOKEN`, if needed, stays in the environment. Run host preflight on both
   nodes. No reboots or Realtek driver changes are part of this redesign.
3. The prerequisite foundation is applied: ESO values/CA access, the pg-ai
   role/database, Valkey AI, and ingress admission support are live and healthy.
   This did not change public chat routing. Existing gateway, Qdrant, and Harbor
   credentials are reused; generator PushSecrets use IfNotExists/None so
   reconciliation does not rotate established keys.
4. Stage and test the internal OpenWebUI application while models download:
   verify migration, Qdrant initialization, and three-control-node readiness.
   Do not change Authentik, ingress, LiteLLM/gateway, retirement, or public
   LibreChat in this step.
5. Deploy and qualify vLLM/RAG before changing public chat routing. Pause the
   affected Argo child applications or split the cutover into ordered commits;
   root Application waves alone do not prove cross-application dependencies are
   healthy. The full local changeset assumes prerequisites are ready before it
   is merged. Never push the placeholder custom-image tag as an unattended
   all-at-once production rollout.
6. Sync Authentik and verify discovery/provider policy; then OpenWebUI's two
   initialization jobs and its three pods. Switch LiteLLM and public ingress.
   Sign in as a platform administrator, verify RAG and HA behavior, then admit
   regular users. The `chat.rcrumana.xyz` hostname and certificate remain unchanged.
7. Sync the legacy `librechat` Application to the empty retirement Kustomization
   with `allowEmpty: true`, letting Argo prune its owned workloads/PVCs. The
   retained `llama-backend` Application prunes old llama workloads while adopting
   the new gateway path. Do not delete these Application objects first: without
   cleanup finalizers, that would orphan the old workloads.
8. The old model cache intentionally had `Prune=false,Delete=false` and its PV
   uses Retain. Removing manifests alone **does not delete its bytes**. After
   confirming no remaining pod mounts it, separately retire the exact claim
   `ai/llama-models-cache-bulk`, PV
   `pvc-ca7fd713-8d74-49bb-b420-1a8b9ee4f80a`, and Ceph subvolume
   `csi-vol-9470b1de-3507-4006-bafa-57ec63726084`. Validate their live bindings
   before deletion. No cleanup command has been executed by this change. Keep
   the empty LibreChat Application until its prune is confirmed, then remove it
   from the root catalog in a follow-up.

Old LibreChat data is intentionally not migrated, per the owner's instruction.
Live resources/data have not been deleted while preparing these files. Source
manifests remain recoverable from Git history; deleting PVCs with Delete reclaim
at cutover is not equivalent to a reversible source change.

The new appdata VolSync source uses CephFS snapshots and the existing AI Restic
credentials. **The repository's global backup pause remains in force, and pg-ai
object-store backups remain disabled.** These manifests do not solve that existing
backup gap. Ceph/Postgres replication is not a substitute for tested backups.

## Validation and acceptance gates

### Active host preparation (2026-09-10)

Downloads run as the unprivileged `rcrumana` user in the system-level transient
`ai-model-download.service` on both Sparks. The pinned full image build runs in
`ai-mia-build.service` on spark-1. They survive SSH disconnects, but are not
boot-enabled services and do not automatically deploy or publish anything.
Inspect them with:

```sh
ssh rcrumana@192.168.1.19 'systemctl status ai-model-download ai-mia-build --no-pager'
ssh rcrumana@192.168.1.20 'systemctl status ai-model-download --no-pager'
ssh rcrumana@192.168.1.19 'journalctl -u ai-mia-build -n 40 --no-pager'
ssh rcrumana@192.168.1.20 'journalctl -u ai-model-download -n 20 --no-pager'
```

The build inputs are `/var/lib/ai/source/k8s-build` on spark-1; the downloader
and its pinned Hugging Face CLI v1.31.0 environment are under `/var/lib/ai/tools`
on both hosts. Completed downloads must pass the `.ready` checks before rollout.
Completed builds still need publication and manifest digest pinning. No registry
administrator credentials were installed on either Spark.

### Offline and live checks

Offline checks:

```sh
python -m pip install -r scripts/tests/requirements-ai.txt
python -m unittest discover -s scripts/tests -p test_ai_redesign.py -v
bash scripts/ai/tests/test-download-models.sh
python3 scripts/ai/tests/test-smoke-ai-inference.py
python3 scripts/ai/tests/test-sparkdash-bench.py
node scripts/check-renovate-coverage.mjs
git diff --check
```

Affected Kustomizations and Valkey's exact chart have been rendered and submitted
to Kubernetes server-side dry-run admission. Unit tests cover placement, secrets,
retirement, model locks, GID selection, launch flags, Qdrant schema safety, fake
downloads, and local mock API calls. These checks do not validate CUDA kernels,
actual OAuth login, PostgreSQL migrations against this image, WebSocket failover,
or live RAG quality.

The ingress-admission foundation is applied and permits the transition names;
the public chat route remains unchanged. The internal OpenWebUI Application can
start without making it public; it does not alter auth, ingress, gateway, or
retirement behavior.

Before calling this production-ready:

- Cold-start both ranks twice; record image/model revisions and startup memory.
  Confirm IB transport and both rail counters. No OOM, swap storm, or GPU Xid.
- Use `scripts/ai/smoke-ai-endpoints.sh --exercise` with local port-forwards and
  the generated inference key. Test actual chat, 1024-dimensional embedding, and
  relevant-over-irrelevant reranking, not just `/health`.
- Exercise streaming reasoning, tool calls through LiteLLM, cancellation, and
  two-image input. Verify reasoning is separated from final answer text.
- In OpenWebUI, upload on one replica, retrieve on another, check source citations,
  test independent-user access isolation and concurrent first ingestion. Ensure
  Qdrant collections have two replicas and correct tenant indexes.
- Drain one control node, fail over Valkey and pg-ai, and test browser reconnects.
  After a Valkey full restart, verify the previously promoted primary is recovered.
- Benchmark 1/4 concurrent chats, 8K/32K/64K prompts, then repeat with embedding
  and reranking load. Record TTFT, per-stream and aggregate decode throughput,
  prefill rate, KV occupancy, host MemAvailable and cgroup memory.events.
- Compare one/two fabric rails and MTP enabled/disabled in controlled profiles.
  Increase context/concurrency only after measuring room for peak activation
  memory. Add Immich ML/Jellyfin last and repeat the latency/OOM tests.

Rollback is a reviewed Git revert plus Argo reconciliation. Reverting manifests
cannot recover old deleted PVC contents or downgrade a migrated database schema;
take a real backup before future OpenWebUI version upgrades.
