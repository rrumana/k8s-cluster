# AI host scripts

These scripts are deliberately bounded operational helpers; none runs a build,
download, benchmark, deployment, or network change unless an operator invokes
the relevant script.

- `build-mia-glm53.sh` builds from the pinned [Mia EXL3/DFlash runtime](https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks/tree/1caea9a10b26ae93b88d08e82d1e7abb0dc45a42),
  source `1caea9a10b26ae93b88d08e82d1e7abb0dc45a42`, for the intended
  `exl3-1caea9a` image. Current staging receipts and the image digest are in
  [`../../docs/ai-redesign.md`](../../docs/ai-redesign.md). It runs only when an
  operator invokes it and pushes only with `--push`; it does not authorize a
  public cutover.
- `download-models.sh` downloads the exact model revisions into
  `/var/lib/ai/models`. It requires `--serving-stopped`, defaults to GLM target and draft roles, with `--role` for a limited
  host role. It reads `HF_TOKEN` only from its environment, validates JSON and
  safetensors headers/indexed shards, then atomically writes `.ready` with the
  revision. Deployments should require that exact marker.
- `preflight-ai.sh` is read-only. Run it on both `spark-1` (`192.168.1.19`) and
  `spark-2` (`192.168.1.20`), optionally adding each RoCE interface and a
  manifest directory to render.
- `smoke-ai-endpoints.sh` accepts one or more local `kubectl port-forward`
  base URLs and checks `/health` and `/v1/models`. Its `--exercise` mode uses
  a GLM URL for deterministic arithmetic; it reads
  `VLLM_API_KEY` only from the environment. GLM binds its Spark LAN address, so
  use an SSH loopback forward (`ssh -N -L127.0.0.1:18000:192.168.1.19:8000
  rcrumana@192.168.1.19`) rather than `kubectl port-forward`.

The Qwen3.8 comparison pilot and Qwen3 embedding/reranking utilities were
retired on 2026-09-11. Their implementations remain in Git history; model
files and benchmark receipts were retained. OpenWebUI now bypasses embedding
and retrieval rather than calling the retired endpoints.

For a coordinated GLM recovery, change `PAIR_GENERATION` identically in both
rank manifests and reconcile the pair. Restarting the two Deployments
independently with the same generation can let a new rank pass the startup
barrier with the old peer just before that peer is replaced. The replacement
then waits for a barrier the surviving rank has already left. Startup probe
connection refusals alone are expected while weights/graphs load; verify both
ranks have logged entry into the engine, not just one loading tensors while
the other remains at the pairing barrier.

The derived image retains the pinned Mia source's `LICENSE` and `LICENSE.MIT`
under `/opt/glm53/source-notices/`. Upstream dependencies and model weights
retain their own licensing terms; the wrapper does not relicense them.

Current limits, measured receipts, and remaining capacity gates are maintained
in [`../../docs/ai-redesign.md`](../../docs/ai-redesign.md); SparkDash protocol
details are in [`../../docs/ai-sparkdash.md`](../../docs/ai-sparkdash.md).
