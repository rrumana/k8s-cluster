# Security and access

Public application access, private administration and runtime service credentials
have separate boundaries. The authoritative resources are
[ingress policy](../cluster/platform/ingress/haproxy/ingress-classes/ingress-exposure-policy.yaml),
[shared routes](../cluster/apps/shared/ingress),
[Authentik blueprints](../cluster/apps/identity/authentik/blueprints-configmap.yaml)
and each workload's network policy.

## Exposure and external prerequisites

`haproxy` is the public ingress class; public routes declare explicit approval and
`direct` or `cloudflare` edge labels. `haproxy-restricted` is private and uses the
canonical RFC1918 plus Headscale `100.64.0.0/10` allowlist. Cloudflare-edge origins
accept only Cloudflare and private-network sources. Every route names its TLS
Secret and an explicit hostname. The admission policy currently **audits and
warns**; its binding does not deny noncompliant routes.

The OPNsense perimeter must forward only intended WAN TCP 80/443 traffic to HAProxy
at `192.168.1.230`; it must not expose API, node, storage or private Service VIPs.
LAN Service addresses are not evidence of WAN exposure. Gitea SSH has a separate
LAN/Headscale VIP. Split DNS must resolve private names internally.
Cert-manager uses Cloudflare DNS-01 for public TLS certificates.
These external DNS/firewall settings are outside Argo's ownership.

After Argo reconciles approved public routes, run
`python3 scripts/sync-public-ingress-dns.py` to review missing DNS records and add
`--apply` to create their CNAMEs to `direct.rcrumana.xyz`, using each route's
`direct` or `cloudflare` label to select DNS-only or proxied records. The helper uses
the cert-manager Cloudflare token in memory, preserves existing records and stops
on conflicting targets. Add `--sync-proxy-status` when deliberately reconciling
existing proxy flags; this preserves record types and target addresses, including
the apex website. DNS publication must agree with each route's public-edge label.

All approved public application and portfolio hostnames currently use direct,
DNS-only HTTPS. Their ingress routes accept public sources and retain application
SSO or forward authentication. HAProxy applies narrow per-source
rate limits to public identity entry points without throttling ordinary media,
sync or upload traffic. A private-network test cannot establish WAN access policy;
verify exposure from an actual external connection.

## Identity boundaries

| Service | Access contract |
| --- | --- |
| Client dashboard and ordinary OIDC apps | Invitation-assigned application groups |
| `dash`, `qbit`, `radarr`, `sonarr`, `lidarr`, `prowlarr` | Public route; the existing everyday `admin` identity, pinned by UUID |
| Uptime Kuma and Hypermind | Active authenticated human users; Kuma intentionally shares its administrator interface |
| OpenWebUI | `app-openwebui` for users; `platform-admins` for administration |
| Huly | Direct HTTPS. The everyday admin and opt-in `app-huly` members can sign in through Authentik. Each workspace manages its own invitations and roles. LAN and Headscale MCP clients use `HULY_URL=https://huly-api.rcrumana.xyz`, the workspace slug (e.g. `homelab`), and a personal `HULY_TOKEN`. The private route exposes workspace discovery, account lookups, ticket operations, markup, and files. |
| Agent administration | Owner-only Authentik gate; see [AI](ai.md) |
| Argo CD, Grafana, Harbor and Ceph Dashboard | Owner-only Authentik application admission; native OIDC/Dex or SAML login |
| Vaultwarden | Independent invitation, master password and native MFA; SSO disabled |
| Collabora and Whiteboard | Nextcloud-issued WOPI/JWT sessions |
| UniFi | Existing native owner/admin and management APIs |
| UniFi, OPNsense, Plex browser and Collabora administration | Owner-only Authentik browser gate; native application credentials and API authentication remain underneath |

