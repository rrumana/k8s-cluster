# Volsync

The controller and all mover images use the mirrored 0.17.0 release. The two
CRDs are updated before the controller, preserving their stored API version.
All 21 existing ReplicationSources remain paused while there is no independent
backup destination. Updating this operator does not resume those schedules.

The upstream chart's ServiceMonitor does not supply a bearer token, although
the controller requires one by default. This caused its earlier metrics scrape
to return HTTP 401. Metrics now retain TLS and use a NetworkPolicy to admit
only Prometheus pods in `monitoring` on port 8443. The policy is applied before
the controller's token checks are disabled. Other pods cannot scrape it.

Before reactivating backups, supply a permanent destination and perform an
actual backup and restore. Volsync 0.17 requires explicit privileged mode for
the Rsync-SSH mover; Rsync-TLS remains the upstream recommendation. Existing
paused configurations are retained for review when a target is available.
