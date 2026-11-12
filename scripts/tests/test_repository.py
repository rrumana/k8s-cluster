"""Exercise repository policy against disposable Git repositories."""

import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location(
    "repository_check", Path(__file__).resolve().parents[1] / "check-repository.py",
)
policy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(policy)


class RepositoryPolicy(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="repository-check-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "--quiet")
        self.write("README.md", "[Operations](docs/operations.md)\n")
        for name in policy.GUIDES:
            self.write("docs/" + name, "# Maintained guide\n")

    def git(self, *arguments):
        subprocess.run(["git", *arguments], cwd=self.root, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, path, content="example\n"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def test_guides_and_legal_and_machine_inputs_are_allowed(self):
        for path in ["LICENSE.md", "vendor/LICENSE", "vendor/NOTICE.txt",
                     "scripts/tests/requirements-ai.txt", "vendor/chart/templates/NOTES.txt"]:
            self.write(path)
        self.assertEqual(policy.check(self.root), [])

    def test_misplaced_and_generated_docs_are_rejected(self):
        self.write("cluster/app/README.md")
        self.write("docs/benchmarks/run.json")
        self.write("docs/incident.md")
        self.write("report.txt")
        self.assertEqual(len(policy.check(self.root)), 4)

    def test_ignored_scratch_is_ignored_but_force_tracked_scratch_is_rejected(self):
        self.write(".gitignore", ".tmp/\nartifacts/\n")
        self.write(".tmp/result.json")
        self.write("artifacts/result.json")
        self.assertEqual(policy.check(self.root), [])
        self.git("add", "-f", ".tmp/result.json")
        self.assertIn("generated scratch", policy.check(self.root)[0])

    def test_links_validate_untracked_targets_and_ignore_code_and_external_urls(self):
        self.write("source.py")
        self.write("docs/operations.md", '[Code](../source.py) [Web](https://example.invalid/a)\n'
                   '```sh\n[Example](not-a-link)\n```\n')
        self.assertEqual(policy.check(self.root), [])
        (self.root / "source.py").unlink()
        self.assertIn("broken local link", policy.check(self.root)[0])

    def test_missing_guide_and_links_outside_repository_are_rejected(self):
        (self.root / "docs/media.md").unlink()
        self.write("docs/operations.md", "[Outside](../../outside)\n")
        failures = policy.check(self.root)
        self.assertEqual(len(failures), 2)
        self.assertTrue(any("missing" in failure for failure in failures))
        self.assertTrue(any("leaves the repository" in failure for failure in failures))

    def test_deleted_tracked_reports_do_not_block_cleanup(self):
        self.write("old-report.txt")
        self.git("add", "old-report.txt")
        (self.root / "old-report.txt").unlink()
        self.assertEqual(policy.check(self.root), [])


if __name__ == "__main__":
    unittest.main()