Membership in `platform-admins` alone does not admit another account to the
everyday-admin panels. Preserve the stable identity mapping when changing names.
On `dash.rcrumana.xyz`, both the page and `/api` require the same owner check.
Only the page redirects to sign-in. When a session expires, widget requests
receive the outpost's HTTP 401 directly so parallel polls cannot exhaust the
sign-in rate limit. Reload the page to sign in again.

ARR delegates browser authentication to forward auth but retains native API keys
and internal integrations. Sonarr, Radarr and Lidarr have separate public `/api`
Prefix routes without forward auth; their native API-key authentication remains
required. These routes reuse the browser hostname and TLS certificate and retain
public HTTPS access. HAProxy rejects decoded dot path segments
before the apps can normalize an API path into a browser path. Browser routes
still require the everyday `admin` identity. Verify that missing and invalid keys
return `401` and valid keys succeed whenever changing this boundary. Restore and
verify ARR native browser authentication **before** removing its browser proxy gate. qBittorrent retains
native authentication. Protect direct workload listeners as well as browser routes.

Prowlarr's `/api` and qBittorrent's `/api/v2` retain their native key or session
authentication. UniFi and OPNsense API paths also retain native authentication so
existing integrations do not require an Authentik browser cookie. Plex protects
`/web` with Authentik while its other routes use native Plex authentication;
encoded browser-path aliases and dot segments are rejected before routing.
`collabora-admin.rcrumana.xyz` has a separate protected backend and certificate,
leaving `collabora.rcrumana.xyz` WOPI traffic, existing private administration paths
and private metrics handling unchanged. Vaultwarden administration remains private.

The ARR post-sync Job disables qBittorrent's subnet and localhost authentication
bypasses and verifies the existing service credential. HAProxy connections arrive
from the pod network, so trusting that subnet would also trust anonymous public
API requests. Keep both bypasses disabled; internal integrations already supply
native credentials. This reconciliation does not restart the media stack.

qBittorrent's owner-only proxy provider supplies a server-side Basic header on
successful browser authentication. qBittorrent then creates its normal session;
API routes do not receive that injected credential and retain native authentication.
The source credentials come from Vault, never user-profile attributes or Git.
After introducing or rotating this mapping, sign out of the qBittorrent outpost
once so an existing proxy session refreshes its mapped headers.

Homepage reads Kuma's status-page API through the restricted ingress route.
Only HAProxy can reach Kuma's application listener; the widget has no direct
administrator access. The status API permits reads only and rejects dot segments.
Kuma's startup initializer enables its supported shared automatic login after
checking the existing administrator identity. It uses the exact application image
to start and stop the embedded database before the application starts; keep both
image references together during upgrades. The native password remains retained.

Identity blueprint changes must reconcile and load successfully before changing
dependent routes. Verify the imported blueprint hash, outpost providers and actual
policy decisions; a ConfigMap change alone does not prove background discovery
has loaded it. Keep callback routes free of recursive forward auth. Retain local
application recovery access where supported. Do not add an interactive whole-host
gate to UniFi or protocol backends that would break native clients.

Seed administrator OIDC prerequisites with
`python3 scripts/seed-admin-identity-secrets.py` before introducing their
ExternalSecret mappings or Authentik environment dependencies. The helper retains
existing Argo CD, Grafana and Harbor client secrets under
`kv/apps/identity/admin-oidc`; providers and applications consume the same values.
Argo CD uses Authentik for human access. Its SSO RBAC grants administration
only to the owner email and gives other SSO identities no default access. The
built-in admin is disabled. Homepage uses the API-only `homepage` account
to read application status. During an identity outage, use the owner's existing
Kubernetes and GitOps access for recovery. Grafana
uses automatic OIDC login and retains existing service credentials. Harbor keeps
robot/registry authentication and declares OIDC settings through an ExternalSecret.
The separate `ceph-dashboard-identity` Application refreshes IdP metadata and
enables SAML for the existing `admin` account without changing its roles or recovery
credential. It does not wait on storage maintenance or reconcile storage resources.
Sync this Application again after changing the Authentik SAML signing certificate.

