# glm: low-c1-r1 answer review

This is one pass of eight synthetic tasks, not an intelligence ranking.
Prompts, answers, and reasoning are preserved verbatim below. Prose requires
human review; exact JSON checks do not measure prose quality.

## prose-cache

### Question

```
In 220–280 words, explain to a junior engineer why Linux reporting little free RAM does not necessarily mean a server is under memory pressure. Distinguish free memory, reclaimable file cache, anonymous application memory, available memory, and swap activity. Explain why a container memory limit can still cause an OOM kill rather than simply making every application use less memory. Use one concrete example; avoid commands and bullet lists.
```

### Review rubric

```
[
  "Distinguishes free from available memory",
  "Explains reclaimable cache versus live anonymous memory",
  "Distinguishes existing swap occupancy from ongoing swap I/O",
  "Does not promise automatic application/KV shrinking",
  "220–280 words, accessible prose"
]
```

### Answer

```
When you look at memory on a Linux server, the "free" number is almost always misleading. The kernel aggressively uses spare RAM for the page cache, keeping copies of file data it has recently read or written. If an application needs that memory later, the kernel can drop clean pages instantly or write back dirty pages and reclaim them, so this cache is essentially memory that is borrowed, not consumed. That is why "free" being small is normal and healthy: it means the kernel is making use of RAM that would otherwise sit idle.

The memory that actually matters is anonymous memory: the heap and stack allocations of your applications. Unlike file cache, anonymous pages cannot simply be dropped, because there is no file behind them to re-read. They can only be swapped out or, if nothing else works, trigger an out-of-memory kill. Modern kernels therefore report "available" memory, which estimates how much can be reclaimed under pressure, combining free memory with most of the reclaimable cache. Available is the number to watch, not free.

Swap activity is the real signal of pressure. Some swapping during startup is normal, but sustained swap-in and swap-out traffic, plus rising latency, means the working set genuinely exceeds RAM. A server with 2 GB free and zero swap activity is fine; a server with 2 GB free but heavy swapping has a fragmentation or cgroup problem worth investigating.

Containers complicate this because of cgroup memory limits. The limit is a hard ceiling on a group of processes, not a knob that makes applications politely use less. Suppose a container has a 1 GB limit and runs a Java service whose heap grows to 900 MB while the kernel accounts another 150 MB of page cache and runtime overhead against the cgroup. The JVM will not shrink its heap on its own; it keeps its allocation. Once the cgroup's total usage hits 1 GB and reclaimable cache is exhausted, the kernel's only option is the OOM killer, which terminates a process inside the container. The host may still show gigabytes of free RAM, because the constraint is per-cgroup, not system-wide. So check cgroup-level usage and OOM events, not just host-wide free memory, when debugging container kills.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 148,
    "total_tokens": 601,
    "completion_tokens": 453
  },
  "elapsed_ms": 24333.56924499999,
  "ttft_ms": 837.4032829999924,
  "validation": {
    "truncated": false,
    "words": 371,
    "exact_pass": null,
    "review_required": true
  }
}
```

## prose-incident

### Question

```
Write a 180–240 word incident update for non-specialist colleagues using only these facts: At 14:02 a network switch lost power. Photo uploads failed from 14:03 through 14:09. The database stayed healthy. At 14:05 an automated alert fired. Power returned at 14:07; network connectivity returned at 14:08. Application retries cleared the upload queue at 14:09. Checks at 14:15 found no missing completed uploads. The cause of the power loss remains unknown. A redundant network path is proposed but not approved. Clearly separate known impact, recovery, uncertainty, and proposed follow-up. Do not imply that all attempted uploads succeeded or invent a root cause.
```

### Review rubric

```
[
  "Correct timeline and impact window",
  "Does not invent power-loss cause",
  "No missing completed uploads is not all attempts succeeded",
  "Redundancy is proposed, not approved",
  "180–240 words"
]
```

### Answer

