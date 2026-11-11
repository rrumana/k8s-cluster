# Local model gateway

LiteLLM 1.108.1 uses the standard upstream image, cached in Harbor and pinned
by digest. Its vendor signature was verified with the signing key pinned in
the upstream release notes. The previous `gpt-5.4-patch7` image was also an
upstream image; there is no local patch to rebuild.

Two replicas run on separate Evas, with four workers each and the existing
6 GiB memory limit. The shared master key and backend key remain in Vault via
External Secrets. This gateway has no database, database-managed keys, shared
rate-limit store, or response cache. OpenWebUI owns its own application data.
Adding those gateway features would require a separate persistence and
migration plan.

The bundled model catalog avoids an Internet fetch during startup; catalog
updates arrive with the next image update. This is not a blanket offline mode:
configured model requests still reach the local TensorFold service. The only model
alias is `DeepSeek-V4.1-Flash-1017`, and `reasoning_effort` is explicitly forwarded.

HTTP readiness and liveness probes replace the previous TCP socket checks.
The startup probe allows up to six minutes for initialization before liveness
can restart a container. These probes check the proxy process, without spending
model tokens; the separate DeepSeek inference alert checks backend availability.

Before rollout, an isolated preview with outbound traffic denied verified model
discovery, chat, streaming, tool calls, JSON mode, effort forwarding, invalid-key
rejection, and HTTP health probes. A second private preview used the production
model configuration and four workers to verify real local inference and
streaming, with no container restarts. Evidence and the previous deployment are
retained on the administration PC under
`~/cluster-migration-state/litellm1081-20261106/`.

References: [release and signing key](https://github.com/BerriAI/litellm/releases/tag/v1.108.1),
[health probes](https://docs.litellm.ai/docs/proxy/health), and
[bundled catalog option](https://docs.litellm.ai/docs/proxy/outbound_requests).
