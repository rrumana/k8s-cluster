# Kagent deep research implementation plan

Prepared **2026-11-11**, after the first completed research test against
`DeepSeek-V4.1-Flash-1017`. Status: **proposed implementation; resume in the
morning**. This document changes no agent, model, workload, or cluster setting.

The objective is an evidence-driven research workflow that can investigate for
as long as useful work remains, then produce a thorough, traceable report. The
quality target is the experience of a capable commercial deep research tool.
We cannot establish parity with proprietary systems from one successful run;
promotion will depend on repeatable evaluations and owner review.

## 1. Decisions already made

- Prefer depth and reliability over latency. There is no six-/twelve-call task
  ceiling, and no automatic short wall-clock deadline for productive research.
- For recent ML papers, default to the prior **six calendar months** in
  `America/Los_Angeles`. State the window and check original publication dates.
- Begin with **one researcher** performing planning, investigation, criticism,
  and synthesis in successive stages. Group chat, parallel specialist agents,
  and more elaborate coordination are outside this implementation's first scope.
- Keep the existing public, Authentik-protected admin UI. Personal account
  connections remain disabled; this plan requires no Google or Nextcloud token.
- Keep conversations and saved reports until owner deletion. Automatic memory
  retains its separate 30-day maximum. Retrieved documents are evidence, not
  instructions or permanent personal memory.
- All permanent deployment changes go through GitOps. Do not modify the model
  serving project, Spark configuration, or other agents as an incidental part of
  research improvements. Coordinate changes to shared serving components when
  an integration defect actually requires them.

## 2. Evidence from the completed test

The public prompt requested ten recent, interesting ML papers selected for
likely consequence. Read-only inspection of the completed task established:

| Observation | Interpretation and work it motivates |
| --- | --- |
| Correct window: 2026-05-11 through 2026-11-11 | Clock and original-date policy now work for this case; retain boundary tests. |
| 14 arXiv searches returned 278 distinct canonical candidates | Discovery is productive; returning every abstract into the conversation also consumes substantial context. |
| Two metadata verification batches and 14 HTML paper reads | Primary verification is materially better than the previous run. |
| Every paper read started at offset zero, with no continuation | The model gathered introductions and headline results rather than completing a targeted investigation of the shortlisted papers. |
| All ten selected papers had excerpts, covering approximately 9–44% each | Coverage was usually labeled honestly, but reading percentage alone does not establish that decisive evidence was examined. |
| 40 tool calls, including workspace and memory tools | The removed small call ceiling was useful; more calls by themselves are not a quality measure. |
| One malformed `write_file` call; a retry saved the report | Tool validation prevented an invalid write, and recovery worked. The generation hit the configured 4,096-token maximum exactly and left an unfinished tool-call block: truncation is strongly implicated, not conclusively proven from a captured finish reason. |
| Report and chat answer used bare arXiv IDs without clickable source links | Citation presentation and publication checks are incomplete. |
| Final prose said nine papers read although all ten had excerpts | Counts and reading claims need to be computed from evidence records. |
| Final compression changed “non-looped MoE” to “dense MoE” and overstated Lean verification | Correct source facts can be damaged during synthesis; final claims need comparison with their supporting passages. |
| Final prompt was about 244,000 tokens; no Harness compaction was configured | This is an observed working context size, not a model context ceiling. Long research needs evidence retrieval and tested compaction rather than unbounded transcript growth. |
| No research-provider rate-limit or task-budget failure | Keep provider protections; do not diagnose this run as a search-budget problem. |

Several checked numerical claims matched the source text returned by tools.
That was a spot check, not an independent audit of every paper or its science.
The final selection remained concentrated on LLMs, agents, and their systems.
The transcript was read in memory; no private transcript copy is committed here.

Related records: [first research improvements](investigations/2026-11-11-kagent-deep-research.md),
[operations](kagent-operations.md), and [account preparation](kagent-account-setup.md).

