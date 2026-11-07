"""Behavioral checks for the migration barrier; no live Kubernetes access."""
import importlib.util
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[1] / "cluster/apps/ai/openwebui/migration-guard.py"
spec = importlib.util.spec_from_file_location("migration_guard", path)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def pod(image):
    return {"spec": {"containers": [{"name": "openwebui", "image": image}]}}


class API:
    def __init__(self, image="new", pod_images=("new",), installed=True, stuck=False):
        self.image, self.pods, self.installed, self.stuck = image, pod_images, installed, stuck
        self.patches = []

    def __call__(self, method, path, body=None):
        if method == "PATCH":
            assert path == "/apis/apps/v1/namespaces/ai/deployments/openwebui/scale"
            self.patches.append(body)
            return {}
        if path.endswith("/deployments/openwebui"):
            if not self.installed:
                return None
            return {"spec": {"selector": {"matchLabels": {"app": "openwebui"}}, "template": pod(self.image)}}
        assert "labelSelector=app%3Dopenwebui" in path
        return {"items": [pod(i) for i in self.pods] if not self.patches or self.stuck else []}


class MigrationGuardTests(unittest.TestCase):
    def test_same_digest_does_not_scale_or_wait(self):
        api = API()
        self.assertEqual(guard.quiesce(api, "ai", "new"), "same-image-no-interruption")
        self.assertEqual(api.patches, [])

    def test_first_install_does_not_require_a_deployment(self):
        api = API(installed=False)
        self.assertEqual(guard.quiesce(api, "ai", "new"), "initial-install")
        self.assertEqual(api.patches, [])

    def test_changed_digest_scales_only_the_named_deployment(self):
        api = API(image="old", pod_images=("old", "old"))
        self.assertEqual(guard.quiesce(api, "ai", "new"), "changed-image-all-old-pods-stopped")
        self.assertEqual(api.patches, [{"spec": {"replicas": 0}}])

    def test_old_pods_are_not_ignored_when_deployment_already_has_target(self):
        api = API(image="new", pod_images=("old", "new"))
        self.assertEqual(guard.quiesce(api, "ai", "new"), "changed-image-all-old-pods-stopped")
        self.assertEqual(len(api.patches), 1)

    def test_stuck_or_terminating_pods_block_migration(self):
        api = API(image="old", pod_images=("old",), stuck=True)
        clock = iter([0, 0, 241])
        with self.assertRaisesRegex(RuntimeError, "must not start"):
            guard.quiesce(api, "ai", "new", clock=lambda: next(clock), sleep=lambda _: None)
        self.assertEqual(len(api.patches), 1)

    def test_api_failure_does_not_permit_migration(self):
        def unavailable(*args):
            raise OSError("unavailable")
        with self.assertRaises(OSError):
            guard.quiesce(unavailable, "ai", "new")


if __name__ == "__main__":
    unittest.main()
