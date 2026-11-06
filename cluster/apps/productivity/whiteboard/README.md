# Whiteboard collaboration server

The standard upstream `v2.1.2` backend image is pinned by digest and matches the
Nextcloud Whiteboard app version. Existing `whiteboard-jwt` credentials and
`https://whiteboard.rcrumana.xyz` remain shared with Nextcloud.

This deployment has no persistent volume. Whiteboard documents are retained
by Nextcloud and clients; the single backend keeps active collaboration state
in memory. A restart interrupts active collaboration sessions. The clients
must reconnect, and backend memory is not an independent document backup.

The release was qualified under the existing nonroot, read-only-root settings:
HTTP readiness, two JWT-authenticated WebSocket clients, an in-memory room
broadcast, and rejection of an invalid JWT signature. Production verification
also checks Secret identity and values. This does not replace an interactive
browser editing test.

Upstream: https://github.com/nextcloud/whiteboard/releases/tag/v2.1.2
