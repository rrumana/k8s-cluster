# Uptime Kuma access

`uptime.rcrumana.xyz` is published through the direct HAProxy edge and guarded
by the Authentik embedded outpost. All active, authenticated human Authentik
users are authorized, including existing users and future invitations. Service
accounts are excluded. The legacy `app-uptime-kuma` group remains for membership
compatibility but is no longer required for access. A Cilium ingress policy prevents other cluster workloads from
bypassing that edge and reaching the administrative Socket.IO API directly.

Uptime Kuma does not provide a supported environment variable for
disabling its native login. After forward auth, Socket.IO, and rollback access
have been verified, disable it in **Settings > Security > Advanced**. All
authorized Authentik users will then share Kuma's first local administrator;
Kuma does not consume the Authentik identity headers or provide per-user RBAC.
This shared administrator interface is intentional: the operator trusts clients
to manage their own monitoring. It is not the infrastructure monitoring system.
The GitOps forward-auth change does not change Kuma's native-login setting or
delete or replace its existing account, monitors, or history.

Forward auth covers the entire host. Public status pages, push-monitor URLs,
API keys, and other browserless integrations therefore also require an
interactive Authentik session and should not be placed on this hostname.

To roll back after native login is disabled, first restore the private ingress
through GitOps. From LAN or Headscale, re-enable native authentication in Kuma,
verify its local login, and only then remove the Authentik provider.

The deployed image is pinned to standard `2.5.9-rootless` and its immutable
digest; Renovate tracks subsequent rootless releases. This replaces the
mutable `2-rootless` channel without changing the running application version.
The existing installation uses embedded MariaDB, not SQLite. A native
transactional MariaDB dump and settings archive were retained on the
administration PC before the pin was applied.
