# GLM compact-cache pilot

User target: **at least 2,000,000 shared context tokens**, with a 512K or 1M
per-agent maximum. A startup capacity estimate alone is not acceptance.

Selected candidate K: **9.5 GiB KV/rank, FP32 recurrent state, 1,000,000
per request, six sequences, adaptive-small target graphs**, with the mounted
`throughput-mixed-v1` prefill policy, legacy writer and pinned transplant enabled.
Image `compact-ab1102a-4` is pinned below. High reasoning stays the default.
See [measured results and outstanding qualification](../../../../docs/ai-glm-compact.md).

Final result: 2,041,858 concurrent input tokens, 60.425 s four-way decode
overlap, zero preemptions/OOM/restarts, minimum MemAvailable 6.0/9.1 GiB.
Strict shared quality is **not passed**: 3/4 exact initial answers; the 990K
request retrieved correctly but summed 1110 instead of 1114. Keep the failed
receipt, not just the successful capacity figures. Short high-reasoning
JSON was 15/16 exact (one formatting failure); vision and direct/gateway tools
passed. Temporary builder/cache, observer and benchmark gateway tunnel are
removed. The user excluded media coexistence proof; no media workloads moved.

Current follow-up adds **legacy CUDA writer rounding in compact storage**:
`GLM_FP8_WRITER=legacy`, image `compact-ab1102a-3`, ARM64 digest
`sha256:981504e3203b7212e118b64649860dea17cbaa065f82f45206bdaf09c73caad3`.
Build only this small derived layer with `build-writer-compat.sh` inside the
helper after copying this directory to `/work/operator`. The GPU helper test
passed all 12 exact-byte / graph-replay checks; full-model diagnostic achieved
9/12 exact JSON, with all four model-choice final calculations correct. Remaining
placement/formatting errors mean it is not fully qualified.
The native writer remains an explicit rollback option in the same image.

Candidate K restores the pinned control's transplant with `ABLIT=1`, while
retaining J's other settings. Image `compact-ab1102a-4`, ARM64 digest
`sha256:eddf8c8d8b835eeaeae9e3005f6a6e9e787a1e65f9c30d7954c6e0eac94c107f`.
`build-transplant.sh` builds a small derived layer using the pinned Mia checkout;
its unchanged load hooks and license are baked into the image. The launcher
hash-validates existing donor artifacts and rejects unsupported modes/ranges.
Runtime edited-layer verification and the matched short benchmark completed;
the final shared result and caveat are above. No new model download was needed.

The **target-only correctness diagnostic** (`GLM_SPECULATION=off`, target graphs
off, compact replay off and draft graphs off) also retained correctness failures
at about 13 tok/s. H was restored: it demonstrated 2.042M shared residency
but failed arithmetic checks at low/high reasoning. The diagnostic rules out
the speculative path as the sole cause. Do not describe H as fully qualified.

`release_model_cache.py` is an operator-invoked, dry-run-by-default helper for
clean page cache belonging only to regular `/model/*.safetensors` files. After
the model is fully loaded and inference is idle, inspect its dry run before
passing `--execute` through `kubectl exec -i ... -- python3 -`. It never changes
model data. The first live experiment freed 9.929 GiB of clean cache on Spark 1
and allowed a previously failing second CUDA process to start. This is not an
automatic hook or permission to clear all host caches; see the linked results.
The initial profile and earlier diagnostics below are historical steps, not
instructions to replace the current manifests with their smaller configuration.

Initial profile: stock EXL3 target, compact FP8 NoPE MLA/indexer, target TP2/DCP2,
MXFP8 DFlash2 TP2 (draft DCP1), adaptive 2/4/7 verification, drafter-only C1–C6
graphs, eager target, compact KDA replay, decode-first scheduling, 16 ms spin.
Start with fixed 8 GiB KV/rank, 1,000,000 per-request cap, six sequences and a
7,168-token batch. Adjust explicit cache bytes using measured pool/headroom.
Do not automatically adopt upstream's 0.87 GPU memory utilization.

Pins:

- Recipe `coolbho3k/GLM-5.3-Flash-NVFP4-DFlash2-2x-DGX-Spark`
  `ab1102a8fd2c8a7102bdbfcda0f1402e37504073`.
- Initial ARM64 runtime (retained for comparison)
  `harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-ab1102a-1`
  `sha256:b8af0fdc7aeb46815e0cca981b8d0005f707b7efda9bcb4f2d8b62a63114d9d1`.
- Base `ghcr.io/tonyd2wild/vllm-glm53-flash`
  `sha256:4def0ef644cb2e9814136dcffd5e385e21bc594f48f3b292234051904abe85a6`.
- SparkInfer `3a437ab5168060e4d625f05e1625c04089f1ba37`, recipe's pinned patch.
- ExLlamaV3 `c5d9c657966ffeeaa9353f0cc899f18629da4a13`.
- Existing EXL3 target `25a44fdbf16862a46b7cc9921142c6c81350af2f`.
- MXFP8 draft `local-inference-lab/GLM-5.3-Flash-DFlash2-MXFP8`
  `610aa967a92bfeb97e3d848dcb8693553e8b6a55`.
  Its 1,284,719,240-byte tensor file is SHA256
  `c033e03d47c7d5608596c8fc4e9336a1fe086eb781c08fe031be2bdea1614e58`.

`download-draft.py` stages only the new snapshot on each Spark, verifies pinned
size/hash, and writes a readiness marker last. It never modifies the BF16 draft.

