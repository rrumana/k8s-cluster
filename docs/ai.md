# AI services

OpenWebUI at `chat.rcrumana.xyz` and Kagent at `agents.rcrumana.xyz` share
`DeepSeek-V4.1-Flash-1017` through the LiteLLM gateway. Model serving runs as one
two-rank TensorFold process across `spark-1` and `spark-2`; both machines are
required. The gateway and OpenWebUI each have two replicas on separate Evas.

| Component | Configuration | Persistent state |
| --- | --- | --- |
| DeepSeek serving | [TensorFold](../cluster/apps/ai/tensorfold/) | Host-local `/var/lib/ai/models/deepseek41` on both Sparks |
| Shared model gateway | [LiteLLM](../cluster/apps/ai/llm-gateway/) | Credentials in Vault; no gateway database or response cache |
| Chat and attachments | [OpenWebUI](../cluster/apps/ai/openwebui/) | `pg-ai`, Valkey Sentinel, Qdrant, and the shared CephFS application PVC |
| Agents and workspaces | [Kagent and Substrate](../cluster/apps/ai/kagent/) | Separate `kagent` database in `pg-ai`, object storage, and workspace snapshots |
| Public research and documents | [Research tools](../cluster/apps/ai/kagent/research/) and [document parser](../cluster/apps/ai/kagent/document-parser/) | Public fetch caches are ephemeral; task evidence belongs in workspaces |
| Agent memory embeddings | [Embedding service](../cluster/apps/ai/kagent/embeddings/) | Pinned BGE model supplied by an immutable image; memory stored in PostgreSQL |

## Serving and request limits

The Spark ranks use pinned ARM64 images, host networking, NVIDIA runtime, and
both CX7 RoCE interfaces. Rank zero serves the authenticated API on
`192.168.1.19:8888`; clients use the `tensorfold-deepseek41` Service through the
gateway. The startup barrier checks matching settings before either rank loads.
The supervisor verifies local preparation receipts and rank-weight sizes, requires
112 GiB available before loading, and stops inference on sustained low host memory.
Host model files are mounted read-only; preserve the shared model directory.

The serving settings provide a 1,048,576-token context, a shared 4,227,072-token
pool, and up to sixteen streams. Context includes prompt and generated tokens;
reserving a large output allowance reduces simultaneous prompt capacity.
Change paired settings and `PAIR_GENERATION` together through GitOps.

The gateway supplies high effort, 131,072 total generated tokens and a
32,768-token thinking budget by default. Smaller explicit requests receive
smaller budgets; thinking must leave answer room. Kagent's standard model profile
uses 65,536 total tokens and 16,384 thinking tokens. Its extended profile allows
131,072 and 32,768 respectively. These are limits per model call.

OpenWebUI also accounts for usage across tool continuations within one reply.
Its defaults are 131,072 generated tokens, 32,768 reasoning tokens, twelve tool
rounds and 900 seconds of work. Exhausted budgets or missing usage trigger a final
synthesis with tools and thinking disabled; a failed synthesis produces a limit
notice. The time guard runs between steps and does not interrupt an in-flight
request. The pinned-source middleware overlay fails its SHA-256 check when an
upstream image change requires review. Keep its tests with the overlay.

## Identity and data

Authentik provides OpenWebUI OIDC login; application and administrator groups are
configured in `openwebui/config.env`. PostgreSQL owns saved UI and OAuth settings;
Git defaults must not overwrite them on restarts. A separate bounded Alembic hook
owns schema migration. Review the migration guard before changing the UI image.
OpenWebUI attaches extracted document text directly; its Qdrant configuration does
not enable an external embedding/reranking pipeline.

Kagent's confidential OIDC client admits the owner's stable Authentik identity.
OAuth2 Proxy validates tokens; NetworkPolicy and an exact RPC allowlist protect
the backend. Keep the controller behind that boundary. Agents reach the model
through the authenticated `kagent-model` proxy. Agent memory uses the local
768-dimensional BGE service; it is independent of OpenWebUI retrieval settings.
Memory retention and its janitor are declared in `kagent/memory-policy/`.

Research tools bound public fetches, cache size and provider concurrency, reject
private-network destinations, and return source coverage and structured failures.
The document parser is an isolated service for PDF extraction. Deep research
runtime code, source revisions, local patches and build hashes live in
`kagent/images/research-runtime/`; keep those with its Nix image recipes.

External Secrets projects existing Vault credentials into each namespace. Keep
credential values outside Git and command output. Database, object-store and
application-data recovery belong with their respective storage services.
The OpenWebUI VolSync source is explicitly paused; it is not a working backup.

## Maintenance and validation

Argo application definitions live in
[`cluster/platform/gitops/argocd/apps/`](../cluster/platform/gitops/argocd/apps/).
The [inference Application](../cluster/platform/gitops/argocd/apps/ai-inference-app.yaml)
retains its existing `vllm` identity for resource ownership and now sources only
TensorFold. Shared credential names are also stable contracts used by the active
gateway and agents.
Persistent changes go through this repository. Inspect deployments, events and
Argo sync status before changing serving settings; the two Spark ranks form one
service, so a failed rank can explain unavailable inference despite a healthy
gateway process. Gateway HTTP probes check the proxy; the serving monitor checks
the backend separately.

[DeepSeek build and input tools](../scripts/ai/deepseek41/) retain the pinned
recipe/model/kernel-kit identities in `pins.json`. The ARM64 build helper accepts
a separate recipe checkout at the recorded revision. Download tools require
Python with `huggingface_hub`; preparation uses `/opt/tensorfold/tools/inputs`
from the serving image. They operate on `/data/deepseek41`; mount the host's
`/var/lib/ai/models` at `/data`. Prepare and verify both hosts while serving is stopped.
Generated downloads, receipts, logs and build workspaces belong outside Git.
Third-party terms are retained beside the serving source and inside its image.

Useful offline checks, after installing `scripts/tests/requirements-ai.txt`:

```sh
python3 -m unittest discover -s scripts/tests -p test_ai_serving.py
python3 -m unittest discover -s cluster/apps/ai/tensorfold -p 'test_*.py'
python3 scripts/ai/tests/test-pair-barrier.py
python3 -m unittest discover -s cluster/apps/ai/llm-gateway -p 'test_*.py'
python3 -m unittest discover -s cluster/apps/ai/openwebui -p 'test_*.py'
python3 -m unittest discover -s scripts/ai/deepseek41 -p 'test_*.py'
kubectl kustomize cluster/apps/ai/tensorfold >/dev/null
kubectl kustomize cluster/apps/ai/openwebui >/dev/null
kubectl kustomize cluster/platform/gitops/argocd/apps >/dev/null
```

The Kagent research, document-parser, model-proxy, embedding and cluster-tools
directories also carry focused tests. For the UI's actual patched orchestrator,
run the synthetic integration check in a separate container process:

```sh
kubectl -n ai exec -i deployment/openwebui -c openwebui -- python - \
  < scripts/ai/checks/webui-budget-integration.py
```

That check uses synthetic model/tool responses and does not save chats or invoke
real tools. Its output is transient test evidence.
