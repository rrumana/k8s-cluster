# MetalLB operations

Chart 0.16.2 runs the controller and one speaker on each of the four Evas.
Only L2 advertisements are configured. FRR and frr-k8s are disabled, avoiding
unused BGP processes. The address pool and its interface selectors are unchanged.

Both binary versions come from the chart's `appVersion`; do not add independent
image tags to these values. In a multi-source Argo application, new values can
be reconciled before the parent application updates the chart version. During
this maintenance window that briefly paired 0.16.2 images with old HTTP probes,
causing speaker restarts. Recreating the pods after the new chart was confirmed
corrected the probes. Coupling image versions to the chart prevents that pairing
in future updates without changing the current rendered pod templates.

## Gossip-version boundaries

0.16.2 changes memberlist key derivation. Old and new speakers cannot exchange
gossip during a mixed rollout. The existing key was retained, both images were
cached and their CLIs checked on every Eva, and all old speakers were stopped
before starting the new version. Scheduling and Argo reconciliation were then
restored. Normal updates now use RollingUpdate with at most one unavailable
speaker. Review release notes for any future gossip incompatibility before
applying another version boundary.

For coordinated chart/image migrations, pause the child application before
changing both in Git. Confirm its chart target has updated before resuming it;
an image string or transient Healthy status alone does not prove the chart
transition is complete. During OnDelete maintenance, wait on actual pod
readiness rather than using `kubectl rollout status`, which only supports the
RollingUpdate strategy for DaemonSets.

## Metrics and verification

The chart's top-level Prometheus values enable HTTPS/RBAC metrics on port 9120
for the controller and all four speakers. The old per-component `metrics`
values did not enable these ServiceMonitors. The NixOS node firewall now allows
9120 instead of the retired 7472 port, represented in cluster-node commit
`f58c4bb` and applied sequentially without rebooting or changing kernels.
The chart uses the existing Prometheus service account's projected bearer token.

All five scrape targets are healthy. All eight LoadBalancer Service UIDs and
addresses, address-pool/L2-advertisement UIDs and specs, and pre-existing Secret
UIDs and contents were retained. The 35 existing LAN/Cloudflare transport and
TLS probes passed after migration. These unauthenticated route probes do not
replace application-specific login and data checks.

Private before/after evidence is on the administration PC under
`~/cluster-migration-state/metallb0162-20261106/`.
See the [release notes](https://metallb.io/release-notes/#version-0-16-2).