`builder-job.yaml` is an **operator-only**, temporary Docker-socket helper, not
an Argo resource. The socket grants host-equivalent authority. BuildKit itself
is limited to 6 GiB / four CPU equivalents and two compiler workers while old
inference stays available. `build.sh` clones pinned source and builds/pushes the
base and derived images. Registry credentials are a read-only secret mount and
must never be logged. Delete the helper after finishing, and explicitly remove
only its named `glm-compact-build` BuildKit builder when no build is running.

The derived image bakes adaptive/spin/dense-constructor hooks, scheduler and
chat template. **Dense FP8 remains off initially**; hooks alone do not quantize
weights. `GLM_TARGET_GRAPHS=c1` selects a separately measurable graph candidate.
No network/package/source changes occur at serving startup. Abliteration is
off for the initial stock-target quality baseline. This does not remove donor
artifacts or change the previous serving image.

Current image `compact-ab1102a-2` adds a fail-closed
`GLM53_KDA_STATE_DTYPE=float16|float32` selector (default float16, unchanged
upstream behavior). ARM64 digest:
`sha256:e75cd96bf901748118c48f09a1e009da96f27299178cc53591c960b3fe77f0ea`.
The selector passed CPU import tests for both dtypes and an invalid value.
`adaptive-replay-probe.py` then compared compact/native recurrent output and
committed state across query lengths 8,3,5,8,3,5; all differences were exactly
zero in **both FP16 and FP32**. These probes ran during model loading, not
timed inference. They do not establish full-serving or general model quality.

`GLM_TARGET_GRAPHS=adaptive-small` captures all C1 adaptive verification
lengths, plus one rounded C2/K=2 shape; actual startup captured four target
graphs instead of one. The independently captured drafter still covers C1–C6.

The optional stable-name `vllm-glm-tuning` ConfigMap mounts its policy as a
directory at `/tuning`, never `subPath`. This lets the upstream scheduler
reload GitOps policy changes without reloading weights. Keep boot-time
`GLM53_ADAPTIVE_K=ema` so all graph shapes are available. To compare fixed K=7,
set JSON `mode` to `off`, commit/push, wait for projected-file propagation,
then run an excluded warmup until the scheduler logs its reload. Do not change
policy while benchmark requests are active. Restore `mode: ema` the same way.

Build-time CPU tests passed. While the old model remained loaded, the FP8
writer matched its PyTorch reference and all six MXFP8 linear shapes matched
eager output exactly under graph replay. Initial probes also encountered CUDA
allocation failures (including the recurrent-state test before arithmetic);
there were no serving-pod restarts or probe cgroup OOM events. With the old pair
stopped, recurrent-state equivalence passed exactly across both tested steps
(all six output/state max-absolute differences zero). Probe pods were removed
before activating the compact pilot.

Acceptance ladder:

1. Local launcher/benchmark tests and upstream image self-tests.
2. Digest-pinned paired GitOps rollout; healthy API, no OOM/restarts, actual KV
   pool sufficient for at least 2M plus output/block rounding.
3. Same eight-question low-reasoning C1/C4 corpus, repeated promising profiles;
   report native output volume and wall time, not decode speed alone.
4. `context-quality.mjs`: revision retrieval/arithmetic across the context at
   32K, then long lengths. Exact JSON required, reasoning remains enabled.
5. `shared-capacity.mjs`: four distinct ~510K prompts are primed one by one,
   each passing the quality question. A warm C4 phase then forces 512 output
   tokens to keep contexts active. Require >=2M native prompt tokens, a
   positive common interval after all four first tokens and before any finish,
   and no KV preemptions. Forced-length output is **not** an accuracy result.
6. Vision/tool smoke, a paired restart, and memory/PSI/swap observations. No
   claim of Jellyfin/Immich coexistence until those actual loads are piloted.

For simultaneous near-1M and shared-capacity qualification, use
`SHARED_CONTEXT_TARGETS=32000,510000,510000,990000` and
`SHARED_HOLD_TOKENS=2048` with `shared-capacity.mjs`. This keeps four independent
contexts totaling about 2.042M native input tokens, while also testing the
larger per-agent cap. The longer forced-output phase gives all four requests
time to finish any uncached prompt suffix and overlap in decode. It is a
residency stress test, **not** a verbosity, throughput, or accuracy score.

The first mixed test exposed admission starvation with the baked-in interactive
policy (256–384-token packets at intervals of two to six steps, depending on
decoder/prefill counts): one decoder finished before all long prefills completed.
The 512-token / four-step CLI values were fallback settings, not the selected
policy. The follow-up uses an aggregate 7,168-token mixed packet
every step, within the unchanged global batch ceiling. `GLM_ADAPTIVE_PREFILL_CONFIG`
points to the GitOps-mounted `/tuning/prefill.json`; verify the live process path,
projected file and admission behavior before timing a policy change. Its INFO
logger may be filtered by the container logging configuration. This favors long-agent admission over smooth
decode latency while cold large prompts coexist. It does not change speculative
verification's independent `adaptive-k.json` policy.

The first attempt to select that mounted policy retained a duplicate env entry
pointing to the baked-in interactive profile. Check **live** `printenv
GLM_ADAPTIVE_PREFILL_CONFIG`, not merely the mounted JSON. `test_launch.py`
now checks manifest env uniqueness. Run `mixed-admission.mjs` (two cold 4K/64K
requests) as a cheap behavioral gate before the large residency test. Its pass
is not a capacity claim. `SHARED_PRIMING=cold SHARED_HOLD_TOKENS=4096` skips
sequential priming in the full test, but retains all four initial-answer checks,
>=2M native input requirement, common decode overlap and zero preemptions.

Keep the previous image/models and GitOps history available. Never run two
target TP pairs at once, and do not increase cache until hosts OOM. Possible
future candidates include broader target graph coverage, dense FP8 and/or NVFP4
target weights; each needs new memory, speed and quality measurements.
