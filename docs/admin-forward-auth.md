# Everyday administration and shared client access

These GitOps changes add Authentik forward auth without changing application
accounts, passwords, API keys, databases, libraries, downloads, or history.
The rollout uses separate identity and routing revisions. Offline validation
and live GitOps checks are recorded separately from interactive login testing.

## Access policy

| Hosts | Authentik admission | Network exposure |
|---|---|---|
| `dash`, `qbit`, `radarr`, `sonarr`, `lidarr`, `prowlarr`.rcrumana.xyz | Only the existing everyday `admin` identity, UUID `c582b58e-fc7d-446e-9a18-7c75d97c8801` | Existing LAN/Headscale allowlist and private ingress retained |
| `uptime.rcrumana.xyz`, `hypermind.rcrumana.xyz` | Every active, authenticated human user, existing or future | Existing public direct ingress retained |

The administrator policy uses the same stable UUID as the established legacy
account mappings. A renamed everyday administrator retains access; a different
account merely named `admin` does not gain it. Other `platform-admins` members
and the break-glass identity are not admitted to these six panels by this
policy. Authentik administrators still retain their ability to manage policies.

Kuma and Hypermind use an explicit human-user policy: `internal` and `external`
users are accepted; anonymous, inactive and service accounts are rejected.
The policy explicitly excludes Authentik's database-backed `AnonymousUser`,
which appears as an active internal user in a policy context.
The existing group-only application bindings are removed. Legacy groups and
memberships, including the invitation bundle, remain intact. No backfill or
first-login account migration is necessary for existing users.

Kuma's shared administrator experience is an intentional operator decision.
Clients are trusted to manage this monitoring service, which is separate from
infrastructure observability. This rollout does not change Kuma's native-login
setting; if it is still enabled, users will still see that login after Authentik.
Hypermind already uses forward auth; only its admission policy changes.

## Routing and existing clients

Each administrator host has its own Authentik single-application provider and
application, bound to the everyday-administrator policy. All six providers are
assigned to the existing embedded outpost alongside the three existing ones.

Private callback ingresses handle `/outpost.goauthentik.io` on each host without
recursive forward auth. They retain the same TLS certificate and private
source allowlist as the protected host. Dedicated namespace-local services
separate internal auth checks from callback backends and from existing public
outpost backends, avoiding cross-host redirect or allowlist side effects.

Admin Homepage has no native login. Its new Cilium ingress policy permits the
UI only from HAProxy and preserves Linkerd metrics access from monitoring and
the service-mesh namespace. This follows the existing client Homepage pattern.
ARR/qBittorrent retain their existing Cilium rules. The four ARR apps now use
External authentication as described below; qBittorrent keeps native authentication.

Homepage's ARR/qBittorrent widgets already call internal services with native
API keys or credentials. Those requests bypass the browser ingress and keep
working. Calendar `baseUrl` values point users to the protected browser hosts.
Do not add an unauthenticated `/api` exception to the browser ingresses.

Read-only live API checks on 2026-09-18 confirmed the persisted integrations:

- Sonarr, Radarr and Lidarr reach qBittorrent at `localhost:8020` and their
  Prowlarr indexers at `localhost:9696`.
- Prowlarr reaches Lidarr/Radarr/Sonarr at loopback ports 8686/7878/8989.
- Seerr reaches Radarr at ClusterIP `10.45.101.165:80` and Sonarr at ClusterIP
  `10.45.228.216:80`; both addresses match the corresponding live Services.

None of these checked integrations uses the newly gated browser hosts. API
credentials were consumed only in memory for authenticated GETs and were not
printed or stored. Recheck the endpoints if configuration changes before rollout;
keep the native API credentials and internal paths. Prefer stable service DNS
over literal ClusterIPs in a separate reviewed cleanup, not as part of this gate.

## ARR external authentication

The pinned Sonarr 4.0.19.2979, Radarr 6.3.0.10514, Lidarr 3.1.0.4875 and
Prowlarr 2.5.2.5491 support native environment overrides. The ARR Deployment
sets these variables, with the corresponding uppercase application prefix:

```yaml
- { name: SONARR__AUTH__METHOD, value: "External" }
- { name: SONARR__AUTH__REQUIRED, value: "Enabled" }
```

Use `RADARR`, `LIDARR` and `PROWLARR` for the other containers. `External` is
case-sensitive. It delegates browser authentication to the ingress for both
local and non-local connections. `Required=Enabled` has no effect under
`External`; it prevents a local-address bypass if native authentication is
restored later. API-key checks use a separate authentication scheme and remain
active. Using `None` instead can trigger the mandatory authentication setup
screen.