Argo CD's Dex probes check its local HTTPS discovery endpoint, since the Argo
wrapper can remain running after Dex fails. Startup allows three minutes for
initial Authentik discovery; failed startup or liveness checks restart the
container, and readiness checks keep an unresponsive Dex out of Service endpoints.

Infrastructure Vault uses a separate owner-only OIDC application for
`secrets.rcrumana.xyz` and local CLI callbacks on port 8250. Its `homelab-owner`
role pins the Authentik subject and issues renewable one-hour tokens capped at
eight hours. The policy permits application-secret administration and system
visibility; seal, auth-backend and policy changes retain separate recovery access.
The `vault-identity` Application uses a ten-minute Kubernetes-authenticated role
limited to this OIDC configuration and named policy. Bootstrap its role with
`python3 scripts/seed-vault-identity-auth.py`; root credentials stay on the PC.
The public ingress verifies Vault's private CA and service hostname on the
upstream TLS connection. Vault handles its own API authentication; anonymous
secret reads remain forbidden, and service accounts keep Kubernetes auth.
Vaultwarden remains independent at `vault.rcrumana.xyz`.

Browser access and programmatic access have separate authentication contracts.
Use Authentik for human entry points while retaining secure native credentials
for APIs and service integrations. Vaultwarden deliberately keeps its independent
master-password/MFA flow. Jellyfin retains its existing SSO and Quick Connect;
Seerr and TV/mobile clients keep that ecosystem's login flow. S3 stays private.

## Remote administration and Git clients

`remote-access` runs Pomerium Core with Authentik as its only identity provider.
The Authentik application pins the owner's immutable UUID. Every route also
requires that UUID claim and the owner email; client accounts cannot enter it.
HAProxy passes TLS through for `access`, `kube` and `ssh.rcrumana.xyz`, so
Kubernetes streaming and SSH CONNECT use HTTPS without another WAN port forward.
The gateway verifies the Kubernetes API's CA. Its rotating service-account token
can impersonate only the named owner user, with no group impersonation rights.
The route strips `Impersonate-Group` after identity injection: application
membership groups must not become Kubernetes RBAC identities, including groups
returned through the IdP's profile mapping.
Existing API credentials and the default local Kubernetes context remain usable.

SSH covers Eva 1–4 and Spark 1–2 as `rcrumana` only. Pomerium's native SSH listener is
loopback-only, reached through the authenticated HTTPS tunnel. It issues upstream
SSH certificates from the CA stored in Vault. The NixOS module in
`nixos-machines/modules/common/remote-access.nix` requires a principals file;
only `rcrumana` has one, so the CA cannot authenticate other host accounts.
Nix materializes the principals file under `/run/homelab-ssh/principals` with
root ownership; OpenSSH's StrictModes rejects a symlink into the Nix store.
The Ubuntu Sparks receive the same public CA through the `node-ssh-identity`
Argo application. Its sequential, node-pinned hooks write only `/etc/ssh`, validate
configuration before reloading SSH and preserve existing native authentication.
Only the `rcrumana` account has an authorized principals file on each node.
The client pins the gateway host key. Keep Headscale and LAN recovery;
this single gateway depends on Kubernetes, storage and Authentik.
The provider requests `offline_access` and grants refresh tokens for the eight-hour
session window; short-lived IdP access tokens can renew without another login.
Sessions and SSH client bindings use persistent file storage. Key rotation requires
rolling the gateway after ESO refreshes its Secret and updating host/client public
keys where applicable. Seed keys with `scripts/seed-remote-access-secrets.py`;
the script preserves existing keys and exports only public keys to source.

Install portable macOS ARM64 or Linux AMD64 clients from the checkout:

```sh
python3 scripts/remote-access/install.py --configure-git
python3 scripts/remote-access/configure.py # add --configure-shell on macOS
```

