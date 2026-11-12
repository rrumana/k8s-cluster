"""Test owner-only Vault OIDC reconciliation without touching machine auth."""

from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest


SOURCE = Path(__file__).resolve().parents[2] / "cluster/platform/base/security/vault-identity/reconcile.py"
SPEC = importlib.util.spec_from_file_location("vault_identity", SOURCE)
IDENTITY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(IDENTITY)


class VaultIdentityTests(unittest.TestCase):
    def setUp(self):
        self.state = {"sys/auth": {"data": {"kubernetes/": {"type": "kubernetes"}}}}
        self.writes = []

    def request(self, method, path, payload=None, missing_ok=False):
        if method == "GET":
            if path not in self.state:
                self.assertTrue(missing_ok)
                return None
            return deepcopy(self.state[path])
        self.writes.append((method, path, deepcopy(payload)))
        if path == "sys/auth/oidc":
            self.state["sys/auth"]["data"]["oidc/"] = {"type": payload["type"]}
        else:
            self.state[path] = {"data": deepcopy(payload)}
        return {}

    def reconcile(self):
        IDENTITY.reconcile(self.request, "test-client-secret", 'path "kv/data/apps/*" { capabilities = ["read"] }')

    def test_scoped_owner_and_machine_authentication_preserved_on_repeated_reconcile(self):
        self.reconcile()
        state = deepcopy(self.state)
        self.reconcile()
        self.assertEqual(self.state, state)
        self.assertEqual(self.state["sys/auth"]["data"]["kubernetes/"], {"type": "kubernetes"})
        role = self.state["auth/oidc/role/homelab-owner"]["data"]
        self.assertEqual(role["bound_subject"], IDENTITY.OWNER_SUBJECT)
        self.assertEqual(role["token_policies"], ["homelab-owner"])
        self.assertEqual(role["token_max_ttl"], "8h")
        self.assertIn("http://localhost:8250/oidc/callback", role["allowed_redirect_uris"])
        self.assertEqual({path for _, path, _ in self.writes}, {
            "sys/auth/oidc", "sys/auth/oidc/tune", "auth/oidc/config",
            "auth/oidc/role/homelab-owner", "sys/policies/acl/homelab-owner",
        })

    def test_refuses_existing_non_oidc_mount(self):
        self.state["sys/auth"]["data"]["oidc/"] = {"type": "userpass"}
        with self.assertRaisesRegex(RuntimeError, "another authentication type"):
            self.reconcile()
        self.assertEqual(self.writes, [])

    def test_refuses_replacing_another_identity_provider(self):
        self.state["sys/auth"]["data"]["oidc/"] = {"type": "oidc"}
        self.state["auth/oidc/config"] = {"data": {"oidc_discovery_url": "https://other.example.com"}}
        with self.assertRaisesRegex(RuntimeError, "existing Vault identity provider"):
            self.reconcile()
        self.assertEqual(self.writes, [])

    def test_refuses_reassigning_existing_owner(self):
        self.state["sys/auth"]["data"]["oidc/"] = {"type": "oidc"}
        self.state["auth/oidc/role/homelab-owner"] = {"data": {"bound_subject": "another-owner"}}
        with self.assertRaisesRegex(RuntimeError, "another Vault owner"):
            self.reconcile()
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
