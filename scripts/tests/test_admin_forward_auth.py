"""Offline contracts for the administrator Authentik forward-auth boundary.

Requires scripts/tests/requirements-ai.txt and kubectl.
Run: python -m unittest scripts.tests.test_admin_forward_auth -v

The test renders local Kustomizations only. It does not contact Kubernetes or
evaluate policy code in Authentik.
"""

from dataclasses import dataclass
from pathlib import Path
import json
import re
import subprocess
import textwrap
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[2]
INGRESS_PATH = "cluster/apps/shared/ingress"
BLUEPRINT_PATH = ROOT / "cluster/apps/identity/authentik/blueprints-configmap.yaml"
PRIVATE_ALLOWLIST = "192.168.0.0/16,172.16.0.0/12,10.0.0.0/8,100.64.0.0/10"
ADMIN_UUID = "c582b58e-fc7d-446e-9a18-7c75d97c8801"


ADMIN_INGRESSES = {
    "homepage": ("productivity", "dash.rcrumana.xyz", "dash-rcrumana-xyz-tls"),
    "research": ("ai", "research.rcrumana.xyz", "research-rcrumana-xyz-tls"),
    "qbit": ("media", "qbit.rcrumana.xyz", "qbit-rcrumana-xyz-tls"),
    "radarr": ("media", "radarr.rcrumana.xyz", "radarr-rcrumana-xyz-tls"),
    "sonarr": ("media", "sonarr.rcrumana.xyz", "sonarr-rcrumana-xyz-tls"),
    "lidarr": ("media", "lidarr.rcrumana.xyz", "lidarr-rcrumana-xyz-tls"),
    "prowlarr": ("media", "prowlarr.rcrumana.xyz", "prowlarr-rcrumana-xyz-tls"),
    "unifi": ("productivity", "unifi.rcrumana.xyz", "unifi-rcrumana-xyz-tls"),
    "opnsense-proxy": ("other", "router.rcrumana.xyz", "router-rcrumana-xyz-tls"),
    "plex": ("media", "plex.rcrumana.xyz", "plex-rcrumana-xyz-tls"),
    "collabora-admin": ("productivity", "collabora-admin.rcrumana.xyz", "collabora-admin-rcrumana-xyz-tls"),
}


