# Gateway API CRDs

The cluster owns the standard Gateway API bundle separately from Linkerd and
Cilium. The exact upstream v1.5.1 standard install bundle is vendored without
edits from https://github.com/kubernetes-sigs/gateway-api/releases/tag/v1.5.1.
SHA-256: `751002b3b91a87f7ae3bd2517c79a47a8d7ed6702901808a1cf9bd97d284f9b8`.

Use server-side apply; disable Argo's client-side apply migration for these large
schemas. Resources are protected from pruning/deletion. The bundled admission
policy prevents accidental downgrade or experimental-over-standard replacement.
Linkerd's `enableHttpRoutes` remains false. Existing TCPRoute CRDs are outside
this standard bundle and remain untouched.

Before adoption, the four existing GatewayClass/Gateway/HTTPRoute specs passed
validation against the v1.5.1 schemas. Existing stored versions are retained in
the new CRDs, including TLSRoute v1alpha2 (not served by the new bundle). There
were no existing TLSRoutes, TCPRoutes or ReferenceGrants to migrate. This fixes
unmanaged legacy CRDs labeled v0.5.1 that had permissive, incomplete schemas.
Do not downgrade these CRDs as a runtime rollback step.
