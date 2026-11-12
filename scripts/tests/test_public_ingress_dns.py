"""Keep DNS proxy changes limited to approved records with matching targets."""

import importlib.util
from pathlib import Path
import unittest


SOURCE = Path(__file__).resolve().parents[2] / "scripts/sync-public-ingress-dns.py"
SPEC = importlib.util.spec_from_file_location("public_ingress_dns", SOURCE)
DNS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DNS)


class PublicIngressDnsTests(unittest.TestCase):
    def test_proxy_update_preserves_existing_apex_address(self):
        record = {"id": "existing", "type": "A", "content": "192.0.2.1", "proxied": True}
        self.assertEqual(DNS.proxy_updates("rcrumana.xyz", [record], {"192.0.2.1"}, False, True), [("rcrumana.xyz", "existing", False)])
        self.assertEqual(record["content"], "192.0.2.1")

    def test_existing_cname_is_idempotent(self):
        record = {"id": "existing", "type": "CNAME", "content": "direct.rcrumana.xyz", "proxied": False}
        self.assertEqual(DNS.proxy_updates("app.rcrumana.xyz", [record], {"192.0.2.1"}, False, True), [])

    def test_refuses_proxy_changes_without_explicit_flag(self):
        record = {"id": "existing", "type": "CNAME", "content": "direct.rcrumana.xyz", "proxied": True}
        with self.assertRaises(RuntimeError):
            DNS.proxy_updates("app.rcrumana.xyz", [record], {"192.0.2.1"}, False, False)

    def test_refuses_unrelated_targets_even_with_explicit_flag(self):
        for record_type, target in (("A", "192.0.2.99"), ("CNAME", "other.example.com")):
            with self.subTest(record_type=record_type):
                record = {"id": "existing", "type": record_type, "content": target, "proxied": True}
                with self.assertRaises(RuntimeError):
                    DNS.proxy_updates("app.rcrumana.xyz", [record], {"192.0.2.1"}, False, True)


if __name__ == "__main__":
    unittest.main()