def render(path):
    result = subprocess.run(
        ["kubectl", "kustomize", str(ROOT / path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def named(documents, kind, name, namespace=None):
    return next(
        document
        for document in documents
        if document["kind"] == kind
        and document["metadata"]["name"] == name
        and (namespace is None or document["metadata"].get("namespace") == namespace)
    )


def blueprint_entries():
    outer = yaml.safe_load(BLUEPRINT_PATH.read_text())
    identity = yaml.load(
        outer["data"]["10-rcrumana-identity.yaml"], Loader=yaml.BaseLoader
    )
    foundation = yaml.load(
        outer["data"]["00-rcrumana-foundation.yaml"], Loader=yaml.BaseLoader
    )
    return foundation["entries"], identity["entries"]


def expression_policy(entries, policy_id):
    return next(
        entry["attrs"]["expression"]
        for entry in entries
        if entry.get("model") == "authentik_policies_expression.expressionpolicy"
        and entry.get("id") == policy_id
    )


def evaluate(expression, user):
    """Evaluate a blueprint policy with a minimal request/user object.

    The expression is repository-controlled and evaluated only in this offline
    test. Wrapping is required because Authentik policy source returns at its
    top level.
    """
    namespace = {}
    source = "def policy(request):\n" + textwrap.indent(expression, "    ")
    exec(source, namespace)
    return namespace["policy"](type("Request", (), {"user": user})())


@dataclass
class User:
    uuid: str = "other-user"
    username: str = "admin"
    is_authenticated: bool = True
    is_active: bool = True
    type: str = "internal"
    is_superuser: bool = False


class AdminForwardAuthContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = render(INGRESS_PATH)
        cls.foundation, cls.identity = blueprint_entries()

    def test_admin_policy_pins_the_active_human_uuid(self):
        expression = expression_policy(self.identity, "everyday-admin-policy")
        self.assertTrue(evaluate(expression, User(uuid=ADMIN_UUID)))
        self.assertFalse(evaluate(expression, User(uuid="wrong-uuid", username="admin")))
        self.assertFalse(
            evaluate(expression, User(uuid="another-superuser", is_superuser=True))
        )
        self.assertFalse(evaluate(expression, User(uuid=ADMIN_UUID, is_active=False)))
        for account_type in ("service_account", "internal_service_account"):
            self.assertFalse(evaluate(expression, User(uuid=ADMIN_UUID, type=account_type)))
        self.assertFalse(evaluate(expression, User(uuid=ADMIN_UUID, is_authenticated=False)))

    def test_qbit_browser_credential_is_owner_only_and_not_added_to_native_api(self):
        mapping = next(e for e in self.identity if e.get("id") == "qbit-browser-session-mapping")
        expression = mapping["attrs"]["expression"]
        with patch.dict("os.environ", {"AUTHENTIK_QBIT_BROWSER_USERNAME": "example", "AUTHENTIK_QBIT_BROWSER_PASSWORD": "test-only"}):
            result = evaluate(expression, User(uuid=ADMIN_UUID))
            self.assertEqual(result["ak_proxy"]["user_attributes"]["additionalHeaders"]["Authorization"], "Basic ZXhhbXBsZTp0ZXN0LW9ubHk=")
            for user in (User(), User(uuid=ADMIN_UUID, is_active=False), User(uuid=ADMIN_UUID, is_authenticated=False), User(uuid=ADMIN_UUID, type="service_account")):
                self.assertEqual(evaluate(expression, user), {})
        browser = named(self.documents, "Ingress", "qbit", "media")
        self.assertIn("authorization", browser["metadata"]["annotations"]["haproxy-ingress.github.io/auth-headers-succeed"].split(","))
        api = named(self.documents, "Ingress", "qbit-api", "media")
        self.assertNotIn("haproxy-ingress.github.io/auth-headers-succeed", api["metadata"]["annotations"])

    def test_kuma_widget_cannot_reach_the_administrator_listener_directly(self):
        api = named(self.documents, "Ingress", "uptime-kuma-status-api", "productivity")
        self.assertEqual(api["spec"]["ingressClassName"], "haproxy-restricted")
        self.assertEqual(api["metadata"]["annotations"]["haproxy-ingress.github.io/allowlist-source-range"], PRIVATE_ALLOWLIST)
        paths = api["spec"]["rules"][0]["http"]["paths"]
        self.assertEqual([path["path"] for path in paths], ["/api/status-page"])
        browser = named(self.documents, "Ingress", "uptime-kuma", "productivity")
        self.assertEqual(paths[0]["backend"], browser["spec"]["rules"][0]["http"]["paths"][0]["backend"])
        guard = browser["metadata"]["annotations"]["haproxy-ingress.github.io/config-backend-early"]
        self.assertIn("deny_status 400", guard)
        self.assertIn("deny_status 405 if { path_beg /api/status-page } !{ method GET HEAD }", guard)
        policy = named(render("cluster/apps/productivity/uptime-kuma"), "CiliumNetworkPolicy", "uptime-kuma-ingress", "productivity")
        for rule in policy["spec"]["ingress"]:
            if any(port["port"] in ("3001", "4143") for entry in rule.get("toPorts", []) for port in entry["ports"]):
                self.assertEqual(rule["fromEndpoints"], [{"matchLabels": {
                    "k8s:io.kubernetes.pod.namespace": "ingress-haproxy",
                    "k8s:app.kubernetes.io/name": "haproxy-ingress",
                }}])

    def test_kuma_shared_login_initializes_with_the_same_database_image(self):
        resources = render("cluster/apps/productivity/uptime-kuma")
        deployment = named(resources, "Deployment", "uptime-kuma", "productivity")
        pod = deployment["spec"]["template"]["spec"]
        init = next(container for container in pod["initContainers"] if container["name"] == "configure-browser-auth")
        app = next(container for container in pod["containers"] if container["name"] == "uptime-kuma")
        self.assertEqual(init["image"], app["image"])
        self.assertEqual(init["securityContext"]["runAsUser"], 1000)
        config = named(resources, "ConfigMap", "uptime-kuma-browser-auth", "productivity")
        self.assertLess(int(config["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]), int(deployment["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]))

    def test_shared_policy_admits_only_active_humans_without_group_backfill(self):
        expression = expression_policy(self.identity, "all-human-users-policy")
        self.assertTrue(evaluate(expression, User(uuid="existing-internal", type="internal")))
        self.assertTrue(evaluate(expression, User(uuid="future-external", type="external")))
        self.assertNotIn("group", expression.lower())
        for account_type in ("service_account", "internal_service_account"):
            self.assertFalse(evaluate(expression, User(type=account_type)))
        self.assertFalse(evaluate(expression, User(is_authenticated=False)))
        # Authentik's policy context can contain guardian's persisted anonymous
        # User, whose Django model property reports authenticated=True.
        self.assertFalse(evaluate(expression, User(username="AnonymousUser")))
        self.assertFalse(evaluate(expression, User(is_active=False)))

    def test_admin_ingresses_are_public_and_forward_auth_checked(self):
        for name, (namespace, host, tls_secret) in ADMIN_INGRESSES.items():
            with self.subTest(ingress=name):
                ingress = named(self.documents, "Ingress", name, namespace)
                annotations = ingress["metadata"]["annotations"]
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/exposure"], "public")
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/public-approved"], "true")
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/public-edge"], "direct")
                self.assertEqual(ingress["spec"]["ingressClassName"], "haproxy")
                self.assertNotIn("haproxy-ingress.github.io/allowlist-source-range", annotations)
                self.assertEqual(
                    annotations["haproxy-ingress.github.io/auth-url"],
                    f"svc://{namespace}/admin-authentik-forward-auth:80/outpost.goauthentik.io/auth/nginx",
                )
                self.assertEqual(
                    annotations["haproxy-ingress.github.io/auth-signin"],
                    f"https://{host}/outpost.goauthentik.io/start?rd=%[url]",
                )
                self.assertEqual(ingress["spec"]["tls"], [{"hosts": [host], "secretName": tls_secret}])

    def test_homepage_api_requires_owner_without_redirecting_widgets_to_login(self):
        namespace, host, _ = ADMIN_INGRESSES["homepage"]
        browser = named(self.documents, "Ingress", "homepage", namespace)
        api = named(self.documents, "Ingress", "homepage-api", namespace)
        prefix = "haproxy-ingress.github.io/"
        page_auth = browser["metadata"]["annotations"]
        api_auth = api["metadata"]["annotations"]
        self.assertEqual(page_auth[prefix + "auth-signin"],
                         f"https://{host}/outpost.goauthentik.io/start?rd=%[url]")
        self.assertNotIn(prefix + "auth-signin", api_auth)
        self.assertEqual(api_auth[prefix + "auth-url"],
                         f"svc://{namespace}/admin-authentik-forward-auth:80/outpost.goauthentik.io/auth/nginx")
        for key in ("auth-method", "auth-headers-request", "auth-headers-succeed", "ssl-redirect"):
            self.assertEqual(api_auth[prefix + key], page_auth[prefix + key])
        self.assertNotIn("cert-manager.io/cluster-issuer", api_auth)
        self.assertEqual(api["spec"]["tls"], browser["spec"]["tls"])
        self.assertEqual(api["spec"]["ingressClassName"], "haproxy")
        self.assertEqual(api["spec"]["rules"], [{
            "host": host, "http": {"paths": [{
                "path": "/api", "pathType": "Prefix",
                "backend": {"service": {"name": "homepage", "port": {"number": 80}}},
            }]},
        }])

    def test_native_api_routes_are_public_and_only_bypass_auth_for_api_paths(self):
        for name in ("sonarr", "radarr", "lidarr"):
            namespace, host, tls_secret = ADMIN_INGRESSES[name]
            with self.subTest(application=name):
                ingress = named(self.documents, "Ingress", f"{name}-api", namespace)
                annotations = ingress["metadata"]["annotations"]
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/exposure"], "public")
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/public-approved"], "true")
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/public-edge"], "direct")
                self.assertEqual(ingress["spec"]["ingressClassName"], "haproxy")
                self.assertNotIn("haproxy-ingress.github.io/allowlist-source-range", annotations)
                self.assertEqual(annotations["haproxy-ingress.github.io/ssl-redirect"], "true")
                self.assertFalse(any(key.startswith("haproxy-ingress.github.io/auth-")
                                     for key in annotations))
                self.assertNotIn("cert-manager.io/cluster-issuer", annotations)
                self.assertEqual(ingress["spec"]["tls"], [{"hosts": [host], "secretName": tls_secret}])
                self.assertEqual(ingress["spec"]["rules"], [{
                    "host": host,
                    "http": {"paths": [{
                        "path": "/api",
                        "pathType": "Prefix",
                        "backend": {"service": {"name": name, "port": {"number": 80}}},
                    }]},
                }])

        documents = render("cluster/apps/media/arr")
        deployment = named(documents, "Deployment", "arr-stack", "media")
        containers = deployment["spec"]["template"]["spec"]["containers"]
        for name in ("sonarr", "radarr", "lidarr"):
            with self.subTest(native_auth=name):
                container = next(container for container in containers if container["name"] == name)
                env = {entry["name"]: entry.get("value") for entry in container["env"]}
                self.assertEqual(env[f"{name.upper()}__AUTH__METHOD"], "External")
                self.assertEqual(env[f"{name.upper()}__AUTH__REQUIRED"], "Enabled")

    def test_api_bypass_rejects_paths_that_normalize_to_the_browser_ui(self):
        for name in ("sonarr", "radarr", "lidarr"):
            with self.subTest(application=name):
                ingress = named(self.documents, "Ingress", name, "media")
                snippet = ingress["metadata"]["annotations"]["haproxy-ingress.github.io/config-backend-early"]
                guard = re.search(r"http-request deny deny_status 400 if \{ path,url_dec -m reg '([^']+)' \}", snippet)
                self.assertIsNotNone(guard)
                pattern = guard.group(1)
                for path in ("/api/../", "/api/%2e%2e/", "/api/v3/../../", "/api/.", "/api/%2E%2E%2F"):
                    self.assertIsNotNone(re.search(pattern, unquote(urlsplit(path).path)), path)
                for path in ("/", "/api", "/api/v3/system/status", "/api/v1/artist", "/api/v3/cover/file.jpg", "/api/v3/search?term=../"):
                    self.assertIsNone(re.search(pattern, unquote(urlsplit(path).path)), path)

    def test_callbacks_match_protected_hosts_and_do_not_recurse(self):
        for name, (namespace, host, tls_secret) in ADMIN_INGRESSES.items():
            with self.subTest(callback=name):
                callback = named(self.documents, "Ingress", f"{name}-auth", namespace)
                annotations = callback["metadata"]["annotations"]
                self.assertEqual(callback["metadata"]["labels"]["security.rcrumana.xyz/exposure"], "public")
                self.assertEqual(callback["spec"]["ingressClassName"], "haproxy")
                self.assertNotIn("haproxy-ingress.github.io/allowlist-source-range", annotations)
                self.assertNotIn("haproxy-ingress.github.io/auth-url", annotations)
                self.assertNotIn("haproxy-ingress.github.io/auth-signin", annotations)
                self.assertEqual(callback["spec"]["tls"], [{"hosts": [host], "secretName": tls_secret}])
                path = callback["spec"]["rules"][0]["http"]["paths"]
                self.assertEqual(path[0]["path"], "/outpost.goauthentik.io")
                self.assertEqual(path[0]["backend"]["service"]["name"], "admin-authentik-outpost")

    def test_authcheck_and_callback_services_are_dedicated(self):
        for namespace in ("productivity", "media", "other", "ai"):
            with self.subTest(namespace=namespace):
                services = {
                    service["metadata"]["name"]: service
                    for service in self.documents
                    if service["kind"] == "Service"
                    and service["metadata"].get("namespace") == namespace
                    and service["metadata"]["name"].startswith("admin-authentik-")
                }
                self.assertEqual(set(services), {"admin-authentik-forward-auth", "admin-authentik-outpost"})
                self.assertIsNot(services["admin-authentik-forward-auth"], services["admin-authentik-outpost"])
                for service in services.values():
                    self.assertEqual(service["spec"]["type"], "ExternalName")
                    self.assertEqual(service["spec"]["externalName"], "authentik-server.identity.svc.cluster.local")
                    self.assertEqual(service["spec"]["ports"], [{"name": "http", "port": 80, "targetPort": 80}])

    def test_admin_providers_share_the_embedded_outpost(self):
        provider_ids = {
            "homepage-admin-provider",
            "research-provider",
            "qbit-provider",
            "radarr-provider",
            "sonarr-provider",
            "lidarr-provider",
            "prowlarr-provider",
            "unifi-provider", "opnsense-provider", "plex-provider", "collabora-admin-provider",
        }
        actual_provider_ids = {
            entry.get("id")
            for entry in self.identity
            if entry.get("model") == "authentik_providers_proxy.proxyprovider"
        }
        self.assertTrue(provider_ids <= actual_provider_ids)
        outpost = next(
            entry for entry in self.identity
            if entry.get("model") == "authentik_outposts.outpost"
            and entry["identifiers"].get("name") == "authentik Embedded Outpost"
        )
        self.assertTrue(provider_ids <= set(outpost["attrs"]["providers"]))
        self.assertTrue({
            "homepage-client-provider", "hypermind-provider", "uptime-kuma-provider"
        } <= set(outpost["attrs"]["providers"]))

    def test_every_admin_application_enforces_the_uuid_policy(self):
        for name, (_, host, _) in ADMIN_INGRESSES.items():
            slug = {"homepage": "homepage-admin", "opnsense-proxy": "opnsense"}.get(name, name)
            with self.subTest(application=slug):
                app = next(e for e in self.identity if e.get("id") == f"{slug}-application")
                self.assertEqual(app["attrs"]["policy_engine_mode"], "all")
                provider = next(e for e in self.identity if e.get("id") == f"{slug}-provider")
                self.assertEqual(provider["attrs"]["external_host"], f"https://{host}")
                self.assertEqual(provider["attrs"]["mode"], "forward_single")
                self.assertEqual(provider["attrs"]["intercept_header_auth"], "false")
                bindings = [e for e in self.identity
                            if e.get("model") == "authentik_policies.policybinding"
                            and e.get("state") != "absent"
                            and e["identifiers"].get("target") == f"{slug}-application"]
                self.assertEqual(len(bindings), 1)
                self.assertEqual(bindings[0]["identifiers"]["policy"], "everyday-admin-policy")

    def test_new_admin_sso_and_proxy_applications_remain_owner_only(self):
        for slug in ("argocd", "grafana", "harbor", "ceph", "unifi", "opnsense", "plex", "collabora-admin", "vault"):
            with self.subTest(application=slug):
                app = next(entry for entry in self.identity if entry.get("id") == f"{slug}-application")
                self.assertEqual(app["attrs"]["policy_engine_mode"], "all")
                bindings = [entry for entry in self.identity
                            if entry.get("model") == "authentik_policies.policybinding"
                            and entry["identifiers"].get("target") == f"{slug}-application"]
                self.assertEqual(len(bindings), 1)
                self.assertEqual(bindings[0]["identifiers"]["policy"], "everyday-admin-policy")

        for slug, callback in (("argocd", "/api/dex/callback"), ("grafana", "/login/generic_oauth"), ("harbor", "/c/oidc/callback")):
            provider = next(entry for entry in self.identity if entry.get("id") == f"{slug}-provider")
            self.assertEqual(provider["attrs"]["sub_mode"], "user_uuid")
            self.assertEqual(provider["attrs"]["redirect_uris"], [{
                "matching_mode": "strict", "url": f"https://{slug}.rcrumana.xyz{callback}",
                "redirect_uri_type": "authorization",
            }])

        ceph = next(entry for entry in self.identity if entry.get("id") == "ceph-provider")
        self.assertEqual(ceph["attrs"]["acs_url"], "https://ceph.rcrumana.xyz/auth/saml2")
        self.assertEqual(ceph["attrs"]["sign_assertion"], "true")
        self.assertEqual(ceph["attrs"]["sign_response"], "true")

        vault = next(entry for entry in self.identity if entry.get("id") == "vault-provider")
        self.assertEqual(vault["attrs"]["sub_mode"], "user_uuid")
        self.assertEqual({entry["url"] for entry in vault["attrs"]["redirect_uris"]}, {
            "https://secrets.rcrumana.xyz/ui/vault/auth/oidc/oidc/callback",
            "http://localhost:8250/oidc/callback", "http://127.0.0.1:8250/oidc/callback",
        })
        self.assertTrue(all(entry["matching_mode"] == "strict" for entry in vault["attrs"]["redirect_uris"]))

    def test_native_admin_sso_preserves_machine_and_recovery_authentication(self):
        dex = yaml.safe_load((ROOT / "cluster/bootstrap/argocd/patch-argocd-cm-identity.yaml").read_text())
        connector = yaml.safe_load(dex["data"]["dex.config"])["connectors"][0]
        self.assertEqual(connector["config"]["clientSecret"], "$argocd-oidc:client-secret")
        rbac = yaml.safe_load((ROOT / "cluster/bootstrap/argocd/patch-argocd-rbac-identity.yaml").read_text())["data"]
        self.assertEqual(rbac["policy.default"], "role:no-access")
        self.assertEqual(rbac["policy.csv"].strip(), "g, ryan.rumana+admin@gmail.com, role:admin")
        self.assertNotIn("admin.enabled", dex["data"])

        grafana = yaml.safe_load((ROOT / "cluster/platform/observability/monitoring/values.yaml").read_text())["grafana"]
        self.assertTrue(grafana["grafana.ini"]["auth.generic_oauth"]["auto_login"])
        self.assertFalse(grafana["grafana.ini"]["auth.anonymous"]["enabled"])
        self.assertEqual(grafana["envFromSecret"], "opensearch-admin-credentials")
        self.assertEqual(grafana["envValueFrom"]["GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET"]["secretKeyRef"]["name"], "grafana-oidc")

        harbor = yaml.safe_load((ROOT / "cluster/platform/registry/harbor/oidc-externalsecret.yaml").read_text())
        config = json.loads(harbor["spec"]["target"]["template"]["data"]["CONFIG_OVERWRITE_JSON"].replace("{{ .client_secret }}", "test-placeholder"))
        self.assertEqual(config["auth_mode"], "oidc_auth")
        self.assertTrue(config["oidc_verify_cert"])
        self.assertIn("groups", config["oidc_scope"].split(","))

    def test_explicit_user_exceptions_remain_independent(self):
        s3 = named(self.documents, "Ingress", "ceph-rgw-backups", "rook-ceph")
        self.assertEqual(s3["spec"]["ingressClassName"], "haproxy-restricted")
        self.assertEqual(s3["metadata"]["annotations"]["haproxy-ingress.github.io/allowlist-source-range"], PRIVATE_ALLOWLIST)
        seerr = named(self.documents, "Ingress", "jellyseerr", "media")
        self.assertNotIn("haproxy-ingress.github.io/auth-url", seerr["metadata"]["annotations"])
        vaultwarden = yaml.safe_load((ROOT / "cluster/apps/productivity/vaultwarden/deployment.yaml").read_text())
        env = vaultwarden["spec"]["template"]["spec"]["containers"][0]["env"]
        self.assertEqual(next(entry["value"] for entry in env if entry["name"] == "SSO_ENABLED"), "false")

    def test_native_api_exceptions_keep_their_browser_gates(self):
        for name, namespace, browser_name, paths in (
            ("qbit", "media", "qbit", ["/api/v2"]),
            ("prowlarr", "media", "prowlarr", ["/api"]),
            ("unifi", "productivity", "unifi", ["/api", "/proxy/network/api", "/proxy/network/v2/api", "/proxy/network/integration"]),
            ("opnsense", "other", "opnsense-proxy", ["/api"]),
            ("plex", "media", "plex", ["/"]),
        ):
            with self.subTest(application=name):
                api = named(self.documents, "Ingress", f"{name}-api", namespace)
                browser = named(self.documents, "Ingress", browser_name, namespace)
                annotations = api["metadata"]["annotations"]
                self.assertNotIn("haproxy-ingress.github.io/auth-url", annotations)
                self.assertNotIn("haproxy-ingress.github.io/auth-signin", annotations)
                self.assertEqual(api["spec"]["tls"], browser["spec"]["tls"])
                self.assertEqual(api["metadata"]["labels"], browser["metadata"]["labels"])
                self.assertEqual([p["path"] for p in api["spec"]["rules"][0]["http"]["paths"]], paths)
                self.assertTrue(all(p["pathType"] == "Prefix" for p in api["spec"]["rules"][0]["http"]["paths"]))
                # Backend-scoped traversal guards must also cover native paths.
                browser_service = browser["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
                for path in api["spec"]["rules"][0]["http"]["paths"]:
                    self.assertEqual(path["backend"]["service"], browser_service)
                snippet = browser["metadata"]["annotations"]["haproxy-ingress.github.io/config-backend-early"]
                self.assertIn("path,url_dec -m reg '(^|/)[.][.]?(/|$)'", snippet)
        plex = named(self.documents, "Ingress", "plex", "media")
        self.assertEqual(plex["spec"]["rules"][0]["http"]["paths"][0]["path"], "/web")
        self.assertIn("plex_web_decoded !plex_web_canonical", plex["metadata"]["annotations"]["haproxy-ingress.github.io/config-backend-early"])

    def test_native_sso_routes_use_the_declared_public_edge(self):
        for name, namespace, edge in (("argocd", "argocd", "direct"), ("grafana", "monitoring", "direct"), ("ceph-dashboard", "rook-ceph", "direct")):
            with self.subTest(application=name):
                ingress = named(self.documents, "Ingress", name, namespace)
                self.assertEqual(ingress["spec"]["ingressClassName"], "haproxy")
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/public-approved"], "true")
                self.assertEqual(ingress["metadata"]["labels"]["security.rcrumana.xyz/public-edge"], edge)
                self.assertNotIn("haproxy-ingress.github.io/auth-url", ingress["metadata"]["annotations"])
                self.assertNotIn("haproxy-ingress.github.io/allowlist-source-range", ingress["metadata"]["annotations"])

    def test_all_public_routes_use_direct_https(self):
        for ingress in self.documents:
            labels = ingress.get("metadata", {}).get("labels", {})
            if ingress.get("kind") == "Ingress" and labels.get("security.rcrumana.xyz/exposure") == "public":
                with self.subTest(ingress=ingress["metadata"]["name"]):
                    self.assertEqual(labels["security.rcrumana.xyz/public-edge"], "direct")
                    self.assertNotIn("haproxy-ingress.github.io/allowlist-source-range", ingress["metadata"].get("annotations", {}))

    def test_homepage_ui_cannot_bypass_haproxy_from_other_workloads(self):
        documents = render("cluster/apps/productivity/homepage")
        policy = named(documents, "CiliumNetworkPolicy", "homepage-ingress", "productivity")
        self.assertEqual(policy["spec"]["endpointSelector"]["matchLabels"]["app"], "homepage")
        ui_rules = [rule for rule in policy["spec"]["ingress"]
                    if any(port["port"] == "3000" for group in rule.get("toPorts", [])
                           for port in group["ports"])]
        self.assertEqual(len(ui_rules), 1)
        self.assertEqual(ui_rules[0]["fromEndpoints"], [{"matchLabels": {
            "k8s:io.kubernetes.pod.namespace": "ingress-haproxy",
            "k8s:app.kubernetes.io/name": "haproxy-ingress",
        }}])
        self.assertFalse(any("fromEntities" in rule or "fromCIDR" in rule
                             for rule in policy["spec"]["ingress"]))

    def test_shared_human_policy_replaces_old_kuma_and_hypermind_bindings(self):
        for app_id, legacy_group in (
            ("hypermind-application", "app-hypermind"),
            ("uptime-kuma-application", "app-uptime-kuma"),
        ):
            with self.subTest(application=app_id):
                bindings = [
                    entry for entry in self.identity
                    if entry.get("model") == "authentik_policies.policybinding"
                    and entry.get("identifiers", {}).get("target") == app_id
                ]
                self.assertTrue(any(
                    binding.get("state") == "absent"
                    and binding["identifiers"].get("group") == ["authentik_core.group", ["name", legacy_group]]
                    for binding in bindings
                ))
                self.assertTrue(any(
                    binding["identifiers"].get("policy") == "all-human-users-policy"
                    for binding in bindings
                ))

        groups = {
            entry["identifiers"]["name"]: entry
            for entry in self.foundation
            if entry.get("model") == "authentik_core.group"
        }
        for legacy_group in ("app-hypermind", "app-uptime-kuma"):
            self.assertIn(legacy_group, groups)
            self.assertNotIn("state", groups[legacy_group])
            self.assertNotIn("users", groups[legacy_group].get("attrs", {}))

        invitation = next(
            entry for entry in self.identity
            if entry.get("id") == "invitation-policy"
        )
        invitation_groups = invitation["attrs"]["expression"]
        self.assertIn('"app-uptime-kuma"', invitation_groups)
        self.assertIn('"app-openwebui"', invitation_groups)


if __name__ == "__main__":
    unittest.main()
