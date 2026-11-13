"""Security boundaries for the owner gateway and isolated client credentials."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts.tests.test_admin_forward_auth import ROOT, ADMIN_UUID, User, blueprint_entries, evaluate, render, named


class RemoteAccessContracts(unittest.TestCase):
    def test_owner_claim_cannot_be_obtained_by_another_or_inactive_account(self):
        _, entries = blueprint_entries()
        mapping = next(x for x in entries if x.get("id") == "homelab-owner-scope")
        expression = mapping["attrs"]["expression"]
        self.assertEqual(evaluate(expression, User(uuid=ADMIN_UUID)), {"homelab_owner_uuid": ADMIN_UUID})
        for user in (User(), User(uuid=ADMIN_UUID, is_active=False), User(uuid=ADMIN_UUID, is_authenticated=False), User(uuid=ADMIN_UUID, type="service_account")):
            self.assertEqual(evaluate(expression, user), {})

    def test_routes_and_api_impersonation_are_owner_only(self):
        documents = render("cluster/apps/identity/remote-access")
        role = named(documents, "ClusterRole", "homelab-pomerium-impersonation")
        self.assertEqual(role["rules"], [{"apiGroups": [""], "resources": ["users"], "resourceNames": ["ryan.rumana+admin@gmail.com"], "verbs": ["impersonate"]}])
        config = yaml.safe_load((ROOT / "cluster/apps/identity/remote-access/config.yaml").read_text())
        self.assertNotIn("groups", config["idp_scopes"])
        self.assertIn("offline_access", config["idp_scopes"])
        _, entries = blueprint_entries()
        provider = next(x for x in entries if x.get("id") == "pomerium-provider")
        self.assertIn("scope-offline_access", repr(provider["attrs"]["property_mappings"]))
        # The derived PKCE cookie has Path=/oauth2/callback, so __Host- is invalid.
        self.assertTrue(config["cookie_name"].startswith("__Secure-"))
        for route in config["routes"]:
            clauses = route["policy"][0]["allow"]["and"]
            self.assertIn({"claim/homelab_owner_uuid": {"has": ADMIN_UUID}}, clauses)
            self.assertNotIn("allow_public_unauthenticated_access", route)
            self.assertNotIn("tls_skip_verify", route)
            if "kubernetes_service_account_token_file" in route:
                self.assertIn("Impersonate-Group", route["remove_request_headers"])
            if route["from"].startswith("ssh:"):
                self.assertIn({"ssh_username": {"is": "rcrumana"}}, clauses)
        nodes = json.loads((ROOT / "scripts/remote-access/nodes.json").read_text())
        self.assertEqual(set(nodes), {"eva-1", "eva-2", "eva-3", "eva-4", "spark-1", "spark-2"})
        self.assertEqual(
            {r["from"]: r["to"] for r in config["routes"] if r["from"].startswith("ssh:")},
            {"ssh://" + node: "ssh://" + address + ":22" for node, address in nodes.items()},
        )
        ingress = named(documents, "Ingress", "remote-admin")
        self.assertEqual(ingress["metadata"]["annotations"]["haproxy-ingress.github.io/ssl-passthrough"], "true")
        deployment = named(documents, "Deployment", "pomerium")
        pod = deployment["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertIn("target.chmod(0o600)", pod["initContainers"][0]["args"][0])

    def test_client_enrollment_adds_all_node_aliases_and_preserves_work_profiles(self):
        spec = importlib.util.spec_from_file_location("configure_access", ROOT / "scripts/remote-access/configure.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        nodes = json.loads((ROOT / "scripts/remote-access/nodes.json").read_text())
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            prefix = home / ".local/share/rcrumana/access/bin"
            prefix.mkdir(parents=True)
            (prefix / "pomerium-cli").touch()
            (home / ".ssh").mkdir()
            identity = home / ".ssh/homelab-sso"
            identity.write_text("existing-client-binding")
            work_ssh = "Host work\n    HostName work.example\n"
            (home / ".ssh/config").write_text(work_ssh)
            (home / ".kube").mkdir()
            work_kube = '{"current-context":"work"}\n'
            (home / ".kube/config").write_text(work_kube)
            with patch.object(module.Path, "home", return_value=home), patch.object(sys, "argv", ["configure.py"]), contextlib.redirect_stdout(io.StringIO()):
                module.main()
                module.main()
            self.assertEqual(identity.read_text(), "existing-client-binding")
            self.assertEqual((home / ".kube/config").read_text(), work_kube)
            self.assertEqual((home / ".ssh/config").read_text(), "Include ~/.config/rcrumana/ssh.conf\n" + work_ssh)
            profile = home / ".config/rcrumana/ssh.conf"
            for node in nodes:
                options = subprocess.check_output(["ssh", "-G", "-F", str(profile), "homelab-" + node], text=True, stderr=subprocess.DEVNULL)
                self.assertIn("user rcrumana@" + node + "\n", options)
                self.assertIn("hostname ssh.rcrumana.xyz\n", options)
                self.assertIn("stricthostkeychecking true\n", options)
                self.assertIn("proxycommand " + str(prefix / "pomerium-cli") + " tcp --listen - %h:%p\n", options)

    def test_vault_login_never_reuses_or_overwrites_work_credentials(self):
        source = ROOT / "scripts/remote-access/homelab-vault"
        loader = importlib.machinery.SourceFileLoader("homelab_vault", str(source))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            work_cache = home / ".vault-token"
            work_cache.write_text("test-work-token")
            response = subprocess.CompletedProcess([], 0, json.dumps({"auth": {"client_token": "test-homelab-token"}}).encode())
            with patch.object(module.Path, "home", return_value=home), patch.object(module.sys, "argv", ["homelab-vault", "login"]), patch.dict(os.environ, {"VAULT_TOKEN": "test-work-token", "VAULT_SKIP_VERIFY": "true", "VAULT_CACERT": "/work/ca.crt"}), patch.object(module.subprocess, "run", return_value=response) as run, contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(module.main(), 0)
                command = run.call_args.args[0]
                self.assertIn("-no-store", command)
                self.assertEqual(run.call_args.kwargs["env"]["VAULT_TOKEN"], "homelab-no-session")
                self.assertNotIn("VAULT_SKIP_VERIFY", run.call_args.kwargs["env"])
                self.assertNotIn("VAULT_CACERT", run.call_args.kwargs["env"])
            self.assertEqual(work_cache.read_text(), "test-work-token")
            self.assertNotIn("test-homelab-token", output.getvalue())
            cache = home / ".local/state/rcrumana/vault/token"
            self.assertEqual(cache.read_text(), "test-homelab-token")
            self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
