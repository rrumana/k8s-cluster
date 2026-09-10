# Qwen3.8 Flash Next dual-Spark pilot (prepared, not deployed)

This is a deliberately gated replacement workload for the two coupled Spark
GPUs. It does not appear in a cluster kustomization and `render.sh` only writes
YAML to stdout. Do not overlap it with GLM or DeepSeek.

## Immutable inputs and prerequisites

- Recipe: `MiaAI-Lab/Qwen3.8-Flash-Next-Dual-DGX-Sparks` at
  `d2ae28a9bedd6f063ee230d616bb320bd54a8f50`.
- Model: public, ungated `nvidia/Qwen3.8-Flash-Next-NVFP4` at
  `fc694b54fb0174e0913e6adf86691ef85a4ead47`; about 124 GiB on disk. Budget
  at least 150 GiB free on **each** node for the local snapshot. `HF_TOKEN` is
  not required today, but `hf` (Hugging Face CLI) and outbound access are.
- Base runtime, ARM64 manifest:
  `vllm/vllm-openai:qwen38-flash-next@sha256:3b0e188ffceb3d07e09c3cb5215433a0020eacf02d7f882ed3a8bfd15454477e`.
  Build and push the derived image, record its ARM64 digest, and pass that
  digest to `render.sh`. The placeholder prevents an accidental mutable-tag
  rollout.

The derived image bakes in the recipe's required PLE mixed-precision loader,
MXFP8 shape fallback, FP8-block MTP-MoE dispatch, and FP8-QSA KV fixes. The download helper
adds the checkpoint's missing absolute MTP-layer alias to the isolated pilot
copy. Runtime is fully offline and refuses a missing/wrong `.ready` revision.
The launcher also derives the required nested `text_config.ple_embedding_dtype`
FP8 override from the pinned checkpoint's quantization groups. It rejects
missing, ambiguous, or conflicting metadata; the checkpoint is not rewritten.
The loader patch alone is insufficient when NVIDIA omits that text-config key.
Offline coverage: `node --test scripts/ai/pilots/qwen/launch.test.mjs`.

Operator preparation (not authorization to deploy):

```bash
# ARM64 build host; omit --push for a local-only build
./build-image.sh --push

# On spark-1 and spark-2, only after the currently benchmarked server is stopped
./download-model.sh --serving-stopped

# Or download on the head, rsync the pilot directory to the worker without
# .ready, then perform a completely offline local verification on the worker:
./download-model.sh --serving-stopped --verify-only

# Substitute the digest reported by the registry; default stays replicas: 0
./render.sh sha256:<64-hex-derived-image-digest> > /tmp/qwen38-pilot.yaml
kubectl apply --dry-run=server -f /tmp/qwen38-pilot.yaml

# Only after explicit pilot authorization; this is the only replicas: 1 render
./render.sh sha256:<64-hex-derived-image-digest> --activate > /tmp/qwen38-active.yaml
```

The recipe defaults are tightened only where that helps a controlled comparison:
native 262,144 context (no unvalidated YaRN), four sequences, MTP3, TP2+EP, and
GPU utilization 0.80. FP8 KV now matches the current recipe default. Upstream
measured 3,652,200 FP8-KV tokens at utilization 0.835 versus 2,131,159 with
BF16; 0.80 should still cover four full 256K sequences while leaving more
unified-memory room for Kubernetes and background services. Treat that as a
preflight hypothesis and confirm `Available KV cache memory` before load
testing. FP8 KV changes sparse-attention block selection, so compare quality as
well as speed; upstream's small suite found no regression but explicitly warns
that it is not conclusive.

Both stored Deployments default to zero replicas. Pods use the existing `vllm`
service account and `ai-inference` Secret, and the launcher refuses to bind the
Spark LAN address unless `VLLM_API_KEY` is nonempty. The key stays in the
environment rather than command-line arguments. The derived image also applies
a source-locked startup-log redaction fix at build time; the build fails if the
pinned vLLM logging source does not match. Usage reporting is disabled with
`VLLM_NO_USAGE_STATS=1` and `DO_NOT_TRACK=1`.

`--verify-only` never invokes `hf`, checks no WAN prerequisites, and performs no
download. It removes only an existing regular `.ready` containing the pinned
revision, idempotently normalizes the MTP aliases, validates every indexed
safetensors file, and atomically writes `.ready` last. This is intended for a
head-to-worker rsync that explicitly excludes `.ready`; an unexpected marker
revision or non-regular marker fails closed.

## Reasoning controls

The pinned checkpoint template itself accepts exactly `low`, `medium`, and
`xhigh`; `low` is real (it inserts an explicit brief/focused reasoning
instruction), while `medium` inserts no extra instruction and `xhigh` inserts
the careful-validation instruction. The shared benchmark mapping is therefore:

- logical `off` -> `chat_template_kwargs.enable_thinking=false`
- logical `low` -> top-level `reasoning_effort="low"`
- logical `high` -> top-level `reasoning_effort="xhigh"`

Exact request bodies (replace only the prompt):

```json
{"model":"qwen3.8-flash-next","messages":[{"role":"user","content":"PROMPT"}],"max_completion_tokens":2048,"chat_template_kwargs":{"enable_thinking":false}}
{"model":"qwen3.8-flash-next","messages":[{"role":"user","content":"PROMPT"}],"max_completion_tokens":2048,"reasoning_effort":"low","thinking_token_budget":1024}
{"model":"qwen3.8-flash-next","messages":[{"role":"user","content":"PROMPT"}],"max_completion_tokens":4096,"reasoning_effort":"xhigh","thinking_token_budget":3072}
```

Do not send `high`: the template rejects it (depending on frontend version this
may surface as 400 or 500). Do not put `thinking_budget` or
`thinking_token_budget` inside `chat_template_kwargs`; the template has no such
variable and silently ignores it. The supported hard-cap route is the
top-level vLLM `thinking_token_budget`, enforced by the sampler by forcing the
reasoning end token, paired with top-level `max_completion_tokens` as the total
completion ceiling. This image was built after Python-engine budget support and
after Rust-frontend parity merged, but the image labels do not expose its vLLM
commit. Consequently the pilot gate must send the low request above and reject
the runtime if it returns a validation error or produces more than 1,024
reasoning tokens. That is a fail-closed compatibility check, not permission to
silently fall back to `max_completion_tokens` alone.

## Pilot and rollback

After GLM, then DeepSeek, then Qwen benchmark authorization, scale down the
previous coupled pair, verify both GPUs idle, apply both rendered Qwen ranks
together, and test only `http://192.168.1.19:8000`. Rank 1 is headless. Both
ranks use both currently declared rails (`192.168.100.10/.11` and
`192.168.101.10/.11`) and dynamically resolve their RoCE-v2 GID indexes.

Rollback is symmetric: delete/scale down both `qwen38-pilot-rank-*`
Deployments, confirm both containers have terminated, then restore the prior
pair at its already-pinned image/model revisions. Model and image artifacts are
kept, so rollback does not require a download. Do not delete the prior model or
change host networking as part of this pilot.

Upstream warning: dropping host page cache can improve cold startup on unified
memory, but this pilot does not do it and does not authorize that host-wide
mutation.

The first draft of this pilot used BF16 KV because it is the lower-risk quality
baseline: upstream warns FP8 can perturb sparse-attention block selection, and
the requested four 256K sequences fit the measured BF16 pool. It was changed to
FP8 here so the pilot actually compares the current recipe's fast/default path
and retains substantially more context/concurrency headroom. Keep BF16 as the
quality A/B control, not as the recipe-comparison configuration.