```
**Incident Update: Photo Upload Failures — 14:02–14:09**

**What happened (known impact):** At 14:02, a network switch lost power. As a result, photo uploads failed between 14:03 and 14:09. During this window, users attempting to upload photos would have experienced errors. The database remained healthy throughout, and no data corruption occurred.

**Recovery:** An automated alert fired at 14:05, notifying the on-call team. Power to the switch was restored at 14:07, and network connectivity returned at 14:08. The application's automatic retry mechanism then processed the backlog, and the upload queue was cleared at 14:09. Verification checks at 14:15 confirmed that no completed uploads were missing.

**What we don't yet know:** The cause of the power loss to the switch is still unknown and under investigation. Additionally, while all completed uploads have been verified as intact, we cannot confirm that every upload attempt during the outage ultimately succeeded — some users may need to retry failed uploads manually.

**Proposed follow-up:** To reduce the risk of a similar outage, a redundant network path has been proposed. This would allow traffic to continue flowing if a single switch loses power again. This proposal has not yet been approved and is pending review.

We will share further updates once the root cause investigation progresses or a decision is made on the redundancy proposal.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 211,
    "total_tokens": 506,
    "completion_tokens": 295
  },
  "elapsed_ms": 11735.930820999987,
  "ttft_ms": 975.960808999982,
  "validation": {
    "truncated": false,
    "words": 217,
    "exact_pass": null,
    "review_required": true
  }
}
```

## prose-model-choice

### Question

```
An agent must complete a coding task. Model A generates 8,000 tokens at 40 tokens/s, with 20 seconds of prompt processing and 30 seconds of tool execution per attempt; 80% of independent attempts pass tests. Model B generates 12,000 tokens at 60 tokens/s, with 10 seconds of prompt processing and 30 seconds of tool execution per attempt; 95% pass. Failed attempts restart from scratch with identical cost and independent success probability. In 180–240 words, calculate each model's expected time to the first passing attempt, recommend one under these assumptions, and explain two reasons the real-world ranking could change. Do not treat faster token generation alone as the objective.
```

### Review rubric

```
[
  "A attempt 250 seconds; expected 312.5 seconds",
  "B attempt 240 seconds; expected approximately 252.63 seconds",
  "Recommends B under the assumptions",
  "Identifies realistic limits of independent identical retries",
  "180–240 words"
]
```

### Answer

```
**Per-attempt time**

- Model A: 8,000 ÷ 40 = 200 s generation + 20 s prompt + 30 s tools = **250 s**
- Model B: 12,000 ÷ 60 = 200 s generation + 10 s prompt + 30 s tools = **240 s**

**Expected time to first pass**

With independent attempts, expected number of attempts is 1/p, so expected time = per-attempt time ÷ p.

- Model A: 250 ÷ 0.80 = **312.5 s** (~5.2 min)
- Model B: 240 ÷ 0.95 ≈ **252.6 s** (~4.2 min)

**Recommendation**

Model B, saving roughly 60 seconds per task on average. Note the interesting detail: both models generate tokens at the same effective wall-clock cost (200 s), so B's advantage comes entirely from faster prompt processing and, more importantly, its higher pass rate — fewer costly full restarts. This shows why throughput alone is misleading: reliability dominates when failures repeat the entire cost.

**Two reasons the real-world ranking could flip**

1. **Correlated failures:** If B's failures cluster on the same hard task types (e.g., complex edge cases), its effective success rate on your workload may be below 95%, while A might handle those cases better, making A's 80% optimistic and B's pessimistic in practice.

2. **Cost and capacity constraints:** B consumes 50% more tokens per attempt. If token budget, pricing, or rate limits matter, or if B's higher demand causes queuing/latency under load, A's cheaper, lighter attempts could deliver better real-world throughput and cost per solved task.
```

### Returned reasoning

```
Model A: 8000/40=200s +20+30=250s per attempt. Expected attempts 1/0.8=1.25 → 312.5s.
Model B: 12000/60=200s +10+30=240s. 1/0.95≈1.0526 → 252.6s.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 208,
    "total_tokens": 659,
    "completion_tokens": 451
  },
  "elapsed_ms": 16791.79869300002,
  "ttft_ms": 859.634143000003,
  "validation": {
    "truncated": false,
    "words": 245,
    "exact_pass": null,
    "review_required": true
  }
}
```

## prose-change-review

### Question

```
Review this proposed maintenance plan in 200–260 words: A three-replica web application has a disruption budget requiring two replicas available and one replica on each of three nodes. Its database is external. The operator wants to drain two nodes simultaneously, update them, and restore both. The plan also sets a 512 MiB memory limit even though measured peak application memory is 900 MiB. A shared filesystem holds uploads, and all configuration is Git-managed. Explain the problems, propose a safe maintenance sequence, and explain what should be verified before lowering memory limits. Distinguish disruption-budget protections from protection against involuntary failures. Do not write manifests or commands.
```