The installer verifies pinned release hashes. macOS gets only the two homelab
wrapper commands added to its shell PATH; native work tools retain their order.
On Linux, add `~/.local/share/rcrumana/access/commands` to the shell's declarative
PATH. The resulting commands are:

```sh
homelab-vault login
homelab-vault kv list -mount=kv apps
homelab-kubectl get nodes
ssh homelab-eva-4
ssh homelab-spark-1
git clone https://git.rcrumana.xyz/OWNER/REPOSITORY.git
```

Vault uses the owner OIDC role and a separate 0600 token cache; `logout` revokes
that session. It does not read or overwrite `~/.vault-token` or inherit work Vault
addresses and TLS settings. Kubernetes uses `~/.kube/homelab-sso.json`; no default
context switch is needed. Both CLI flows open the browser when authentication is
required. Gitea HTTPS uses its built-in public PKCE client through
`git-credential-oauth`. Only this Git host's helper chain changes. On macOS run
the first Git command in the local Terminal and approve Keychain access if asked;
an SSH session may not be permitted to show Keychain dialogs. Linux uses Git's
in-memory credential cache. Repository permissions still come from Gitea.

The SSH aliases are `homelab-eva-1` through `homelab-eva-4`, plus
`homelab-spark-1` and `homelab-spark-2`. The inventory in
`scripts/remote-access/nodes.json` supplies client aliases; contract checks compare
it with the gateway's explicit upstream routes. Re-run `configure.py` after
adding nodes; it preserves the existing SSH binding key and work profiles.
Owner SSH routes must not admit client identities. Client Gitea SSH enrollment
is a separate rollout: a protected TCP tunnel can retain Gitea's registered keys;
native SSH certificates additionally need Gitea account/principal mapping.

## Secrets and control-plane protection

Vault's three Raft voters are the runtime secret authority. External Secrets uses
Kubernetes service-account authentication and verified HTTPS through
`ClusterSecretStore/vault`; its projected Secrets belong to individual namespaces.

```mermaid
flowchart TB
  vault["Vault KV<br/>Three Raft voters"] -->|"Values over verified HTTPS"| eso["External Secrets controller"]
  eso -->|"Reconcile target"| secret["Namespace-local Kubernetes Secret"]
  secret -->|"Environment or mounted files"| consumer["Application or controller"]
  mappings["GitOps ExternalSecret definitions<br/>Vault paths, keys and target names"] -.->|"Mapping configuration"| eso
  store["ClusterSecretStore/vault<br/>Trusted CA and service-account auth"] -.->|"Connection configuration"| eso
  eso -.->|"Kubernetes auth as external-secrets"| vault
```

Solid arrows show secret delivery; dotted arrows show configuration and
authentication. Git holds the mappings; credential values come from Vault.

Seed helpers in `scripts/` create required values through reviewed bootstrap flows.
Use dedicated SMTP and application credentials. The Authentik and application
copies of an OIDC secret must match; Immich's Vault configuration must remain a
complete system export when identity settings are merged.

Never put passwords, tokens, private keys, invitation URLs, passkeys or recovery
codes in Git, reports or shell arguments. Protect broad exports and do not inspect
credential values merely to check whether a resource exists. See
[recovery](recovery.md) for independent Vault and encryption material.

Eva control-plane APIs use Secretbox encryption for Kubernetes Secrets. That does
not encrypt every Kubernetes object or old etcd revisions/snapshots. Metadata audit
logging omits request/response bodies; selected audit events are forwarded to the
logging pipeline. Control-plane metrics use verified TLS and authenticated access.
Host source supplies these settings and kubeadm source preserves them. Key
rotation and new control planes require coordinated decryption-before-writing
steps; [recovery](recovery.md) links the authoritative node procedure.

## Operator client enrollment

Use the everyday Authentik `admin` identity and confirm working SMTP before inviting
someone. Check for existing Authentik/native accounts before associating an email.
Do not collect the client's passwords, passkeys, TOTP seed or recovery codes.

