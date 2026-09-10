# GLM adaptive/transplant tuning

See [operator notes](../../../ai-glm-tuning.md) for pins, memory budgets,
limitations and qualitative answer review. Same corpus hash as the original
three-model comparison; native low reasoning, temperature zero, C1/C4,
one repetition, 4096 total output cap. Results are not a general quality ranking.

- `adaptive.json`: 16 requests, fixed 11.5 GiB KV, 500K context ceiling,
  adaptive 2/4/7 verification, stock target weights.
- `ablit.json`: same profile with pinned donor `o_proj` transplant enabled.
- `*-hosts.json`: sampled OS memory/swap/PSI during the matching short tests.

The first attempted 490K capacity run ended with Node/undici
`UND_ERR_BODY_TIMEOUT` (300-second stream body idle limit), despite a 900-second
AbortSignal. It has no successful answer receipt and must not be counted as a
capacity pass. Neither GLM pod restarted. Subsequent capacity tests use native
HTTP, an explicit total deadline, and a new recorded prefix tag so the failed
attempt's cached work is not called a cold success.

Raw SSE and the continuous host observer are retained locally under
`/tmp/glm-tuning-20260910` and `/tmp/glm-tuning-20260910-hosts.jsonl`.
