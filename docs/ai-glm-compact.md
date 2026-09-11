# GLM compact-cache experiments (2026-09-11 UTC)

Goal: maximize useful speed with **at least 2 million shared tokens** and a
512K or 1M per-agent cap. The user clarified that this is aggregate capacity,
not a two-million-token single request. Preserve model quality and headroom
for future Jellyfin/Immich-ML. Those companion workloads are not yet relocated.

## Control

Existing Mia adaptive/transplant configuration: 500K per-request ceiling,
523,041 logical pool tokens, 11.5 GiB KV/rank. Image
`sha256:1e9621dbb02f946eff88d9ef5247dc0cdd5fe653f280b4a8e3833d92e8a5328c`.
Old manifests and image remain available through `6253133` and Git history.

A new low-effort baseline ran 01:12:59–01:17:53 UTC, after builds/probes stopped.
Same fixed eight-task corpus, two repetitions each at C1/C4, temperature zero,
4096 output cap. All 16 JSON checks passed, no outputs truncated. Prose still
requires review; this is not an intelligence leaderboard.

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,153 | 82.872 s | 2,159 | 59.586 s |
| 2 | 2,267 | 90.102 s | 2,162 | 55.596 s |

C1 reasoning/final-answer retokenized counts were 236/1901 and 420/1831.
Native totals include delimiters and are not identical to those channel sums.
Do not credit shorter output as a pure decode-throughput improvement.

Baseline receipts: [benchmark directory](benchmarks/2026-09-11/glm-compact/).
The new distributed revision-retrieval fixture also passed at 32,000 input
tokens on this control. That quality-only check overlapped image preparation;
its timing is not used as a speed comparison.

## Compact eager candidate (aggregate residency not yet qualified)

[Pinned pilot/build details](../scripts/ai/pilots/glm-compact/README.md).
EXL3 target unchanged on disk; abliteration off for stock-target comparison.
Compact FP8 cache/indexer, TP2/DCP2, MXFP8 draft, compact KDA replay, adaptive
verification and decode-first scheduling. Start with **8 GiB KV per rank**,
one-million-token per-request maximum, six sequences, drafter-only graphs.
Dense FP8 is off; selective C1 target graphs and dense FP8 are separate candidates.

The image built and passed upstream static tests; registry ARM64 digest is
`sha256:b8af0fdc7aeb46815e0cca981b8d0005f707b7efda9bcb4f2d8b62a63114d9d1`.
The cache writer matched its PyTorch reference, and all six MXFP8 drafter
linear geometries matched eager outputs exactly during CUDA graph replay.
With the old target still loaded, initial probes hit CUDA allocation errors,
including recurrent replay before arithmetic. No serving pod restarted and
the probe's cgroup reported zero OOM/max events. The pair was stopped through
GitOps in `430615c` for an isolated recurrent-state test, not declared a pass.

With the old pair fully stopped, the GLM recurrent-state test passed exactly:
all six reported output/state max-absolute differences were **0.0** across
two steps, accepted lengths `[1,5]` then `[8,3]`. This confirms the isolated
kernel/replay path, not full-model quality. Temporary GPU probe pods were
removed before starting the compact pair.

Acceptance requires measured pool size, repeated matched timing/volume/answer
checks, long-context quality, four simultaneously active ~510K contexts with
no KV preemptions, and post-load vision/tool checks. Cached results must be
distinguished from cold prefill. Keep unsuccessful attempts in the record.

The first compact boot reported **2,275,167 shared logical tokens**, 1,000,000
per request, and 8 GiB KV/rank. Model loading reported 81.56 GiB/rank.
Drafter graphs captured successfully (0.09 GiB reported on the head), adaptive
verification enabled, and both pods became ready without restarts. The 32,000
token revision-retrieval fixture passed exactly with low reasoning enabled.
The first request compiled new kernels; its 26.32 s is not a warmed benchmark.

Matched corpus results, still low reasoning, 4096 output cap, two repeats:

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,286 | 109.789 s | 2,197 | 49.651 s |
| 2 | 2,258 | 88.504 s | 2,125 | 41.673 s |

The first repeat includes first-use compilation for additional shapes; keep it
in the record but do not compare it as fully warmed steady-state performance.
All 16 JSON checks passed, no truncations or serving restarts. Prose review
found incorrect arithmetic on the model-choice question in **two of four**
conditions (C1 repeat 2: 200+20+30=260; C4 repeat 1: =230). The old control got
that calculation right in all four conditions. Some prose exceeded requested
lengths or added unsupported incident details. These are real answer failures,
not captured by the JSON score, and the small sample does not establish their
cause or a general precision-related accuracy delta. Target weights also differ
from the old abliterated control because this pilot starts without transplant.

During the defined short-corpus observation interval, minimum OS MemAvailable
was 10.35 GiB on Spark 1 and 11.54 GiB on Spark 2. No swap-out occurred; swap-in
was 18.68/1.38 MiB, with memory PSI full avg10 at most 0.02%. This is neither
long-context qualification nor proof that future GPU companions fit.

