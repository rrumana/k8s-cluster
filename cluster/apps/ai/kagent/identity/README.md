# Admin identity boundary

Kagent uses a confidential Authentik OIDC client, PKCE, verified email, and an
application policy bound to the owner's stable Authentik UUID. It does not admit
all platform administrators. The strict callback is
`https://agents.rcrumana.xyz/oauth2/callback`. The existing MFA/passkey flows stay
in force. No work Slack or other messaging bridge is configured.

OAuth2 Proxy validates issuer, audience, signature and expiry, strips incoming
identity credentials, and forwards its verified ID token to the UI. Kubernetes
NetworkPolicy isolates the UI and controller; the UI applies an exact gRPC-Web
RPC allowlist. Management API writes, standalone execution and the public MCP
endpoint remain blocked. The controller's trusted-proxy mode alone does not
validate signatures and must never be directly exposed.

Conversation/session expiry is disabled. Authentication cookies and refresh
tokens have separate bounded lifetimes and do not control conversation retention.
Public exposure follows negative authentication and backend-bypass tests.
