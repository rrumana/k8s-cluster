# Research follow-up: six-month discovery and depth

The owner selected a six-calendar-month default for “recent” ML papers and prefers
thoroughness over speed. The restrictive six-call prompt guideline was removed;
no replacement small task-call ceiling was introduced. Research should continue
while productive and requested, preserving progress and an evidence ledger in
workspace files, respecting provider pacing and owner cancellation, and reporting
honest gaps instead of filling a quota with title-only guesses.

The public MCP service now has seven tools: research_context, search_papers,
get_papers, read_paper, trending_papers, search_public_web and read_public_url.
Primary arXiv search filters original dates, supports relevance/date ordering,
pagination and batches of 20 abstracts. Metadata records distinguish publication
and revision, canonical IDs, missing papers and reading coverage. Hugging Face
uses its JSON paper API instead of large or guessed HTML index URLs. Paper HTML
can be read in bounded chunks with exact character coverage and a source hash.
PDF parsing is not installed; the policy explicitly forbids claiming PDF/full
paper review when only an abstract or excerpt was returned.

Caches deduplicate successful provider reads and are bounded to 48 entries/16 MiB.
Provider groups are serialized and paced; SearXNG partial failure stays usable.
The public-network/pinned-DNS/TLS/redirect controls remain. Generic pages retain
a 1 MiB cap; the fixed-ID arXiv HTML reader has an 8 MiB cap. Only the research MCP
Pod's memory limit and MCP timeouts were expanded. No model-serving files or Spark
configuration were edited.

Validation: 22 unit/regression tests pass, including six calendar months and leap
day handling, original-date versus revision-date filtering, time-zone boundaries,
identifier/DTD rejection, caching, missing IDs, partial search results, excerpt
continuation, and error-code preservation over MCP HTTP. Server-side manifest
dry-runs passed. CPU-only live MCP requests passed for the current window,
primary date-filtered results, Hugging Face JSON discovery, and a 1,000-character
excerpt from a 115,170-character arXiv HTML paper. Live reproduction distinguished
BODY_TOO_LARGE from NOT_FOUND for the prior Hugging Face failures. No inference
request was sent for this validation.

The three agents are Ready; kagent-research/kagent-fleet are Synced/Healthy and
RemoteMCPServer/public-research discovered all seven tools. End-to-end deep
research quality, long-run context compaction, model downtime/resume, PDF parsing
and an enforced task-identity report/budget broker remain work after the separate
DeepSeek serving cutover. Workspace/prompt evidence accounting is not claimed to
be an enforced semantic verifier.

The account guide remains [docs/kagent-account-setup.md](../kagent-account-setup.md).
It prepares owner credentials; account connectors/callbacks are still disabled.
The Google client and Nextcloud app credential still require owner preparation.

Delegation clarification: kagent 1.0 shared templateRef bindings hand off the
conversation within the parent's Actor/Harness. The current assistant routes to
research/SRE, but does not collect independent specialist reports automatically.
A coordinator/group workflow needs additional orchestration and controlled context
sharing. The assistant's prompt/description now reflects that distinction.
