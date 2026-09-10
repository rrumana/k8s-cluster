# AI host scripts

These scripts are deliberately bounded operational helpers; none runs a build,
download, benchmark, deployment, or network change unless an operator invokes
the relevant script.

- `build-mia-glm53.sh` builds from the pinned [Mia EXL3/DFlash runtime](https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks/tree/1caea9a10b26ae93b88d08e82d1e7abb0dc45a42),
  source `1caea9a10b26ae93b88d08e82d1e7abb0dc45a42`, for the intended
  `exl3-1caea9a` image. Its resulting registry digest is pending and is required
  before vLLM registration. It runs only when an operator invokes it and pushes
  only with `--push`; it does not authorize an OpenWebUI/vLLM rollout.
- `download-models.sh` downloads the exact model revisions into
  `/var/lib/ai/models`. It requires `--serving-stopped`, defaults to all roles, with `--role` for a limited
  host role. It reads `HF_TOKEN` only from its environment, validates JSON and
  safetensors headers/indexed shards, then atomically writes `.ready` with the
  revision. Deployments should require that exact marker.
- `preflight-ai.sh` is read-only. Run it on both `spark-1` (`192.168.1.19`) and
  `spark-2` (`192.168.1.20`), optionally adding each RoCE interface and a
  manifest directory to render.
- `smoke-ai-endpoints.sh` accepts one or more local `kubectl port-forward`
  base URLs and checks `/health` and `/v1/models`. Its `--exercise` mode uses
  three local URLs for deterministic arithmetic, a 1024-dimension embedding,
  and relevant-over-irrelevant reranking; it reads `VLLM_API_KEY` only from
  the environment.

The derived image retains the pinned Mia source's `LICENSE` and `LICENSE.MIT`
under `/opt/glm53/source-notices/`. Upstream dependencies and model weights
retain their own licensing terms; the wrapper does not relicense them.

The runtime's initial 131,072-token geometry is unvalidated: `0.82` GPU-memory
utilization with automatic KV sizing/no explicit cap, four sequences, 7,168
batched tokens, FP8 KV, prefix cache and CUDA graphs, with DFlash7 draft TP2.
MM profiling is skipped because its upstream maximum-size dummy OOMs; two images
and no video are a memory-test gate. Adaptive scheduling, dense FP8, and
abliteration remain off. Published Mia results (about 63 tok/s code versus
18–27 tok/s prose) are upstream workload-specific references, not cluster
benchmark results; see [`../../docs/ai-sparkdash.md`](../../docs/ai-sparkdash.md).
