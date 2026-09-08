#!/usr/bin/env python3

import argparse
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/gitea-local-remotes.py"
SPEC = importlib.util.spec_from_file_location("gitea_local_remotes", SCRIPT)
assert SPEC and SPEC.loader
remotes = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = remotes
SPEC.loader.exec_module(remotes)


def run_git(path, *arguments, check=True):
    return subprocess.run(
        ["git", "-C", str(path), *arguments],
        check=check,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


class LocalRemoteHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inventory = remotes.load_inventory(
            REPO_ROOT / "docs/gitea-repository-migration.json"
        )

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def init_clone(self, name="hello_golang", origin=None):
        path = self.root / name
        path.mkdir()
        run_git(path, "init", "--initial-branch=main")
        run_git(
            path,
            "remote",
            "add",
            "origin",
            origin or f"git@github.com:rrumana/{name}.git",
        )
        (path / "README.md").write_text("fixture\n", encoding="utf-8")
        run_git(path, "add", "README.md")
        run_git(
            path,
            "-c",
            "user.name=Local Remote Test",
            "-c",
            "user.email=local-remote-test@example.invalid",
            "commit",
            "-m",
            "test fixture",
        )
        return path

    def test_git_url_parser_accepts_ssh_and_https(self):
        expected = ("github.com", "rrumana", "Example")
        self.assertEqual(
            expected,
            remotes.parse_git_url("git@github.com:rrumana/Example.git"),
        )
        self.assertEqual(
            expected,
            remotes.parse_git_url("https://github.com/rrumana/Example.GIT"),
        )
        self.assertIsNone(remotes.parse_git_url("../local-repository"))

    def test_historical_source_alias_selects_canonical_repository(self):
        rule = remotes.classify_url(
            self.inventory,
            "git@github.com:rrumana/game_of_life_reverse.git",
        )
        self.assertIsNotNone(rule)
        self.assertEqual("Reverse_Game_Of_Life", rule.destination_name)
        selected = remotes.selected_rules(
            self.inventory,
            ["k8s-homelab-2"],
        )
        self.assertEqual(
            {"k8s-cluster"},
            {item.destination_name for item in selected},
        )

    def test_rewrite_preserves_dirty_worktree_and_disables_github_push(self):
        path = self.init_clone()
        dirty_file = path / "unfinished.txt"
        dirty_file.write_text("do not touch\n", encoding="utf-8")

        plan = remotes.plan_clone(self.inventory, path)
        self.assertIsNotNone(plan)
        self.assertTrue(plan.dirty)
        remotes.rewrite_clone(self.inventory, plan, fetch=False)

        self.assertEqual("do not touch\n", dirty_file.read_text(encoding="utf-8"))
        self.assertEqual(
            "git@ssh.git.rcrumana.xyz:rcrumana/hello_golang.git",
            run_git(path, "remote", "get-url", "origin").stdout.strip(),
        )
        self.assertEqual(
            "git@github.com:rrumana/hello_golang.git",
            run_git(path, "remote", "get-url", "github").stdout.strip(),
        )
        self.assertEqual(
            (
                "disabled://github-mirror-is-read-only/"
                "rrumana/hello_golang.git"
            ),
            run_git(path, "remote", "get-url", "--push", "github").stdout.strip(),
        )
        self.assertEqual(
            "origin",
            run_git(path, "config", "--get", "remote.pushDefault").stdout.strip(),
        )
        rejected_push = run_git(
            path,
            "push",
            "github",
            "HEAD:refs/heads/must-not-exist",
            check=False,
        )
        self.assertNotEqual(0, rejected_push.returncode)
        self.assertIn("remote-disabled", rejected_push.stderr)
        self.assertEqual([], remotes.plan_clone(self.inventory, path).actions)

    def test_branch_tracking_moves_from_github_to_origin(self):
        path = self.init_clone()
        run_git(
            path,
            "remote",
            "add",
            "github",
            "git@github.com:rrumana/hello_golang.git",
        )
        run_git(path, "config", "branch.main.remote", "github")
        run_git(path, "config", "branch.main.merge", "refs/heads/main")
        run_git(path, "config", "branch.main.pushRemote", "github")

        plan = remotes.plan_clone(self.inventory, path)
        self.assertEqual(["main"], plan.tracking_branches)
        self.assertEqual(["main"], plan.push_branches)
        remotes.rewrite_clone(self.inventory, plan, fetch=False)

        self.assertEqual(
            "origin",
            run_git(path, "config", "--get", "branch.main.remote").stdout.strip(),
        )
        self.assertEqual(
            "refs/heads/main",
            run_git(path, "config", "--get", "branch.main.merge").stdout.strip(),
        )
        self.assertEqual(
            "origin",
            run_git(path, "config", "--get", "branch.main.pushRemote").stdout.strip(),
        )

    def test_unmanaged_origin_is_ignored(self):
        path = self.init_clone(
            name="someone-elses-repository",
            origin="git@github.com:another-owner/example.git",
        )
        self.assertIsNone(remotes.plan_clone(self.inventory, path))

    def test_unmanaged_github_remote_collision_stops_rewrite(self):
        path = self.init_clone()
        run_git(
            path,
            "remote",
            "add",
            "github",
            "git@github.com:another-owner/do-not-overwrite.git",
        )
        with self.assertRaisesRegex(
            remotes.RemoteMigrationError,
            "not the managed GitHub repository",
        ):
            remotes.plan_clone(self.inventory, path)

    def test_nested_repository_is_not_discovered(self):
        outer = self.init_clone()
        nested = outer / "vendor" / "nested"
        nested.mkdir(parents=True)
        run_git(nested, "init")
        self.assertEqual([outer], remotes.discover_clones([self.root]))

    def test_apply_requires_explicit_execute(self):
        args = argparse.Namespace(execute=False)
        with self.assertRaisesRegex(
            remotes.RemoteMigrationError,
            "requires --execute",
        ):
            remotes.command_apply(args)


if __name__ == "__main__":
    unittest.main()