The next candidate enables selective C1 target graphs, keeping the same cache,
weights, scheduler and reasoning controls. GitOps rollout: `8914596`.

## Fixed-seven-token C1 graph candidate

Same 2,275,167-token pool. Target captured one graph, drafter eleven; reported
capture memory 0.20/0.23 GiB. All requests completed without restarts/truncation.

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,440 | 97.629 s | 2,203 | 47.232 s |
| 2 | 2,222 | 87.259 s | 2,095 | 41.177 s |

15/16 exact JSON passes: C1 repeat 1 incorrectly allowed two API replicas on
the same node. The model-choice arithmetic error recurred at C1 repeat 2.
Higher reasoning is not an assumed fix: a separate two-question/two-repeat
high-effort spot-check also had a placement failure and an arithmetic failure.
These observations need more qualification before claiming preserved accuracy.

Source inspection found that target capture size `[8]` covers fixed K=7 but
not adaptive K=2/4: rounding 8 up to their 3/5-token query lengths exceeds the
eight-token capture limit. The next `adaptive-small` profile uses `[3,5,8]`,
which produces C1 graphs for all three K values plus a small C2/K=2 graph via
rounding to six tokens. Drafter graph coverage stays independent at C1–C6.
No additional weight quantization is enabled.

Supporting front-end change `7ab5983`: LiteLLM timeout 1800 s, OpenWebUI 1860 s,
and its ingress backend inactivity timeout 1860 s. External tool timeout stays
600 s. Removed the ineffective per-Ingress `timeout-client` annotation, which
is [global-only in HAProxy Ingress](https://haproxy-ingress.github.io/docs/configuration/keys/#timeout).
Cold near-1M prefill can exceed the previous 600-second limit.

## Adaptive-small target graphs (FP16 recurrent state)

Rollout `02a5090`, same target/draft/cache geometry. Four target graphs captured
as predicted, plus eleven drafter graphs; reported capture allocation on the
head was 0.36 GiB. Still 2,275,167 shared pool tokens.

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,162 | 78.868 s | 2,124 | 41.832 s |
| 2 | 2,223 | 83.961 s | 2,246 | 44.494 s |

16/16 exact JSON passes, no truncations/restarts; model-choice arithmetic was
correct in three of four conditions, but C1 repeat 2 still gave 260/325 rather
than 250/312.5. Historical pre-transplant Mia receipts covered only repeat 1,
not the recurring repeat-2 failure. Transplant removal remains a confound
against the fresh abliterated control; those receipts do not isolate it.

The next diagnostic restores FP32 recurrent backing state while retaining
compact replay, FP8 attention/indexer cache, DCP2 and adaptive-small graphs.
The upstream image hardcodes FP16; our second derived image exposes an explicit
validated selector. The dynamic-length GPU kernel probe passed six successive
8/3/5/8/3/5 query steps with exact compact/native outputs and committed states
for **both** FP16 and FP32. This rules out that tested kernel discrepancy, not
all full-serving lifecycle or numerical issues. These diagnostics and the
small derived image build ran during loading, before timed C inference.

FP32's first boot (`0229f15`, unchanged 2048 CLI block) failed startup memory
validation, not OOM: target pages became 6144 tokens and the 1584-token TP2
drafter view was not divisible by 32. The fallback layout demanded 12.29 GiB
for a single 1M request despite the explicit 8 GiB budget. The alignment fix
uses a 4096 CLI quantum for FP32 only, targeting 8192-token attention pages
and a 2112-token exact-fit draft view. Capacity still requires a real boot.

The aligned boot (`520b3cd`) succeeded: 169 physical blocks, 50,552,832 bytes
per block, 8,543,428,608 allocated cache bytes/rank, and **2,112,500 equivalent
logical tokens at a 1M request length**. Four target graphs and eleven draft
graphs captured; head capture allocation 0.33 GiB. No pod restarts.

A low-effort two-question/two-repeat spot-check passed both placement checks,
but repeated the C1 repeat-2 arithmetic error. A hot GitOps switch to fixed
K=7 (`20add55`) was verified by the projected file and scheduler reload log
after an excluded 512-token warmup. Fixed verification also passed placement
but retained the same arithmetic error; it did not establish a speed benefit.
Neither FP32 state nor disabling adaptive verification alone resolved this
observed answer regression. General intelligence is not measured by this set.

Next qualification uses adaptive verification with FP32 state and **9.5 GiB
KV/rank**. Hybrid per-agent state/drafter overhead means the equivalent-token
estimate at 1M does not guarantee every four/six-agent mix fits at 8 GiB.
Adding 1.5 GiB/rank supplies margin for an actual four-agent residency test,
rather than declaring the 2.1125M startup figure sufficient. Short-load host
headroom before this increase was approximately 12.3/14.0 GiB; the long-load
minimum and actual companion coexistence remain unqualified.

## Final planned candidate: FP32 state, adaptive graphs, 9.5 GiB KV/rank

Rollout `8c3656a` completed with both ranks Ready, zero restarts and Argo Synced /
Healthy. Startup reports 201 physical blocks, 50,552,832 bytes/block,
10,161,119,232 allocated cache bytes/rank, and **2,512,500 equivalent tokens at
a 1M request length**. Four target and eleven drafter graphs captured; scheduler
logs confirmed the projected adaptive policy was enabled. The startup figure
does not prove four-agent residency.

The final matched short run used the same low reasoning, eight questions,
two repeats at C1/C4 and 4096 output cap:

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,142 | 80.219 s | 2,193 | 45.720 s |
| 2 | 2,201 | 84.016 s | 2,174 | 42.819 s |

Mean C1 task time fell from 86.487 to 82.117 s (**5.1%**); mean C4 task time
fell from 57.591 to 44.269 s (**23.1%**). Native output volume changed from
2,210 to 2,171.5 mean tokens at C1 (-1.7%), and from 2,160.5 to 2,183.5 at C4
(+1.1%). The concurrent latency improvement therefore is not shorter output.
Reasoning/final-answer retokenized counts: C1 295/1831 and 276/1909; C4
305/1872 and 234/1924. These are approximate channel counts, not native totals.

All 32 requests completed; 16/16 exact JSON checks passed, no truncations.
The arithmetic question passed both C1 repeats and C4 repeat 1, but **C4 repeat
2 again gave 260/325 instead of 250/312.5**. The earlier error shifted conditions;
it is not resolved. Prose review also found unsupported incident details,
overlong answers, an incorrect inclusion of swap in MemAvailable, and unsafe
maintenance sequencing that waits for a replica to reschedule before restoring
its sole eligible drained node. Do not treat the JSON score as a blanket
accuracy pass or claim unchanged intelligence. All answers are retained in
[final.json](benchmarks/2026-09-11/glm-compact/final.json).

During this short run, minimum OS MemAvailable was **10.40 / 12.13 GiB**
(Spark 1 / 2). Swap-out was one 4-KiB page / zero; swap-in 26.10 / 2.24 MiB.
Memory PSI full avg10 peaked at 0.01% / 0%. See
[host receipt](benchmarks/2026-09-11/glm-compact/final-hosts.json).
The mixed 32K/510K/510K/990K quality and shared-residency test is in progress;
long-load headroom and media coexistence are still unqualified.

Long-context progress: the distinct-prefix 31,906-token and 509,977-token
revision-retrieval checks both returned the exact four latest amounts and
total 1114, with low reasoning enabled. End-to-end times were 34.64 s and
362.02 s respectively; the first long request included new-shape compilation.
These are cold request timings, not the misleading finished-prompt/10-second
rates printed by the engine logger. Individual quality receipts are retained
alongside the short benchmark. The second independent 509,977-token fixture
also passed, in 359.96 s. The 989,965-token fixture passed exactly in 725.97 s
(723.25 s to first token). Thus all four individual low-reasoning quality
checks passed; this remains a narrow synthetic retrieval check, not a general
long-context coding accuracy claim.

### Shared test failed qualification: mixed-prefill starvation

The subsequent four-request/2048-forced-token phase did **not** qualify shared
residency. A request completed while other long contexts were still prefilling,
so there could no longer be a positive all-four decode overlap. The operator
stopped this known-failing attempt with SIGINT, preserving the
[runtime evidence](benchmarks/2026-09-11/glm-compact/final-shared-aborted.json).
The engine returned to zero running requests and zero preemptions; no OOM or
serving restart occurred. A startup figure and four admitted requests are not
substitutes for the required common decode interval.

Source inspection initially identified the launcher's 512-token/four-step
fallback, but later live-environment inspection showed that a baked-in policy
overrode it: `interactive-adaptive-v3` uses 256/2 with one/two decoders,
256–384/4 at three/four, and 256/6 at five/six. This strongly favors existing
decode streams; inactive prefix-cache reuse was also incomplete
after sequential priming. The 990K quality pass and memory allocation are not
the failure here.

The bounded follow-up keeps the same image, weights, FP32 state, adaptive
verification, graph shapes and 9.5 GiB cache. It raises mixed-prefill allowance
to 7,168 tokens each step, still subject to the existing overall 7,168-token
batch limit. Pure prefill remains uncapped within that batch limit. A mounted
`prefill.json` makes subsequent scheduler policy changes hot-reloadable; this
first environment/launcher change requires a paired rollout. Expect larger
decode latency spikes during cold long-prefill mixtures in exchange for faster
agent admission. Matched speed and actual shared residency must be rechecked.

## Intended mixed-prefill follow-up (`9dc2314`; policy was not effective)

The paired rollout succeeded without restarts, retaining the 201-block /
2,512,500-equivalent-token pool. The mounted policy matches the pinned scheduler
source (SHA-256 `59876937beb90e37861d6652f2461197c777e53682c4a8d60cab6977143a65f4`).
Its pure helper validation passed all 36 one-to-six-decoder/prefill combinations
without exceeding the aggregate packet ceiling. However, this did not prove
runtime selection: a duplicate `GLM_ADAPTIVE_PREFILL_CONFIG` entry later in each
manifest still selected `/opt/glm53/adaptive-scheduler.json`. The measurements
below therefore retained the old interactive policy, despite the changed CLI
fallback and correctly mounted new JSON. This was an operator configuration
mistake, not evidence that the intended throughput policy failed.

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,127 | 78.987 s | 2,192 | 45.332 s |
| 2 | 2,240 | 82.180 s | 2,103 | 40.058 s |

Mean wall time is 80.584 s at C1 (-6.8% versus control) and 42.695 s at C4
(-25.9%). Mean native output is 2,183.5 / 2,147.5 tokens (-1.2% / -0.6%).
Most of the measured latency reduction is not reduced verbosity. Retokenized
reasoning/final channels: C1 227/1884 and 458/1766; C4 277/1899 and 216/1871.

All 32 requests completed without truncation, but **15/16 exact JSON checks
passed**, versus 16/16 on the control. C4 repeat 1 reduced the event state
correctly to a=7, b=2, c=4, then incorrectly returned sum=9 rather than 13.
All four model-choice arithmetic answers were correct this time. Do not equate
these timings with accuracy-adjusted time to successful task completion, or
interpret moving failures as a resolved accuracy regression. No failed answer
was discarded or selectively replaced. See [matched receipts](benchmarks/2026-09-11/glm-compact/mixed.json).

Minimum short-run MemAvailable was 10.33 / 12.28 GiB; swap-out 16 KiB / zero,
swap-in 25.18 / 2.21 MiB, and memory PSI full avg10 at most 0.19% / 0%.
Both hosts' kernel `oom_kill` counters were zero before the run. The full
individual-quality and shared-residency sequence is being repeated with the
same prompts and low reasoning. The shared phase now also validates each
initial complete JSON object before disregarding its forced continuation.

All four repeated individual quality checks passed: 31,906 tokens in 25.43 s,
509,977 in 357.68 s, a second independent 509,977 in 358.21 s, and 989,965 in
724.18 s. The shared phase failed overlap again and was stopped. This attempt
preserves per-request partial results, including the short request's 34.33 s
TTFT and 117.09 s completion, plus the actual selected policy in
[mixed-shared-aborted.json](benchmarks/2026-09-11/glm-compact/mixed-shared-aborted.json).

The correction removes the duplicate entry; a local manifest invariant now
rejects duplicate environment names and requires the intended path. The next
run verifies the **live** variable, performs a small 4K/64K mixed-admission gate,
then tests four cold independent contexts directly with `SHARED_PRIMING=cold`
and 4096 forced output tokens. It does not repeat the already-passed individual
priming ladder a third time. The full cold test still requires >=2M native
prompt tokens, exact initial JSON answers from all four requests, positive
common decode overlap and zero preemptions. Forced continuation is excluded
from meaningful output/accuracy claims.

## Corrected live throughput policy (`8b31d16`)

Both new pods and their PID 1 environments were checked directly:
`GLM_ADAPTIVE_PREFILL_CONFIG=/tuning/prefill.json`, selecting
`throughput-mixed-v1`. This fixes the duplicate-variable mistake. Cache/image/
precision remain unchanged. All 32 matched low-effort requests completed:

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,066 | 76.962 s | 2,245 | 45.178 s |
| 2 | 2,232 | 83.737 s | 2,170 | 49.600 s |

Mean times are 80.350 s at C1 (-7.1% versus fresh control) and 47.389 s at C4
(-17.7%). Mean native output is 2,149 / 2,207.5 (-2.8% / +2.2%). The C4 repeat-2
JSON batch encountered new-shape JIT compilation (`_pack_dcp_topk_candidates_triton_kernel`
and `_gumbel_sample_kernel`); that latency is retained, not removed to improve
the score. Do not label this two-repeat mean fully warmed steady-state speed.
Retokenized reasoning/final channels: C1 233/1817 and 371/1845; C4 283/1946 and
235/1919. [Full receipts](benchmarks/2026-09-11/glm-compact/throughput.json).

16/16 exact JSON checks passed, no truncations. The prose model-choice question
again produced incorrect 260/325 arithmetic in **both repeat-2 conditions**,
while repeat 1 was correct at C1/C4. Arithmetic remains an observed low-effort
weakness, not a resolved issue. An additional check of the unchanged **high**
service default will be reported separately; it cannot erase these low-effort
failures or establish general intelligence parity.

Manual review of all 16 prose answers also found that every cache explanation
and maintenance review exceeded its requested word limit (312–355 and 314–381
words respectively). Maintenance answers often described two drains as simply
violating the PDB instead of explaining that eviction should block; some waited
for a replacement before restoring a node despite the three-node placement
constraint. Incident answers retained the supplied timeline but sometimes added
unsupported assurances such as "no action is required." These limitations are
preserved in the receipts; the JSON pass count does not score them.

Short-run minimum MemAvailable: 10.54 / 12.10 GiB. Swap-out zero / 180 KiB;
swap-in 25.68 / 3.39 MiB; memory PSI full avg10 at most 0.42% / 0.12%.

The small cold 4K/64K admission gate **passed**, including both initial JSON
answers and **13.46 seconds of common decode overlap**. This is behavioral
evidence of improved mixed admission, not a 2M capacity claim. See
[admission receipt](benchmarks/2026-09-11/glm-compact/throughput-admission.json).
The full cold 31,908 / 509,997 / 509,997 / 989,949-token test finished with
4096 forced output tokens per request and no sequential priming.

**Residency succeeded; the combined acceptance check failed on arithmetic.**
The native input total was **2,041,851**, with **51.644 seconds of common
four-way decode overlap**, zero preemptions, and peak cache occupancy 82%.
All four retrieved every latest-revision amount correctly. However, both 510K
requests returned total **1113 instead of 1114** in their first JSON object;
the 32K and 990K answers were exact. The receipt correctly remains `pass: false`.
Forced continuation cannot rescue a wrong initial answer. This demonstrates
physical/shared logical residency, not successful combined quality qualification.

| Input tokens | First token | Completion (forced 4096 output tokens) | Initial JSON exact |
| ---: | ---: | ---: | --- |
| 31,908 | 35.100 s | 1529.852 s | Yes |
| 509,997 | 1081.489 s | 1575.040 s | No: total 1113 |
| 509,997 | 1097.616 s | 1575.413 s | No: total 1113 |
| 989,949 | 1478.193 s | 1584.426 s | Yes |

The very long short-agent completion demonstrates the throughput policy's
decode-latency tradeoff while huge prompts prefill. These forced/repetitive
outputs are not useful-token speed measurements. See the complete
[shared receipt](benchmarks/2026-09-11/glm-compact/throughput-shared.json).

Across 04:14:20–04:40:46 UTC, sampled minimum MemAvailable was **6.875 / 9.481
GiB**. Swap-out was zero / 4 KiB, swap-in 9.453 / 7.727 MiB, and full memory
PSI avg10 peaked at 0.12% / 0.36%. Cumulative full-stall time increased by
0.000283 / 0.065398 seconds. [Host receipt](benchmarks/2026-09-11/glm-compact/throughput-shared-hosts.json).
No actual companion workload was added.

### High default and integration checks

The unchanged high-reasoning default did **not** resolve the accuracy concern.
One complete eight-question C1/C4 repeat (16 requests) finished without
truncation: C1 **3489 tokens / 123.069 s, 2/4 exact JSON**; C4 **3145 tokens /
69.835 s, 3/4 exact JSON**. Both extraction answers incorrectly added Markdown
fences. C1 event reduction retained a=3 instead of applying a=7 and returned
sum=9. C1 model-choice arithmetic changed B's 200+10+30 into 260; C4 was correct.
Retokenized reasoning/final counts were 1698/1775 and 1332/1797.

The historical original-recipe high run on the same corpus recorded
2893 tokens / 116.667 s at C1 and 3057 / 65.849 s at C4, all eight JSON checks
and both arithmetic answers correct. It is not a fresh controlled A/B, but
provides no evidence of a high-effort accuracy or latency win here. The low
timing improvement cannot be advertised as a general intelligence-preserving
speedup. [High receipts](benchmarks/2026-09-11/glm-compact/throughput-high.json).

Vision (two synthetic colors), direct synthetic tool round-trip, and the same
tool round-trip through LiteLLM all passed. The actual API advertises a
1,000,000-token maximum and rejects max_tokens=1,000,001 with HTTP 400. Both
hosts' global OOM-kill counters and both serving-container OOM events remained
zero after the tests. See the `throughput-vision`, `throughput-tools`,
`throughput-gateway`, and `throughput-runtime-audit` receipts alongside the
benchmark files.

### Target-only correctness diagnostic (not a final performance profile)

Next, keep the same stock EXL3 target, FP8/DCP2 attention, FP32 recurrent state,
1M ceiling and 9.5 GiB cache budget, but disable speculation, compact accepted-
prefix replay, and target/drafter graphs together. This isolates the optimized
speculative/replay/graph path as a group; it cannot identify one component by
itself. The loader's geometry may change without the draft. Start with the
failure-prone short corpus subset at low/high effort, not another long stress
run. Do not reduce the >=2M final objective or claim this slower diagnostic is
the final deployment. `GLM_SPECULATION=off` is validated and rejects conflicting
replay/graph flags. Existing defaults still select DFlash for rollback.

The `2836224` diagnostic completed: loader weights 80.48 GiB/rank, estimated
pool 2,830,985 tokens. Four failure-prone corpus questions at C1, two repeats
each at low/high effort (16 requests total) ran at approximately **13 tok/s**.
Low repeats: 798/795 output tokens in 64.269/63.787 s, all six JSON checks
passed, but repeat-2 model-choice arithmetic still returned 260/325. High
repeats: 1275/1646 tokens in 101.200/130.097 s, four of six JSON checks passed.
High repeat 2 added Markdown fences to extraction and appended reasoning plus
a second object after a correct placement object; its arithmetic also changed
B's 240 to 260. High repeat 1 arithmetic was correct. These failures rule out
speculation/replay/graphs as the sole cause, not as any contributing factor.
See [target-only receipts](benchmarks/2026-09-11/glm-compact/target-only.json).
This slower mode is rejected as the final serving profile; restore H while
quality investigation continues. Do not claim the optimization goal complete.

### Targeted page-cache release and CUDA-process startup

The target-only short run had minimum MemAvailable **13.29 / 15.55 GiB**, but
minimum genuinely free RAM was **1.24 / 3.72 GiB**. A separate tiny upstream
attention-reader probe on Spark 1 failed its first CUDA tensor allocation,
while Spark 2 passed. Serving stayed healthy; no global/container OOM kills
occurred. This demonstrates why MemAvailable is not sufficient evidence that
a new CUDA application can start.

NVIDIA documents UMA reporting/reclamation limitations and a debugging-only
global cache-flush workaround in its [Spark known issues](https://docs.nvidia.com/dgx/dgx-spark/known-issues.html).
We instead tested **POSIX_FADV_DONTNEED only on the 120 regular `/model/*.safetensors`
files**, after loading and with inference idle. The one-shot
[`release_model_cache.py`](../scripts/ai/pilots/glm-compact/release_model_cache.py)
does not delete/modify files, recurse, evict unrelated file caches, or change
kernel settings. Dry-run is the default. The advisory file-byte count is not
a reclaimed-memory measurement.

Spark 1 MemFree increased from 1,958,224 to 12,369,204 KiB (**+9.929 GiB**),
while MemAvailable stayed approximately 13.3 GiB. The identical CUDA reader
probe then passed: cosine **0.99990606**, max absolute error **0.00118432**
versus a dequantized FP32 attention reference, matching Spark 2. This is one
synthetic 2176-key/64-head query, not full-model accuracy verification or proof
of real Jellyfin/Immich coexistence. Preserve the original allocation failure
alongside the successful retry. The helper is operator-invoked, not a recurring
cache-flush service or automatic startup hook.

### Legacy rounding in compact storage (next targeted candidate)

H restored successfully in `f52a8eb`, both ranks Ready without restarts, and a
post-restart synthetic tool round-trip passed. One-shot model-cache release on
each idle rank left MemFree **9.707 / 12.247 GiB**. See `restored-tools` and
`restored-pagecache-rank-*` receipts. No recurring cache flush was installed.

A direct writer comparison used identical BF16 inputs across four amplitudes,
128 rows each, including an all-zero row. Compact/native and legacy/padded
writers differed in **62–92 of 65,536 quantized bytes** (~0.1%), while their
RMSE to the source was effectively identical. Nonzero-row scale differences
were approximately one FP32 ULP. Zero rows intentionally use different scale
sentinels but both decode to zero; do not mistake that harmless scale difference
for an output error. This disproves bit identity, not equivalent overall
quantization quality or the cause of the observed answer failures.
[Comparison receipt](benchmarks/2026-09-11/glm-compact/cache-writers.json).

The targeted candidate retains the **528-byte persistent layout** but invokes
vLLM's existing CUDA writer in a transient 656-byte scratch record and scatters
only the latent/scales into the compact cache. A GPU gate passed **12 exact-byte
checks** against the legacy writer over 3/5/8/128 rows, random destination slots,
negative padding slots, and three successive CUDA-graph replays per shape.
[GPU receipt](benchmarks/2026-09-11/glm-compact/writer-compat-gpu.json).
The initial stdin-only harness could not supply source text to Triton's JIT;
the file-backed harness above is the actual executed GPU test.

Derived image `compact-ab1102a-3` pins ARM64 digest
`sha256:981504e3203b7212e118b64649860dea17cbaa065f82f45206bdaf09c73caad3`.
`Dockerfile.writer-compat` extends the exact v2 digest; only the writer selector
and compatibility helper are added. Default remains `GLM_FP8_WRITER=native`;
the new manifests explicitly select `legacy`, with a one-time worker log banner.
EXL3 weights, FP32 recurrent state, adaptive speculation/graphs, DCP2, 1M cap,
9.5 GiB cache and prefill policy remain unchanged. Scratch allocation and copy
overhead still need full-serving measurement. Start with the same failure-prone
short subset at low/high effort; do not repeat the 2M test until justified by
quality results. This is a hypothesis test, not an asserted accuracy fix.

### Legacy-writer result and matched-transplant follow-up

Candidate J completed its four-case diagnostic at C1, low/high reasoning and
two repeats, 05:33:44–05:36:06 UTC. No requests truncated and neither serving
pod restarted. Results are in `legacy-writer.json` / `legacy-writer-hosts.json`.

| Profile / repeat | Output tokens | Four-task wall time | Exact JSON |
| --- | ---: | ---: | ---: |
| low / 1 | 777 | 26.848 s | 2/3 |
| low / 2 | 759 | 23.970 s | 3/3 |
| high / 1 | 1,381 | 43.929 s | 2/3 |
| high / 2 | 1,426 | 45.792 s | 2/3 |

All four model-choice final answers now have correct 250/312.5 and 240/252.6
arithmetic, but this does not establish a general accuracy fix. Low repeat 1
wrongly calls a feasible placement impossible. Both high placement responses
emit correct JSON followed by more reasoning and a second JSON object, failing
the requested output contract. Some reasoning still contains arithmetic errors,
and high repeat 2 prose reverses the models' relative throughput/output lengths
in one explanatory sentence. Retain these failures; do not trim the responses
to recover a passing JSON score. No full-corpus or long-context qualification
was run for J. Minimum MemAvailable was 10.819/12.710 GiB; actual MemFree after
scoped model-cache advice was 9.893/11.411 GiB. No swap-out during this interval.

Candidate K changes only the target transplant relative to J (plus its
fail-closed launcher and baked hooks). It restores the same pinned donor used
by the fresh old control: layers 15–45 from donor revision
`f75389c0919bd6d3abd4f08c7a0f22545edc95d7`, validated by the existing full-payload
SHA256 manifest checker before serving. The unchanged Mia runtime/patcher is
copied at image build from revision `1caea9a10b26ae93b88d08e82d1e7abb0dc45a42`;
both unique source anchors and Python compilation passed. The launcher accepts
only explicit transplant mode, the fixed layer range and `/ablit` path; ten
offline launcher tests pass. Actual edited-layer reports remain a runtime gate.

Image `compact-ab1102a-4`, ARM64 digest
`sha256:eddf8c8d8b835eeaeae9e3005f6a6e9e787a1e65f9c30d7954c6e0eac94c107f`.
Legacy writer, 9.5 GiB KV/rank, FP32 state, adaptive verification/graphs,
throughput-mixed prefill and 1M per-request cap are unchanged. This is a
matched-weight hypothesis test, not a claim that abliteration improves accuracy.

K runtime confirmed the target's actual edited layers 15–44 on both ranks,
with mean relative L2 change 0.0265 and no skipped target edits. The checkpoint
MTP block is not loaded by this DFlash serve (`mtp=False`); its installed hook
does not imply an MTP tensor was used. The separate DFlash drafter is unchanged.
Actual cache estimate remains 2,512,500 tokens. Both pods became Ready without
restarts. Scoped model-file cache advice was applied only after readiness.

The four-case C1 diagnostic finished at 05:51:20 UTC. Low repeat 1/2 produced
798/787 tokens in 26.980/27.424 s, passing all six structured checks, but low
repeat 2 model-choice arithmetic still gives 260/325 instead of 250/312.5.
High repeat 1/2 produced 1,236/1,149 tokens in 42.505/38.287 s: both extraction
answers add Markdown fences, while placement and event reduction pass. Both
high model-choice answers have correct arithmetic. Transplant does not remove
all observed accuracy/formatting weaknesses. Raw results are retained in
`transplant-diagnostic.json`; no output repair or selective replacement is used.

The user's final scope clarification excludes proving Immich/Jellyfin
coexistence. Continue measuring GLM host headroom, vision and tool integration,
but do not require or perform a media migration for this tuning task.

### K final short comparison and integrations

The complete eight-case corpus ran twice at C1/C4 for both low and high
reasoning, without truncations or serving restarts. All 64 responses are in
`transplant-final.json`; failures remain unmodified. Means over two repeats:

| Reasoning | Concurrency | Native output tokens | Eight-task wall time | Exact structured checks |
| --- | ---: | ---: | ---: | ---: |
| low | 1 | 2,153.5 | 80.737 s | 7/8 |
| low | 4 | 2,179.5 | 44.501 s | 7/8 |
| high | 1 | 2,935 | 106.462 s | 7/8 |
| high | 4 | 3,172 | 67.531 s | 8/8 |

Low task wall time is 6.65% / 22.73% lower than the fresh old control's
86.487 / 57.591 s. Native output is -2.56% / +0.88% versus that control, so
the C4 gain is not explained by shorter answers. These are timing comparisons,
not accuracy-adjusted time-to-success claims. The old control passed all 16
low JSON checks; K passed 14. K's two failures are an incorrect placement
memory total and incorrect event-reduction values. Both are real wrong answers.

High passed 15/16 exact structured checks; the only failure was Markdown
fences around the otherwise correct extraction object. The required expected
times in all eight low/high model-choice final answers were correct. This
does not imply all prose arithmetic is correct: high C4 repeat 2 adds an
incorrect 0.8% probability for three-or-more attempts (correct is 4%). Prose
also sometimes exceeds requested word limits. This small synthetic corpus
cannot certify unchanged general intelligence or coding accuracy. The smaller
diagnostic's earlier low arithmetic failure is retained separately, not erased
by this run's correct model-choice calculations.

Manual review of all eight cache, incident and maintenance answers adds these
limitations: every cache explanation exceeds its 220–280-word bound; several
overstate how immediately file cache can be reclaimed or how inevitably a
particular heap size causes OOM. Incident updates retain the core timeline but
often invent notification/investigation details or unreported absence of
corruption. Maintenance answers generally recommend sequential work and
distinguish voluntary/involuntary disruptions, but several expect a replica
to reschedule before restoring its node despite the three-node spread, and
some fail to clearly explain that an ordinary PDB-aware second eviction blocks.
These are prose correctness/instruction weaknesses, not captured by JSON scores.

High produced 36.3% / 45.5% more native output and took 31.9% / 51.8% longer
than low at C1/C4. Retokenized final answers were actually shorter on average:
1,775 / 1,743.5 versus low's 1,882 / 1,917. The additional output is chiefly
reasoning (1,144 / 1,412.5 versus 255.5 / 246.5), not longer visible answers.
The high C4 second repeat included a 959-token placement response, versus
255 in repeat 1; it is included in the mean. Keep high as the serving default
for the measured quality tradeoff, with low available as an explicit override.

Short-run minimum MemAvailable was 10.304 / 12.200 GiB (Spark 1 / 2), with
MemFree minima 8.183 / 8.883 GiB after scoped model-cache advice. No swap-out
was observed. This is GLM-only headroom, not a media-workload guarantee.

Two-image red/blue recognition passed, as did a synthetic tool round trip
directly and through LiteLLM (`transplant-vision/tools/gateway.json`). The
trivial image smoke uses thinking off; all benchmark/long-quality tests keep
reasoning enabled. Runtime inspection confirmed the one-million-token cap,
HTTP 400 for max_tokens=1,000,001, zero global OOM kills and zero container
OOM events before the final shared test. The live model-loading log reports
81.56 GiB per rank; this excludes KV, graph/workspace and host overhead.

### Final shared result: capacity demonstrated, strict quality gate failed

The final cold shared test used high reasoning, 4,096 forced output tokens per
request and four distinct prefixes. It ran 06:03:00–06:29:59 UTC. Native input
total was **2,041,858 tokens**, with **60.425 seconds of four-way decode overlap**,
zero preemptions, four peak running requests and 82% peak cache usage. All
four requests completed their forced output. This demonstrates the requested
physical/logical shared residency, not a clean combined quality pass.

| Native input tokens | Time to first token | Initial JSON quality |
| ---: | ---: | --- |
| 31,912 | 34.364 s | exact |
| 509,992 | 1,076.263 s | exact |
| 509,992 | 1,093.350 s | exact |
| 989,962 | 1,471.585 s | all values correct; total 1110 instead of 1114 |

The last request's reasoning correctly reaches 669, then incorrectly adds
445 to obtain 1110. No replacement answer or later forced continuation is
used to rescue it. **`transplant-shared.json` retains `pass: false`**. Retrieval
was correct for every project in all four contexts, but the strict combined
four-answer quality gate failed. This does not certify unchanged intelligence
or reliable near-million-token coding. The selected configuration remains
operational with this explicit accuracy limitation; no additional tuning
branch or media migration was started after the user's finish instruction.

Minimum MemAvailable was **5.997 / 9.058 GiB**, minimum actual MemFree
**3.886 / 4.977 GiB**, for Spark 1 / 2. Swap-in was 6.15 / 9.59 MiB,
swap-out zero, and sampled memory PSI full avg10 stayed zero. Post-run global
OOM-kill counters and container memory-event counters were all zero; both
rank pods stayed Ready with zero restarts. A fresh tool round trip after the
stress test passed (`transplant-poststress-tools.json`).

The 1M per-request cap remains explicit and the startup pool estimate is
2,512,500; measured simultaneous input is 2,041,858, not a claim that every
possible 2.5M context mix has been tested. The cold 990K prefill took about
24.5 minutes and materially delayed existing decoders. The forced continuation
is a memory-residency mechanism, **not useful output or a decode-speed score**;
use the short-corpus table for matched useful-work latency.

Cleanup: the stopped `glm-compact-build` BuildKit builder/cache and the
operator-only `ai/glm-compact-builder` Job were removed. The run's host observer
and its LiteLLM port-forward were stopped after receipt collection. Model
files, serving/rollback images, benchmark receipts and the pre-existing direct
inference tunnel were retained. No OS/zswap tuning or media-app changes were made.
