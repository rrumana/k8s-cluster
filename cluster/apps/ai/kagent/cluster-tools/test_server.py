import importlib.util
import json
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("server", Path(__file__).with_name("server.py"))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class Tests(unittest.TestCase):
    def test_rejects_traversal_secrets_mutations_and_extra_arguments(self):
        def forbidden(*args):
            self.fail("Invalid request reached the Kubernetes API")
        old = server.get
        server.get = forbidden
        try:
            for name, args in [
                ("kubectl_apply", {}),
                ("list_workloads", {"namespace": "default", "kind": "secrets"}),
                ("list_workloads", {"namespace": "../security", "kind": "pods"}),
                ("recent_events", {"namespace": "default?watch=true"}),
                ("cluster_overview", {"url": "http://unapproved"}),
            ]:
                with self.assertRaises(ValueError):
                    server.call(name, args)
        finally:
            server.get = old

    def test_pod_summary_drops_environment_and_configuration(self):
        old = server.get
        server.get = lambda *args: {"items": [{"metadata": {"name": "test", "annotations": {"private": "synthetic-secret"}}, "spec": {"nodeName": "eva-1", "containers": [{"env": [{"value": "synthetic-secret"}]}]}, "status": {"phase": "Running", "containerStatuses": [{"name": "app", "ready": True}]}}]}
        try:
            result = server.call("list_workloads", {"namespace": "default", "kind": "pods"})
            self.assertNotIn("synthetic-secret", json.dumps(result))
            self.assertEqual(result["items"][0]["node"], "eva-1")
        finally:
            server.get = old

    def test_event_secret_redaction(self):
        text = server.clean("token=synthetic-token Authorization: Bearer synthetic-bearer password=synthetic-password")
        self.assertNotIn("synthetic", text)
        self.assertEqual(text.count("[redacted]"), 3)


if __name__ == "__main__":
    unittest.main()