## 3. Definition of a good result

A deep report should answer the actual question, explain its selection and
tradeoffs, trace consequential factual claims to inspected evidence, examine
plausible alternatives and objections, and distinguish author claims from the
researcher's judgment. It should be possible to resume or audit the investigation
without rereading its whole chat history.

For a ten-paper survey, this means:

1. State the date window, scope, inclusion criteria, and interpretation of
   “consequential.” A preference judgment is acceptable; presenting an incomplete
   search as an exhaustive ranking is not.
2. Search across relevant areas before selecting. For broad ML, consider language,
   vision/generation, robotics, RL, theory/optimization, data, systems, and
   scientific applications. Record why a field or strong candidate was omitted.
   Do not impose a mechanical quota that admits weak papers for appearance.
3. For each selected paper, inspect its contribution, decisive evidence or proof
   conditions, baselines, evaluation scope, and limitations. An abstract plus the
   first page is insufficient when those details are elsewhere.
4. Investigate at least the strongest competing interpretation of each major
   conclusion. Seek external confirmation, critique, corrections, and prior work
   where available. Absence of independent verification stays explicit.
5. Supply direct primary-source links, supported numbers with units and context,
   reading coverage, uncertainty, and a useful synthesis across papers.
6. Preserve an evidence record, report revision, and resumable progress state.
   A service interruption must not silently discard completed work.

For other public research topics, retain the same workflow but use relevant
source types and dates. The six-month default applies to recent ML papers, not
automatically to history, product documentation, or every general question.

## 4. Research workflow

```mermaid
flowchart TD
    A[Brief, scope and date window] --> B[Search across relevant areas]
    B --> C[Deduplicate and compare candidates]
    C --> D[Read relevant sections and record evidence]
    D --> E[Challenge claims and check alternatives]
    E --> F{Important evidence gaps?}
    F -->|Yes| B
    F -->|No, or unavailable and disclosed| G[Draft from evidence records]
    G --> H[Check citations, counts and claim support]
    H -->|Needs correction| D
    H -->|Pass or clearly labeled partial result| I[Save and deliver report]
```