1. In Authentik **Directory → Invitations**, choose **Rcrumana client invitation
   enrollment**, set a 72-hour expiry and **Single use**.
2. Set custom data to only `{"email":"person@example.com"}` using the invited
   address. Extra fields, including groups or a username, are rejected. Send the
   invitation through Authentik and verify mail delivery.
3. On LAN/Headscale, invite the same email from `https://vault.rcrumana.xyz/admin`
   using Vaultwarden's independent administrator credential. Its public signups
   and organization-admin invitations are disabled. Do not save general settings
   there: `/data/config.json` would override GitOps environment values.
4. After enrollment, confirm an active user under `users/clients`, matching email,
   enrolled passkey/TOTP/recovery material and only the intended seven client groups:
   `app-homepage-client`, `app-gitea`, `app-immich`, `app-jellyfin`, `app-openwebui`,
   `app-nextcloud`, `app-uptime-kuma`. No `platform-admins` or `headscale-users`.
5. Have the client verify fresh-browser login and application access. OIDC apps
   create their local profile on first login; do not pre-create unrelated accounts.
   Jellyseerr uses Jellyfin identity. Kuma's shared interface is intentional.

Revoke abandoned invitations before replacing them. Disabling identity access
does not automatically revoke every native session and does not authorize deletion
of application data.

## Client setup and recovery

You receive separate Authentik and Vaultwarden invitations. Do not forward their
personal, expiring links. Create a distinct Vaultwarden master password and use
`https://vault.rcrumana.xyz` in Bitwarden-compatible clients. Enable native MFA and
keep its recovery material outside the vault. Test logout/login before importing
important credentials; the operator cannot recover a lost encryption password.

Authentik enrollment asks for a unique 3–32 character username beginning with a
lowercase letter (`a-z`, digits, `.`, `_`, `-`), a display name, a fallback password
of at least 12 characters, email verification, a passkey, TOTP and recovery codes.
Store those safely. Prefer passkey login; use an enrolled fallback if necessary.
Password recovery requires the verified email link **and** an existing passkey,
TOTP device or recovery code. Email access alone is insufficient.

Open `https://dashboard.rcrumana.xyz` after enrollment. Immich and Nextcloud clients
use their normal HTTPS hostnames and browser authorization. OpenWebUI at
`https://chat.rcrumana.xyz` uses **Continue with Authentik**. For Jellyfin, first
sign in at `https://jellyfin.rcrumana.xyz` in a browser, then approve native/TV
clients using **Quick Connect**; Jellyseerr also uses Jellyfin Quick Connect.
Gitea, Kuma and Hypermind use the established Authentik session. Use public service
names rather than private Service IPs as client addresses.

Contact the operator through the original trusted channel for an expired invitation,
unexpected access or a lost device. Never send authentication secrets for support.

## Privileged access monitoring

Kubernetes privileged-access alerts go to the existing administrator email
receiver. Use the alert time, actor, action, target namespace and HTTP result to
find the event in the Kubernetes audit index. The object reference identifies
the target. For impersonated requests compare the original and effective
identities. Workload Secret-read detection covers the argocd, identity and
security namespaces. The collector also checks interactive pod access, token
requests and RBAC binding writes. The raw request URI and object bodies are
excluded from new centrally shipped audit records.

Vault writes HMAC-protected request and response records to its private file
device. Use owner Kubernetes recovery access to inspect `/vault/audit` in the
relevant Vault replica. After leadership changes check the previous leader too.
Each replica has a separate directory on the replicated CephFS claim. Ordinary
Grafana and OpenSearch readers have no access through the shared log pipeline.
Cluster and storage administrators remain trusted. Files rotate daily or at
32 MiB, with a retention limit of 30 days or 48 rotated segments per replica.
Review available space and the Vault audit device on a low-storage alert.
