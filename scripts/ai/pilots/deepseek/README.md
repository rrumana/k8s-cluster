# DeepSeek V4 Flash Vision experimental pilot (prepare only)

This directory stages a two-Spark TP=2 pilot; it is deliberately disconnected
from the cluster's Argo/Kustomize tree and both Deployments have `replicas: 0`.
It does not select DeepSeek as the final model or authorize a cutover.

Pins:

- Recipe: MiaAI-Lab `f3d76450e075d5f89698aed2e865655f0b7eeb1c`
- Model: `deepseek-ai/DeepSeek-V4-Flash-Vision-Exp` at
  `86f746b36186f0e567729a5c06a8c918caba82a9`
- Base image: Anemll `0.1.1` at
  `sha256:a83948492cf13df455170fb42885f5ef4db54fefe0feff0f841ecbff464ac9d8`

The derived image retains the pinned recipe's `LICENSE` under
`/opt/dspark-pilot/source-notices/`. Dependencies and model weights retain
their own license terms.

The base image does not natively contain the complete Vision-Exp integration.
The derived image copies the pinned recipe's source-exact patches. At container
start, the fail-closed entrypoint installs the model's pinned encoder, the
native image tower/aligner integration, and the recipe's default correctness
patches before execing vLLM. Recreating the container restores the immutable
image, making these runtime edits reversible.

The initial profile is intentionally below upstream defaults: 256K context,
four sequences, 8K batch, four images, and 0.78 GPU utilization. Each pod has a
110 GiB memory limit, but unified GPU allocations are not guaranteed to map
one-for-one to cgroup accounting. Require healthy live `MemAvailable` on both
hosts during cold boot and load; do not infer host reserve from that limit.

Reasoning accepts request-level `chat_template_kwargs` and defaults to `low`.
`DEFAULT_THINKING` supports `off`, `low`, `high`, or `max`. The upstream
`thinking_token_budget` patch is experimental and default-off, so that request
field returns HTTP 400 unless both ranks are deliberately changed to
`DSPARK_ENABLE_THINKING_BUDGET=1` and recreated. The pinned patch keeps counters
on GPU and has an unbudgeted CPU-only fast path, but its upstream coverage is
11 static/CPU tests rather than a broad live-GPU qualification. It source-locks
five vLLM files and fails closed on drift. Use only for the bounded budget A/B;
omitting the request field never installs a default budget.

Operator sequence (not performed by preparation):

1. Run `download-model.sh` on the head for a new isolated destination.
   Alternatively copy that directory to the worker over the private fabric,
   explicitly excluding `.ready`, then run `download-model.sh --verify-only`
   on the worker. Verify-only makes no Hugging Face or WAN call, validates all
   local shards and the pinned encoder, and writes its own marker only after
   validation. `--serving-stopped` is required when replacing an existing
   `.ready` snapshot and can be combined with `--verify-only`. `HF_TOKEN`, if
   needed for the head download, must be supplied only in the environment and
   is never printed.
2. Build on ARM64 with `build.sh`; use `--push` only after inspection.
3. Replace `REPLACE_WITH_BUILT_IMAGE_DIGEST` in both manifests with the pushed
   image digest. Never deploy a tag-only image.
4. Render with `kubectl kustomize scripts/ai/pilots/deepseek`. Confirm both
   ranks remain at zero until the current GLM service is stopped and rollback
   criteria are agreed.
5. To pilot, scale both ranks to one as one coupled operation. Roll back by
   scaling both back to zero; no existing AI manifests are modified.

Only rank 0 serves HTTP at `192.168.1.19:8000`. Vision accepts image content on
user messages only; the official checkpoint contains no video encoder.

After a successful cold boot, `smoke-thinking.sh` exercises thinking off, low,
and high. With the server budget gate enabled, add `--budgets` to exercise hard
caps of 512 and 2048 tokens. These are functional/timing probes, not quality
scores; preserve the JSON output with the image/model pins and inspect
`finish_reason`, visible content, completion count, and host memory together.