These environment values take precedence over `config.xml` on every start.
No XML rewrite, credential rotation, user deletion or database migration is
needed. Existing local credentials remain stored, but the browser no longer
uses them. This is shared application administration behind the everyday-admin
Authentik gate, not per-user OIDC accounts inside ARR.

Direct access to the ARR UI now grants application access, so the protected
ingresses and existing Cilium restrictions are essential. Only the trusted
proxy, permitted Homepage widgets and co-located containers should reach these
ports. API-key checks alone do not protect an exposed UI: ARR serves the API key
to its own frontend. Do not expose a NodePort, alternative unprotected ingress,
or unauthenticated browser `/api` exception.

Changing environment variables restarts the entire `Recreate` ARR pod,
including qBittorrent, Gluetun and Seerr. Its PVCs remain attached to the same
claims. After reconciliation, check effective `/api/v3/config/host` (Sonarr and
Radarr) or `/api/v1/config/host` (Lidarr and Prowlarr) using an existing API key:
`authenticationMethod` should be `external`, with `authenticationRequired`
`enabled`. Direct UI GETs should return 200 without a native login; API requests
without a key or with an invalid key should still return 401. The browser
hostnames must continue redirecting unauthenticated requests to Authentik.

The version-pinned upstream configuration implementations are
[Sonarr](https://github.com/Sonarr/Sonarr/blob/v4.0.19.2979/src/NzbDrone.Core/Configuration/ConfigFileProvider.cs),
[Radarr](https://github.com/Radarr/Radarr/blob/v6.3.0.10514/src/NzbDrone.Core/Configuration/ConfigFileProvider.cs),
[Lidarr](https://github.com/Lidarr/Lidarr/blob/v3.1.0.4875/src/NzbDrone.Core/Configuration/ConfigFileProvider.cs), and
[Prowlarr](https://github.com/Prowlarr/Prowlarr/blob/v2.5.2.5491/src/NzbDrone.Core/Configuration/ConfigFileProvider.cs).

## GitOps rollout order

Authentik and shared ingress are separate Argo CD applications. Their parent
sync-wave annotations do not guarantee that Authentik's background blueprint
import and embedded-outpost reload complete before HAProxy changes take effect.
Publish the two phases as **separate Git revisions**, with verification between
them, to avoid temporarily locking out the panels. Do not publish all the changes
in a single revision and rely on manual sync ordering.

1. **Identity first:** publish the Authentik blueprint/policy changes, leaving the
   six existing app ingresses untouched. Check the live Authentik application's
   sync mode: the repository still declares manual sync, while the audited live
   application had automated sync enabled. If manual, use Argo's normal sync
   workflow; do not use mutating kubectl commands. Confirm successful blueprint
   import, all six new providers in the embedded outpost, and the old three
   providers retained. A read-only database query verified that the pinned UUID
   belongs to the active internal `admin` account before rollout. Use Authentik's
   policy testing to verify the real everyday
   admin is accepted, another administrator/client is denied for admin panels,
   and existing humans are accepted for Kuma/Hypermind.
   The initial ConfigMap update during this rollout triggered a discovery that
   still applied the old file hash. A separate worker-only pod annotation update
   triggers startup discovery with the new files, while the web servers remain
   running. Verify the imported hash as well as the successful status; periodic
   discovery otherwise runs only hourly. Keep any identity-phase fixes separate
   from the route revision.
2. **Routes second:** publish the shared-ingress changes and Homepage network
   policy after the identity checks pass. Preserve the user's unrelated staged
   changes; do not accidentally include them in these rollout commits.
3. **Live checks:** from LAN/Headscale, verify unauthenticated requests redirect
   to Authentik on all six hosts, the everyday admin reaches the intended panel,
   and a client plus another administrator receive access denied. Check deep-link
   navigation, each host's callback, browser refresh, logout and WebSockets.
4. **Shared apps and integrations:** verify an existing human without either
   legacy app group can reach Kuma and Hypermind. Verify a newly invited user has
   access, without creating an invitation solely for an automated test. Confirm
   Homepage widgets/calendars, Seerr requests, ARR indexer/download-client tests,
   and qBittorrent's native API still work.
5. **Exposure:** check the six admin hosts and callbacks remain inaccessible
   outside LAN/Headscale. Test this from an actual external source; a LAN test
   does not establish WAN behavior. Inspect rendered HAProxy behavior for any
   merged-backend warning or redirect loop before declaring completion.

Retain an independent Argo/Git administration session and the existing local
application credentials throughout the rollout. These changes require no new
Vault secrets, user creation, group membership changes, or account relinking.

### Rollback

**Restore ARR native authentication before removing its forward-auth gate.**
Set each `*__AUTH__METHOD` to `Forms` through GitOps, retaining
`*__AUTH__REQUIRED=Enabled`, and verify the existing credentials work after the
pod restart. Removing the override can also restore the original XML setting,
but only if it has remained `Forms`; setting it explicitly avoids assuming that.
Keep Authentik enabled until all four native login screens and API-key checks
are verified.

Then revert the six protected-ingress annotations and new callback/service
resources through GitOps, restoring their prior private/native-login behavior.
The Homepage ingress policy may remain while HAProxy is the entry point.
Only after routes are restored should the six new providers be removed from
the outpost or identity configuration. Simply deleting blueprint text does not
necessarily delete previously imported Authentik objects; explicitly retire
only the new objects if cleanup is needed. Keep all existing users/providers.

To restore the previous shared-app admission, restore the old group bindings
and explicitly remove the new human-policy bindings. No application data restore
is needed for this configuration rollback, since the change does not alter it.

## UniFi recommendation

Keep the current UniFi hostname and native owner/admin login for now. Its image
is a locally mirrored `2026-03-31` wrapper snapshot, not a verified UniFi product
version. The wrapper's upstream v1.0.0 build used UniFi OS Server 5.0.6, but the
exact live OS and Network versions still need confirmation.

Ubiquiti advertises IdP integration for UniFi OS Server, but its current Fabric
binding documentation lists prerequisites including qualifying physical UniFi
consoles and specific providers. It does not establish a supported generic
Authentik/OIDC replacement for this deployment's local web login. Check the
actual Identity settings and organization/hardware eligibility before planning
native federation. Preserve existing local owner/admin accounts during any pilot.

Do not put a whole-host interactive gate on `unifi.rcrumana.xyz` today: the
Homepage API-key widget uses that host, and local mobile clients also use native
management APIs. If a browser gate is desired, create a separate browser-only
hostname, preserve the private native/API route, and expect a second UniFi
login. This would be an additional browser control rather than unified identity.
Keep device adoption/inform, STUN/discovery, controller ports and the existing
`UOS_SYSTEM_IP` configuration independent of browser forward auth.

Sources: [Ubiquiti self-hosting](https://help.ui.com/hc/en-us/articles/34210126298775-Self-Hosting-UniFi),
[Fabric prerequisites](https://help.ui.com/hc/en-us/articles/30979808349463-Getting-Started-with-UniFi-Fabrics),
[IdP binding](https://help.ui.com/hc/en-us/articles/30967924245527-Binding-an-Identity-Provider-IdP-To-A-UniFi-Fabric),
[local management](https://help.ui.com/hc/en-us/articles/28457353760919-UniFi-Local-Management),
and [wrapper build](https://github.com/lemker/unifi-os-server/blob/v1.0.0/Dockerfile).

## Deferred infrastructure work

The operator reports manual exports to offline cold spares and plans an offsite
backup server with a faster recovery workflow. This supersedes any reading of
the initial audit as “there are no backups”; the audit established only that
the in-cluster scheduled backup resources are paused and did not verify the
manual exports. Infrastructure SSO migrations remain deferred until the backup
hardware and recovery design are ready. This change does not alter infrastructure
authentication or the existing legacy client-account mappings.

Offline verification uses `scripts/tests/test_admin_forward_auth.py` with the
existing `scripts/tests/requirements-ai.txt` dependencies. The tests render
manifests locally and exercise policy decisions; they do not prove live logins.

## Identity-phase verification

On 2026-09-18 at 23:58 UTC, the successful imported blueprint hash matched the
committed content. Read-only database inspection confirmed all nine outpost
providers, the exact eight changed application policy bindings, and removal of
the two old shared-app group bindings. Evaluating the loaded expressions against
the existing identity records admitted only `admin` to administrator panels and
all four human identities to shared apps, excluding anonymous/service records.
This is policy/configuration verification, not an interactive browser login.

The live embedded outpost recognized all nine hosts and returned Authentik
authorization redirects with the correct per-host callback URLs. Both server
and worker deployments were 2/2 ready before publishing the route revision.
Ten offline checks passed, including the existing OIDC/AI identity contract.