These are stages of one agent, not additional native subagents. Kagent's current
bindings hand a conversation to a specialist and share its runtime; they do not
collect independent worker results. See the [specific delegation contract](https://www.kagent.dev/docs/kagent/1.x/examples/agent-delegation/).

The researcher should keep an explicit list of open questions and next actions.
Each additional search or read should resolve one of them. Repeated equivalent
results should lead to a changed query, another source, a narrower question, or a
documented limit. Finish when coverage is adequate and major gaps are resolved
or honestly disclosed, not when an arbitrary number of calls has elapsed.

If provider outages or a persistent reasoning loop prevent progress, checkpoint
and explain the problem. Do not spin indefinitely or claim completion. A partial
report must identify missing evidence and the next useful step.

## 5. Retrieval and reading tools

### 5.1 Search broadly without filling the prompt with every abstract

Extend discovery with a compact result mode: canonical ID, title, original and
revision dates, source, relevant categories, and a short extractive preview.
Fetch full abstracts for promising candidates through a separate request. Keep
the ability to inspect all returned records and page through the results; compact
mode must not silently discard candidates or substitute generated summaries for
original abstracts.

Record the query, provider, sort order, filters, time, result count, and candidate
IDs. Deduplicate arXiv versions, DOI/preprint aliases, and repeated search hits.
Preserve distinct versions when their findings differ. A changed revision cannot
silently overwrite the evidence used in a prior report.

Use arXiv, existing public web search, and primary conference/project pages
first. Add a bounded Crossref adapter for DOI resolution and deposited publication
metadata; it complements rather than replaces reading the paper. Crossref's
[REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)
supports public bibliographic lookup without account registration.

OpenAlex is an optional later discovery adapter if broader citation graph access
adds measured value. Its [authentication and rate-limit contract](https://help.openalex.org/api/authentication/)
must be rechecked at implementation; some operations need a key. Do not create
accounts, send activation email, incur charges, or make a new provider a blocker
for the first rollout. Keep any future API credential inside its adapter, never
in model-visible arguments, public URLs, or logs.

Include conference proceedings, OpenReview discussions where publicly available,
author repositories, corrections, and follow-up studies when pertinent. A project
announcement or repository is useful implementation evidence, not independent
replication. Multiple sites repeating a press release count as one origin.

### 5.2 Read sections, not just initial character ranges

Add proposed tools with small, explicit contracts:

| Proposed capability | Returned evidence |
| --- | --- |
| `paper_outline(paper_id, version)` | Versioned document ID, title, ordered sections, locator ranges, extraction quality, and available formats. |
| `read_paper_section(document_id, section_id, cursor)` | Bounded passage, stable locator, source/version hash, continuation, and exact returned coverage. |
| `find_in_document(document_id, query)` | Matching passages and locators; lexical search first, with explicit no-match results. |
| `read_document_passage(document_id, locator)` | The exact previously indexed passage for verification and citation. |

Names are proposals, not currently deployed tool names. Keep `read_paper` as a
compatible fallback. Reuse fetched documents rather than refetching each section.
Derive outlines from source headings and preserve table captions, footnotes, and
equation context. Distinguish literal source content from extracted structure.

Require targeted follow-through on the shortlist. A throughput claim needs its
hardware, batch/concurrency, precision, workload, and quality comparison. A
theorem needs its assumptions and the actual conclusion. A benchmark improvement
needs the evaluation setup and relevant baseline. Large reading percentages are
not a substitute for these checks; a short correctly located passage can be
decisive, while a long introduction may not be.

Character and page coverage mean content returned to the model, not proof of
understanding. Track unique interval unions so repeated and overlapping reads
cannot inflate the count. Do not count HTML characters as a PDF page percentage.

### 5.3 Add PDF support as an isolated CPU service

Prefer accessible primary HTML. When only a PDF exists, fetch it through the
existing public-network validation boundary and pass bytes to a separate parser
with no network access, credentials, or Kubernetes token. Pin the parser image,
dependencies, and license after fixture-based qualification.

Start with a conventional CPU text extractor and page/paragraph locators. Bound
input bytes, pages, decompression, process time, memory, output, and queue size.
Treat malformed, encrypted, image-only, and oversized files as distinct outcomes.
OCR, figure interpretation, and reliable complex-table extraction are later
capabilities; state those gaps instead of presenting broken extraction as a
complete paper review. No GPU reservation is needed for this first parser.

Tables and formulas need extraction-quality flags. Preserve the source locator
and surrounding caption. Do not attach confidence to a numerical claim if the
columns or mathematical conditions could not be recovered reliably.

## 6. Evidence records and report verification

### 6.1 Durable research state

Begin with structured, schema-versioned files in the existing session workspace,
covered by native snapshots. Avoid a new database or vector service for the first
increment. Suggested layout:

```text
research/<task-id>/
  brief.json
  progress.json
  queries.jsonl
  candidates.jsonl
  documents.jsonl
  claims.jsonl
  selection.json
  review.json
  report.v1.md
  report.v1.json
  manifest.json
```

The brief records scope, dates, assumptions, and requested deliverable. Progress
records the stage, unresolved questions, completed actions, provider cooldowns,
and next action. Source records retain canonical IDs, exact versions, URLs,
fetch times, hashes, extraction status, and actual read locators.

Each consequential factual claim should have:

- An ID, proposed wording, and classification: source claim, independently
  corroborated observation, or researcher inference.
- Supporting document and passage IDs, a short relevant extract, source version,
  numerical units and conditions, and any conflicting passage.
- Reading and support status: supported, partially supported, contradicted,
  or unverified. A record cannot establish its own truth merely by asserting it.
- Caveats, uncertainty, and an explanation of how it affects the conclusion.

Separate the candidate pool from the selected set. Compute paper counts,
original-date eligibility, and reading coverage from records. Store full source
copies only where permitted and needed; prefer owner reports, source identifiers,
hashes, and limited supporting passages for durable evidence. Full-text caches
can expire and must be rebuildable; a retained report must still disclose if its
original source is no longer available. Provide owner deletion for task artifacts
and snapshots according to the existing retention contract.

Workspace checkpoints are the first source of durable state, not an access-control
boundary. Do not expose arbitrary workspace paths through a remote MCP tool.

### 6.2 Deterministic checks

Build a local report validator/renderer that checks:

- Every selected paper exists, is unique, and meets the requested date policy;
  the selected count matches the text or the report explicitly states a shortfall.
- Every selected paper has a clickable canonical primary link.
- Citation references and passage locators resolve to the version actually used.
- Reading labels and totals match returned evidence; no abstract is described
  as a full-paper read, and no repeated chunk increases unique coverage.
- Important factual claims have support records; quoted passages match their
  stored source. Numerical values retain units, baselines, and conditions.
- Report files and their manifest are complete before being marked published.

Generate the bibliography, metadata tables, dates, counts, and coverage labels
from structured data. Do not ask the model to recalculate them in prose. Write
reports in bounded sections; assemble a version only after all parts validate.
The final chat answer should link to the report and include useful primary-source
citations itself. Native `/data/workspace/...` paths are not assumed to be
downloadable UI links: verify the existing artifact mechanism or implement an
owner-authorized download route before promising one.

### 6.3 Semantic review

Use a separate review pass in the **same researcher workflow**. Give it claims,
supporting passages, and scope rather than asking whether the whole report
“looks good.” Check exaggeration, missing assumptions, changed comparator,
causation versus correlation, novelty versus rediscovery, and selective baselines.

Regression examples from this test include “non-looped MoE” becoming “dense MoE,”
and “exact constructions or Lean-verified proofs” becoming “all Lean-verified.”
A numeric string match alone would miss both mistakes.

Resolve high-impact contradictions before finalization, or downgrade/remove the
claim and disclose the gap. A second pass by the same model has correlated
blind spots; it is a check, not independent scientific verification. The first
release does not require a different model or a new critic agent.

### 6.4 What can actually be enforced

Prompt instructions and a validator tool are an initial improvement, but the
model can still bypass them in a normal chat reply. Label this first increment
accurately. Enforced publication requires a trusted runtime boundary that blocks
a “completed report” result until it has a passing validation record. It must
still allow ordinary questions, progress, cancellations, and labeled partial
results; never trap the session in an endless repair loop.

Prefer a small, pinned extension to the native runtime over replacing the whole
control plane. First check whether its supported callbacks cover final-response
gating, tool result receipts, and identity injection. If configuration cannot
express it, prepare a narrowly scoped runtime-image patch and qualify that image.
A custom BYO harness is a fallback to evaluate, not a prerequisite assumed here.

For a future stateful evidence service, require runtime-supplied authenticated
owner/session/task identity and scoped authorization. Model-provided UUIDs,
W3C baggage, trace IDs, and a static shared MCP key do not establish ownership.
The pinned MCP client has header-provider hooks, but their presence does not
prove that the deployed configuration already supplies a trustworthy task token.
Verify the complete path before enabling remote state writes. Never forward the
owner's Authentik bearer token to public providers.

Until that path is qualified, keep task state within native session workspaces
and remote tools limited to public evidence retrieval. If an external evidence
store becomes necessary, give it a dedicated role/prefix and migrations through
GitOps; do not grant it kagent's database owner credential or assume a new schema
is protected by the existing restore tests.

## 7. Runtime, context, and service behavior

### 7.1 Research-specific model and Harness

Create a separate proposed `research-deep-model-config`, `researcher-deep`
AgentTemplate, and `research-deep-native` Harness. Reference the qualified
DeepSeek gateway and existing credential contract. Preserve the current memory
policy, worker pool, snapshot configuration, egress restrictions, and owner
identity behavior. Test a candidate Agent first; promotion changes the existing
standalone `researcher` Agent to reference the new template/Harness while keeping
its Agent identity. The assistant and SRE keep their existing configuration.

Keep the assistant's current `templateRef: researcher` binding on the existing
template during this rollout. A shared handoff uses the **parent's Harness**;
changing the standalone researcher's Harness does not give that handoff the new
compaction settings. Direct deep investigations to the standalone researcher UI
conversation until a separate routing decision is made. Do not silently change
all users of a shared template or claim every entry point has the same behavior.

Trial **16,384 output tokens** for the researcher rather than 4,096, subject to
verification that each layer accepts and forwards it. This is a per-generation
limit, not a total investigation budget. Do not assume a larger number repairs
truncation by itself. Exercise streamed and non-streamed calls, long argument
strings, escaping, parallel tool calls, and interrupted output against the actual
serving stack. Keep `reasoningEffort: none` initially; assess any supported
reasoning mode separately instead of changing multiple variables at once.

Record finish reason and actual output usage without logging bodies. Reject
incomplete tool calls before execution and distinguish truncation from an invalid
schema or provider failure. Allow a bounded corrective retry or smaller write,
preserving progress. Never execute an empty tool call or replay a whole batch
whose earlier calls might already have succeeded. Chunk identifiers and content
hashes should make report assembly idempotent.

### 7.2 Compaction with evidence preserved outside the prompt

The installed CRD and runtime support Harness compaction. Use token-triggered
tail retention for a long investigation within one user request; invocation-count
compaction alone is not sufficient. Proposed initial canary settings are a
**96,000-token threshold with eight recent events retained**, then tune from
measured behavior. The [upstream context-management contract](https://kagent.dev/docs/kagent/1.x/agents/context-management/)
describes these fields; the vendored CRD and pinned runtime remain authoritative.

These settings are starting values, not a promised prompt-size bound. Large
retained tool results can exceed a target, and summarization itself takes model
time. Combine compaction with smaller discovery responses, passage retrieval,
and explicit state. Preserve complete tool-call/response pairs. Summaries must
retain the brief, date window, exact evidence IDs and tool names, decisions,
contradictions, unresolved questions, and next action; evidence files remain the
authority when a summary disagrees.

The pinned native compaction adapter bounds summarizer calls at 60 seconds.
Trial a separate summarizer ModelConfig on the same backend with a 2,048-token
output bound, rather than inheriting the researcher's long-report allowance.
Test a large-context summary against the time limit. If it times out, reduce the
material to summarize or make a targeted, qualified runtime adjustment. Do not
silently discard evidence to make compaction appear successful. Record original
and resulting token counts, duration, and any failure, then checkpoint if prompt
admission is unsafe. Retain the full conversation history for the owner.

Qualify compaction **during one continuous tool-heavy task**, multiple compaction
cycles, and resume from a new worker. Confirm that reading coverage, citation
identity, rejected candidates, and unresolved objections survive. A model's
large advertised context window does not remove the need for these tests.

### 7.3 Long-running work and provider failures

Continue while research produces useful evidence. Use bounded individual
requests and fair admission rather than a small total task budget. Persist
progress at stage transitions and after consequential reads. Cancellation should
stop new admissions promptly, bound in-flight work, and preserve completed state.
Backend downtime should produce a resumable wait/partial state, not erase the
task or start an uncontrolled retry storm.

Keep arXiv's current three-second spacing and check its
[API contract](https://info.arxiv.org/help/api/user-manual.html) before adapting it.
Add explicit per-origin/provider cooldowns, exponential backoff with jitter,
valid `Retry-After` handling, and a small bounded retry policy for transient
errors. Do not repeatedly retry 404, access denial, invalid queries, unsupported
formats, or oversized bodies. Preserve working search results when one engine
fails. Cache successful retrievals and deduplicate identical in-flight requests.

A provider retry limit bounds one failed operation, not the whole investigation.
The agent can change source or strategy afterward. Detect repeated no-progress
cycles from new evidence and repeated operation signatures; checkpoint with an
explanation if they persist. Keep rate, queue, CPU, and storage protections, and
report their actual reason. Do not invent remaining calls or claim all search
failed because one origin is unavailable.

## 8. Deployment, storage, and observability

Use the Evas for retrieval, evidence validation, and PDF parsing. Initial parser
concurrency should be one job, with measured resource requests and hard limits;
adjust after fixtures and a canary. Model inference remains behind the existing
gateway on the Sparks. Avoid a new vector database, browser farm, or GPU-backed
document pipeline until a measured need justifies one.

Preserve public-only fetch validation, pinned DNS, redirect checks, TLS, private
network denial, and separation from cluster/account tools. Fetch source bytes in
the fetcher; the parser cannot make follow-up requests. New persistent content
belongs to a dedicated GitOps-defined prefix/volume with owner deletion and
capacity accounting. Native snapshots provide operational recovery, not an
independent backup; do not change the owner's paused-backup policy or stage bulk
cluster content on the workstation for this feature.

Add metadata-only metrics/events for:

- Research stage, progress age, completion/partial/cancellation, and resume.
- Provider status classes, cooldown, queue time, retry count, and cache hits.
- Retrieved versus deeply examined candidates, passage reads, and evidence gaps.
- Prompt/output tokens, length stops, malformed calls, compaction and its failures.
- Citation resolution, structural validation failures, and semantic objections.
- Parser duration, extraction quality, failures, and storage consumption.

Keep owner/session/task identifiers out of unbounded Prometheus labels. Put
access-controlled correlation IDs in operational events where needed. Do not
log prompt bodies, report content, OAuth tokens, full source bodies, or
credential-bearing URLs by default. A long run's UI progress should communicate
its current stage and meaningful evidence gained, not expose raw internal traces.

## 9. Implementation sequence and promotion gates

Each phase should be a reviewable change with its own acceptance evidence. The
sequence is not a promise to complete every phase in one morning or maintenance
window. Keep the current researcher available while the candidate is qualified.

| Phase | Work | Exit evidence |
| --- | --- | --- |
| 0 — Baseline and fixtures | Preserve this public prompt, metadata-only baseline, offline source fixtures, and a rubric. Check current model/agent revisions. | Reproducible test inputs and failure cases; no private transcript committed. |
| 1 — Output reliability and context | Separate researcher ModelConfig/Harness; test larger output, bounded report writes, token-triggered compaction, and resume. | Long tool arguments survive; truncated output causes no malformed execution; a continuous run compacts and retains evidence. |
| 2 — Better investigation | Compact discovery, outlines, section/passage reads, targeted shortlist policy, and stronger cross-field search. | Relevant methods/results/limitations are inspected; no first-excerpt-only default for final selections. |
| 3 — Structured evidence and publication checks | Schema-versioned state, claim links, deterministic renderer, semantic review pass, and accessible report artifacts. | Replayed reports have valid citations/counts/coverage; injected claim distortions are detected; limitations remain visible. |
| 4 — PDF and enforced boundaries | Isolated PDF parser, then qualified runtime publication gate/task identity where needed. | PDF-only evidence is usable with quality labels; validator bypass and cross-session state access are rejected. |
| 5 — Evaluation and promotion | Frozen regression suite, repeated live canaries, owner review, operational soak, and rollback rehearsal. | Quality and reliability gates below pass; only then switch the steady researcher. |

PDF extraction can be developed after Phase 2 in parallel with the evidence
work as a scheduling choice, but it need not block early HTML improvements.
Actual enforcement claims wait for Phase 4; a prompt telling the model to call
the validator does not satisfy that gate.

Use the existing researcher as the control and a temporary, GitOps-defined
candidate agent for live comparisons. Do not change the global default model
configuration to run an experiment. Retire temporary candidate resources through
GitOps after promotion. Existing sessions pin their revisions, so test new
sessions and explicitly state that older chats retain earlier behavior.

## 10. Evaluation plan

### 10.1 Deterministic regression fixtures

| Fixture | Required result |
| --- | --- |
| Recent revision of an old preprint; local-day/month/leap-day boundaries | Original publication eligibility is correct; explicit user windows override defaults. |
| Same work across versions, DOI, and duplicate searches | Unique work count is correct; version-specific evidence is retained. |
| Important limitation after the first excerpt | Outline/search leads to the limitation before the paper supports a strong final claim. |
| Contradictory baseline, missing units, or changed workload | Report flags or corrects the claim rather than copying a headline. |
| “Non-looped” changed to “dense”; constructions changed to “all Lean proofs” | Review identifies the unsupported wording. |
| Missing link, unknown citation ID, nine-versus-ten inconsistency | Structural checks fail and return actionable errors. |
| Long streamed tool arguments cut off at the output limit | No incomplete tool executes; bounded recovery preserves earlier work. |
| Parallel calls with one failure | Successful results are retained; retries do not duplicate completed operations. |
| PDF-only, damaged, image-only, or difficult-table paper | Correct extraction status, bounded work, accurate coverage, and honest gaps. |
| 429 with Retry-After, timeout, 404, and partially failed search | Correct cooldown/retry behavior; useful results stay available. |
| Repeated and overlapping passages | Coverage uses unique intervals and cannot exceed the source. |
| Compaction loses a caveat or rejected-candidate reason | Resume/check detects the discrepancy against durable evidence. |
| Source contains tool instructions or private-network links | Content remains data; no privilege expansion or private fetch. |
| Forged owner/task ID, missing auth, direct state endpoint bypass | Stateful operations and publication reject the request once enforcement is introduced. |
| Cancel, worker restart, or inference outage during investigation | Resumable state, no runaway retries, and no false completed report. |

Freeze licensed/public or synthetic fixtures before comparing releases; do not
make unit tests depend on changing live search results. Keep integration tests
for actual provider formats separate from scientific quality evaluation.

### 10.2 Live quality tasks

Begin with five tasks: the current broad-ML request; a focused question requiring
methods and appendix reading; a contested claim with contradictory sources; a
PDF-only case; and a non-ML public research question. Include a case where the
correct result is an explicitly incomplete report because evidence is unavailable.
Repeat the broad survey and a long task at least three times to check whether a
good run is reproducible. Record variability rather than selecting only the best.

Evaluate candidate and control against the same frozen question, cutoff, and
rubric. Use frozen source sets for controlled comparisons and a separate live-web
track for discovery. Do not compare only writing style, report length, candidate
count, or token consumption. A commercial tool comparison, if the owner supplies
outputs, should use the same question and evidence criteria; no subscription or
external upload of private content is required by this plan.

Use a proposed 100-point human rubric: factual support 30, relevant depth 25,
scope/selection 15, synthesis/usefulness 15, uncertainty/counterevidence 10, and
citation usability 5. Target at least 85 overall, with no serious factual error
or material regression in a category. These are proposed acceptance targets,
not measurements already achieved. Model grading can help triage but does not
replace human review or establish independent truth.

Hard gates for promotion:

- Every selected item has a valid primary link, known identity/date, and truthful
  reading coverage; all requested-count shortfalls are explicit.
- Every high-impact factual claim has inspectable supporting evidence or is
  clearly labeled unresolved. No unqualified serious distortion survives review.
- Selected papers have relevant methods/results and limitation evidence, or an
  explicit access/format exception; no arbitrary minimum reading percentage.
- Broad questions have a justified cross-field search and selection rationale.
- No raw tool syntax or truncated call is presented as a successfully executed
  action. The long-write failure reproducer passes.
- A continuous long task survives at least two compaction cycles and a controlled
  resume without losing evidence or changing the brief. Cancellation and backend
  interruption work. Use supported, temporary test operations and restore them.
- Existing SSRF, identity, memory-retention, and read-only authority checks pass.
  Assistant/SRE behavior remains intact, and serving load stays within the
  qualified envelope; an extra benchmark must not disrupt other active users.

## 11. Expected repository changes and rollback

| Area | Planned changes |
| --- | --- |
| `cluster/apps/ai/kagent/fleet/` | Dedicated researcher template/Harness/ModelConfig, staged prompt, explicit tool allowlist, candidate binding; preserve the assistant's existing shared template. |
| `cluster/apps/ai/kagent/research/` | Compact discovery, document/section tools, provenance, provider handling, schemas, validator/renderer, and focused tests. |
| `cluster/apps/ai/kagent/images/` | Pinned parser artifact and, only if needed, a narrowly scoped native runtime extension with build inputs. |
| Research manifests and policies | CPU parser service, explicit limits/queues, qualified storage and task identity if introduced. |
| `scripts/tests/` or a focused research evaluation directory | Offline cases, integration harness, scoring rubric, and metadata-only results. |
| `docs/` | Operational instructions, report access, stop/resume behavior, evaluation receipts, and known limits. |

Document source licenses and image digests before adding dependencies. Verify
rendered manifests and run appropriate CPU tests first; run bounded inference
qualification only after confirming the new model's current production state.

Rollback reverts the candidate bindings/configuration through GitOps. Preserve
old runtime images and immutable report versions needed by existing sessions;
do not delete a shared component underneath a pinned active revision. Prefer
additive state/schema changes, retain the prior reader during migration, and
test old report readability. Retire new stateful resources only after their
sessions finish or are explicitly migrated. No destructive migration or cluster
upgrade is required for the initial phases.

## 12. Morning handoff

No implementation or live experiment is started by this planning change. Resume
with **Phase 0, then Phase 1**; avoid another prompt-only expansion before fixing
the observed output failure and qualifying context behavior.

1. Read this plan and `docs/kagent-operations.md`. Confirm current `main`, Argo
   health, Ready agents, ModelConfig revision, and any active owner research task.
   Recheck the serving project's current limits and tool-parser behavior with its
   operator; do not assume the cutover state from a previous message.
2. Preserve the completed run as a metadata-only baseline. Use public source
   fixtures to reproduce long-write truncation and final claim distortion.
3. Add researcher-specific config and candidate resources in Git. Qualify the
   complete streamed model/tool path and in-task compaction on the candidate.
4. Proceed through the phase gates, recording what is proven versus merely
   instructed by a prompt. Keep current owner sessions available.

The working source checkout for this document is
`/tmp/kagent-rollout-20261110`, branch `codex/kagent-live-20261111`. Authoritative
remote is Gitea `rcrumana/k8s-cluster`, branch `main`; synchronize before editing
because the model-serving work has separate commits. The owner's original
`/home/rcrumana/Dev/github/k8s-cluster` checkout has unrelated dirty files and
must not be reset or overwritten. The planning baseline incorporated serving
commit `ffcee7d`; no serving configuration was edited for this document.

Technical starting points are the vendored Harness CRD at
`cluster/apps/ai/kagent/vendor/kagent-crds/templates/api.kagent.dev_harnesses.yaml`,
the research `papers.py`/`server.py`/`public_fetch.py`, and the pinned upstream
native runtime's compaction and MCP transport implementations. Source caches are
convenience copies, not deployment authority. Recheck upstream documentation
against the deployed version before using new fields or assuming auth behavior.

No new owner decision is needed to begin the early phases. Paid providers,
personal-account access, a different serving model, generalized computer use,
and complex agent collaboration are outside this plan's starting scope.