### Review rubric

```
[
  "Sequential drains with readiness checks",
  "Two simultaneous voluntary evictions conflict with minAvailable 2",
  "512 MiB may OOM at measured 900 MiB peak",
  "PDB does not prevent involuntary failures",
  "Tests and rollback before Git-managed rollout"
]
```

### Answer

```
# Review of Proposed Maintenance Plan

## Problems

**Disruption budget violation.** Draining two nodes simultaneously would take down two of three replicas at once. With a budget requiring two available replicas, this leaves only one running—exceeding the allowed disruption. The plan as written cannot proceed without violating the budget; the scheduler will block evictions, or if forced, the application loses its availability guarantee.

**Memory limit too low.** A 512 MiB limit against a measured 900 MiB peak guarantees the container will be OOM-killed under normal load. This is not a tuning risk but a certain failure, likely recurring during the maintenance window when attention is elsewhere.

**Shared filesystem coupling.** Uploads on a shared filesystem mean replicas are not fully independent. If the filesystem or its mount is affected during node work, even "available" replicas may be functionally degraded. Verify the filesystem is node-independent (not node-local storage mislabeled as shared) and that mounts survive node reboots.

## Safe Maintenance Sequence

1. Confirm the disruption budget and replica placement across the three nodes.
2. Drain **one node at a time**. The budget permits losing one replica while two remain.
3. Verify the replacement pod schedules onto a remaining node and passes readiness before touching the next node—respecting the one-replica-per-node constraint.
4. Update and restore the first node fully, then repeat for the second.
5. Raise the memory limit (with matching requests) before the window, so pods aren't killed mid-maintenance.

## Before Lowering Memory Limits

Verify sustained and peak usage over a representative period including traffic spikes, headroom for growth and garbage collection, and behavior under failover load (a surviving replica may absorb extra traffic). Set limits above observed peaks with margin, and confirm requests align so scheduling is honest.

## Budget vs. Involuntary Failures

Disruption budgets only govern **voluntary** evictions—drains, upgrades, autoscaler removals. They provide **no protection** against node crashes, kernel panics, or hardware failure. During maintenance, an involuntary failure of a healthy node could still drop you below two replicas. This is why sequential drains, verified recovery between steps, and healthy headroom matter: the budget is a policy constraint, not a resilience guarantee.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 196,
    "total_tokens": 671,
    "completion_tokens": 475
  },
  "elapsed_ms": 24942.298257999995,
  "ttft_ms": 965.4005290000059,
  "validation": {
    "truncated": false,
    "words": 352,
    "exact_pass": null,
    "review_required": true
  }
}
```

## json-extraction

### Question

```
Return only a JSON object with exactly the keys incident_id, start_utc, end_utc, duration_seconds, affected_services, confirmed_data_loss, cause. Facts: Incident NET-17 began at 2026-09-10T14:03:00Z and ended at 2026-09-10T14:09:00Z. Uploads and search were affected; list those service names alphabetically in lowercase. No data loss was confirmed, but the investigation cannot yet determine whether data loss occurred; use null rather than false for confirmed_data_loss. The cause is unknown; use null. duration_seconds must be an integer. No markdown or additional keys.
```

### Answer

```
{"incident_id": "NET-17", "start_utc": "2026-09-10T14:03:00Z", "end_utc": "2026-09-10T14:09:00Z", "duration_seconds": 360, "affected_services": ["search", "uploads"], "confirmed_data_loss": null, "cause": null}
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 198,
    "total_tokens": 276,
    "completion_tokens": 78
  },
  "elapsed_ms": 2200.5779880000046,
  "ttft_ms": 954.396413999988,
  "validation": {
    "truncated": false,
    "words": 15,
    "valid_json": true,
    "exact_pass": true
  }
}
```

## json-schedule

### Question

```
Schedule these non-preemptible jobs on two identical workers. All jobs are available at time zero subject to dependencies. A takes 3 minutes and has no dependencies; B takes 2 with no dependencies; C takes 4 and depends on A; D takes 2 and depends on A and B; E takes 1 and depends on C and D. Workers execute at most one job at a time. Find the minimum possible makespan. Return only JSON with keys makespan_minutes, critical_path, schedule. critical_path is an array of job IDs on the longest dependency path. schedule is an array in job-ID order of objects with exactly job, worker, start, end. For deterministic ties: start A on worker 1 and B on worker 2 at time 0, keep C on worker 1, assign D to worker 2, and assign E to worker 1. No markdown.
```

