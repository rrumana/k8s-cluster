# Public research tools

The researcher prefers depth and primary evidence over speed. “Recent” ML papers
default to the previous **six calendar months**, calculated in America/Los_Angeles
at request time. Original submission dates are filtered independently of revision
dates. Research continues while useful evidence remains. Individual fetches, provider
concurrency, cache size and public-network access remain bounded.

Tools:

- `research_context`: actual clock, default publication window and reading limits.
- `search_papers`: arXiv Atom API, original-date range, category/topic queries and
  pagination; at most 20 primary abstracts per response.
- `get_papers`: batch primary metadata/abstract retrieval, canonical-ID accounting,
  missing IDs and default-window eligibility.
- `read_paper`: arXiv HTML with offset/continuation, source hash and exact coverage.
  Large paper HTML has an 8 MiB bound and returned excerpts have a 24,000-character
  bound. Generic pages retain their 1 MiB bound. PDF parsing is not installed;
  PDF-only papers remain abstract-only and must be described that way.
- `trending_papers`: Hugging Face JSON API for discovery; community summaries are
  explicitly not primary verification and may include older papers.
- `search_public_web`: existing private SearXNG, with partial-provider status.
- `read_public_url`: existing public text reader, with structured fetch failures.

Successful responses are cached/deduplicated across concurrent requests, with
48 entries and a 16 MiB byte bound. arXiv requests are serialized with a three-second
interval after completion. Other provider groups are serialized with a one-second
interval. Search and metadata cache lifetime is five minutes; HTML excerpts reuse
a fifteen-minute text cache. The cache is ephemeral and contains public evidence;
reports and the per-task evidence ledger belong in the native workspace snapshots.
No account tokens, Kubernetes service-account token or database credential is added.

MCP errors distinguish not-found, access denial, rate limits, oversized content,
unsupported formats/encoding, timeouts and network errors. Retry-After seconds
are preserved where supplied. Existing private-IP/domain, pinned DNS, redirect,
TLS, request-size and credential-free fetch boundaries remain in force.

Provider adapters reference [arXiv's API manual](https://info.arxiv.org/help/api/user-manual.html)
and [Hugging Face's OpenAPI](https://huggingface.co/.well-known/openapi.json).

This is a research-tool improvement, not a claim that a closed-source deep
research harness has been replicated. Per-task evidence recording is currently
in the workspace and prompt; an enforced task-identity broker/report validator
and isolated PDF parser remain separate implementation work. The prompt cannot
prove claim entailment or enforce truthful final prose by itself. Long-run
context compaction, pause/resume/cancellation and end-to-end quality should be
qualified against the new serving backend after its cutover; no Spark/model load
test is part of this promotion.
