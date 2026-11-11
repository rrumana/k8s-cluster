# Vendored kagent and Substrate 1.0.0

These six charts are the published OCI packages downloaded on 2026-11-10 UTC.
They are staged source; this directory does not itself register an Argo Application.
Do not enable releases before the runtime, recovery, and identity checks pass.

| Chart | OCI registry | Manifest digest |
| --- | --- | --- |
| kagent | ghcr.io/kagent-dev/kagent/helm/kagent | sha256:5681c815c5e0ef7b14844bb6826708f25d0139ad4e51768b0cd417f4642623b5 |
| kagent-crds | ghcr.io/kagent-dev/kagent/helm/kagent-crds | sha256:847d26d3c088914a518e87d6045e5fe6c76b7910e284dec8f8ecebb5d6445186 |
| substrate | ghcr.io/kagent-dev/substrate/helm/substrate | sha256:2098ad8f79e8d00ffe5647286745ed1bf65531ce0b930175d83c8645345ac546 |
| substrate-crds | ghcr.io/kagent-dev/substrate/helm/substrate-crds | sha256:2d1b331c4774dcb88d2d5ebcb017b294a43b4bfb5abeca719534bbc73c14c8d4 |
| substrate-podcert | ghcr.io/kagent-dev/substrate/helm/substrate-podcert | sha256:b21ec973ad28c9a417ce7167269bdf403a338ce96ff72cd422b5da987f9247cd |
| substrate-atelet | ghcr.io/kagent-dev/substrate/helm/substrate-atelet | sha256:d1f92b24afe45c34b87f56446fb450f46c3e13869951df475867c7096ddf403f |

Local packaging changes:

- UI can enforce an exact RPC allowlist and disable the public MCP path. The
  optional controller self-MCP RemoteMCPServer can be omitted independently.

- Separate atelet supports a credential-provider init image and a projected
  registry Secret. The executable stays in a Pod emptyDir, the read-only Harbor
  credential stays in a Secret volume, and neither is mounted into actors.

- Substrate component images accept an optional `image.digests` map, used to
  pin each mirrored runtime artifact independently. Original version labels remain.
- The four gVisor asset URLs point to the verified, private retained S3 bucket;
  their upstream SHA-256 values and enabled runtime versions are unchanged.

- Substrate, atelet, and podcert accept `nodeSelector` and `tolerations`. Use the
  Eva storage-plane label and its taint; exclude Spark inference hosts.
- Atelet accepts an optional `priorityClassName`, empty by default. Assistant
  runtime agents do not acquire system-critical scheduling priority.
- Substrate accepts `postgres.serverCASecretName` and mounts only `ca.crt` at
  `/run/postgres-ca/ca.crt` in its API server. Connection strings must separately
  enforce `sslmode=verify-full` and reference that file.
- Kagent accepts `rbac.managementEnabled` (upstream behavior defaults to true).
  Set false for GitOps-owned definitions. Reconciliation permissions stay intact.

The CRDs are unmodified. Kagent's bundled tools stay disabled: their broad mutation
surface does not meet the initial diagnostic fleet's authority contract. Published
package dependency archives and licenses are retained. Do not modify upstream
version numbers to disguise these local packaging changes.