### Answer

```
{"makespan_minutes": 8, "critical_path": ["A", "C", "E"], "schedule": [{"job": "A", "worker": 1, "start": 0, "end": 3}, {"job": "B", "worker": 2, "start": 0, "end": 2}, {"job": "C", "worker": 1, "start": 3, "end": 7}, {"job": "D", "worker": 2, "start": 3, "end": 5}, {"job": "E", "worker": 1, "start": 7, "end": 8}]}
```

### Returned reasoning

```
A:0-3 W1, B:0-2 W2, C:3-7 W1, D:3-5 W2, E:7-8 W1. Critical path A,C,E = 8.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 247,
    "total_tokens": 443,
    "completion_tokens": 196
  },
  "elapsed_ms": 4858.885245000012,
  "ttft_ms": 930.9488110000093,
  "validation": {
    "truncated": false,
    "words": 47,
    "valid_json": true,
    "exact_pass": true
  }
}
```

## json-placement

### Question

```
Two nodes each have exactly 24 GiB available for new workloads after all reserves. Place every indivisible workload once: api-a 6 GiB, api-b 6 GiB, indexer 14 GiB, encoder 8 GiB, worker 10 GiB. api-a and api-b must be on different nodes. indexer must be on spark-1; encoder must be on spark-2. Neither node may exceed 24 GiB. Return only JSON with keys feasible, placements, used_gib, remaining_gib. placements maps every workload name to its node. To break the only naming tie, put api-a on spark-1. used_gib and remaining_gib each map spark-1 and spark-2 to integers. Do not count reserves again; no markdown.
```

### Answer

```
{"feasible": true, "placements": {"api-a": "spark-1", "api-b": "spark-2", "indexer": "spark-1", "encoder": "spark-2", "worker": "spark-2"}, "used_gib": {"spark-1": 20, "spark-2": 24}, "remaining_gib": {"spark-1": 4, "spark-2": 0}}
```

### Returned reasoning

```
spark-1: indexer 14 + api-a 6 = 20, remaining 4. spark-2: encoder 8 + api-b 6 = 14, worker 10 → 24? 8+6+10=24 fits. remaining 0.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 226,
    "total_tokens": 379,
    "completion_tokens": 153
  },
  "elapsed_ms": 4276.963874000008,
  "ttft_ms": 893.5259430000151,
  "validation": {
    "truncated": false,
    "words": 23,
    "valid_json": true,
    "exact_pass": true
  }
}
```

## json-event-reduction

### Question

```
Reduce this event log. First discard duplicate event IDs, keeping their first occurrence. Process remaining events in ascending seq order. A put replaces a key's value, and delete removes it. Events in input order: [{"id":"e4","seq":4,"op":"delete","key":"b"},{"id":"e1","seq":1,"op":"put","key":"a","value":3},{"id":"e3","seq":3,"op":"put","key":"a","value":7},{"id":"e2","seq":2,"op":"put","key":"b","value":5},{"id":"e3","seq":3,"op":"put","key":"a","value":99},{"id":"e6","seq":6,"op":"put","key":"c","value":4},{"id":"e5","seq":5,"op":"put","key":"b","value":2}]. Return only JSON with exactly state (the final key/value object), applied_ids (in processing order), duplicate_ids (unique duplicate IDs alphabetically), and sum (sum of final values). No markdown.
```

### Answer

```
{"state":{"a":7,"b":2,"c":4},"applied_ids":["e1","e2","e3","e4","e5","e6"],"duplicate_ids":["e3"],"sum":13}
```

### Returned reasoning

```
Duplicate: e3. Applied order seq: e1,e2,e3,e4,e5,e6. State: a=7, b=2, c=4. Sum 13.
```

### Receipt

```
{
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 291,
    "total_tokens": 380,
    "completion_tokens": 89
  },
  "elapsed_ms": 3073.099828000006,
  "ttft_ms": 976.7496209999954,
  "validation": {
    "truncated": false,
    "words": 1,
    "valid_json": true,
    "exact_pass": true
  }
}
```

