#!/usr/bin/env python3
"""Rewrite owned local clones to authoritative Gitea remotes.

The committed repository migration inventory is the only ownership allowlist.
The tool never stages, commits, or pushes and does not require a clean worktree.
``plan`` is read-only; ``apply`` requires ``--execute`` and preserves GitHub as
a fetch remote whose push URL uses an intentionally unsupported URL scheme.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = REPO_ROOT / "docs/gitea-repository-migration.json"
DEFAULT_SCAN_ROOT = REPO_ROOT.parent
ORIGIN_FETCH_REFSPEC = "+refs/heads/*:refs/remotes/origin/*"
GITHUB_FETCH_REFSPEC = "+refs/heads/*:refs/remotes/github/*"


class RemoteMigrationError(RuntimeError):
    """An expected, user-actionable local migration failure."""


@dataclass(frozen=True)
class RepositoryRule:
    source_name: str
    destination_name: str
    default_branch: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Inventory:
    github_owner: str
    github_host: str
    github_user: str
    gitea_owner: str
    gitea_host: str
    gitea_web_host: str
    gitea_user: str
    rules: tuple[RepositoryRule, ...]
    github_names: dict[str, RepositoryRule]
    gitea_names: dict[str, RepositoryRule]

    def github_url(self, rule: RepositoryRule) -> str:
        return (
            f"{self.github_user}@{self.github_host}:"
            f"{self.github_owner}/{rule.source_name}.git"
        )

    def gitea_url(self, rule: RepositoryRule) -> str:
        return (
            f"{self.gitea_user}@{self.gitea_host}:"
            f"{self.gitea_owner}/{rule.destination_name}.git"
        )

    def disabled_github_push_url(self, rule: RepositoryRule) -> str:
        return (
            "disabled://github-mirror-is-read-only/"
            f"{self.github_owner}/{rule.source_name}.git"
        )


@dataclass
class ClonePlan:
    path: Path
    rule: RepositoryRule
    dirty: bool
    actions: list[str]
    tracking_branches: list[str]
    push_branches: list[str]


def load_inventory(path: Path) -> Inventory:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise RemoteMigrationError(f"manifest not found: {path}") from error
    except json.JSONDecodeError as error:
        raise RemoteMigrationError(f"invalid JSON in {path}: {error}") from error

    if manifest.get("schemaVersion") != 1:
        raise RemoteMigrationError("manifest schemaVersion must be 1")
    github = manifest.get("github", {})
    gitea = manifest.get("gitea", {})
    required = {
        "github.owner": github.get("owner"),
        "github.gitHost": github.get("gitHost"),
        "github.sshUser": github.get("sshUser"),
        "gitea.owner": gitea.get("owner"),
        "gitea.apiUrl": gitea.get("apiUrl"),
        "gitea.sshHost": gitea.get("sshHost"),
        "gitea.sshUser": gitea.get("sshUser"),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise RemoteMigrationError(
            f"manifest is missing local-remote settings: {', '.join(missing)}"
        )

    rules: list[RepositoryRule] = []
    github_names: dict[str, RepositoryRule] = {}
    gitea_names: dict[str, RepositoryRule] = {}
    for entry in manifest.get("repositories", []):
        if not entry.get("enabled", False):
            continue
        rule = RepositoryRule(
            source_name=entry["sourceName"],
            destination_name=entry["destinationName"],
            default_branch=entry["defaultBranch"],
            aliases=tuple(entry.get("sourceAliases", [])),
        )
        rules.append(rule)
        for name in (rule.source_name, *rule.aliases):
            key = name.casefold()
            if key in github_names and github_names[key] != rule:
                raise RemoteMigrationError(
                    f"duplicate GitHub repository name or alias: {name}"
                )
            github_names[key] = rule
        destination_key = rule.destination_name.casefold()
        if destination_key in gitea_names:
            raise RemoteMigrationError(
                f"duplicate Gitea repository name: {rule.destination_name}"
            )
        gitea_names[destination_key] = rule

    if not rules:
        raise RemoteMigrationError("manifest contains no enabled repositories")
    return Inventory(
        github_owner=github["owner"],
        github_host=github["gitHost"],
        github_user=github["sshUser"],
        gitea_owner=gitea["owner"],
        gitea_host=gitea["sshHost"],
        gitea_web_host=str(urllib.parse.urlparse(gitea["apiUrl"]).hostname),
        gitea_user=gitea["sshUser"],
        rules=tuple(rules),
        github_names=github_names,
        gitea_names=gitea_names,
    )


def parse_git_url(url: str) -> tuple[str, str, str] | None:
    """Return lower-case host, owner, and repository for a network Git URL."""
    url = url.strip()
    if not url or url.startswith("disabled://"):
        return None
    if "://" in url:
        parsed = urllib.parse.urlparse(url)
        if not parsed.hostname:
            return None
        host = parsed.hostname
        path = parsed.path
    else:
        match = re.match(r"^(?:[^@/:]+@)?([^/:]+):(.+)$", url)
        if not match:
            return None
        host, path = match.groups()
    parts = [part for part in path.strip("/").split("/") if part]
    if len(parts) != 2:
        return None
    owner, repository = parts
    if repository.casefold().endswith(".git"):
        repository = repository[:-4]
    if not owner or not repository:
        return None
    return host.casefold(), owner, repository


def classify_url(inventory: Inventory, url: str) -> RepositoryRule | None:
    parsed = parse_git_url(url)
    if parsed is None:
        return None
    host, owner, repository = parsed
    if (
        host == inventory.github_host.casefold()
        and owner.casefold() == inventory.github_owner.casefold()
    ):
        rule = inventory.github_names.get(repository.casefold())
        if rule is None:
            raise RemoteMigrationError(
                f"owned GitHub URL is absent from the inventory: {url}"
            )
        return rule
    if (
        host in {inventory.gitea_host.casefold(), inventory.gitea_web_host.casefold()}
        and owner.casefold() == inventory.gitea_owner.casefold()
    ):
        rule = inventory.gitea_names.get(repository.casefold())
        if rule is None:
            raise RemoteMigrationError(
                f"owned Gitea URL is absent from the inventory: {url}"
            )
        return rule
    return None


def git(
    path: Path,
    *arguments: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(path), *arguments],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RemoteMigrationError(
            f"git -C {path} {' '.join(arguments)} failed: {detail}"
        )
    return result


def config_values(path: Path, key: str) -> list[str]:
    result = git(path, "config", "--get-all", key, check=False)
    if result.returncode not in (0, 1):
        raise RemoteMigrationError(
            f"unable to read {key} in {path}: {result.stderr.strip()}"
        )
    return [line for line in result.stdout.splitlines() if line]


def set_single_config(path: Path, key: str, value: str) -> None:
    result = git(path, "config", "--unset-all", key, check=False)
    if result.returncode not in (0, 1, 5):
        raise RemoteMigrationError(
            f"unable to clear {key} in {path}: {result.stderr.strip()}"
        )
    git(path, "config", "--add", key, value)


def remote_names(path: Path) -> set[str]:
    return set(git(path, "remote").stdout.split())


def discover_clones(scan_roots: Iterable[Path]) -> list[Path]:
    clones: set[Path] = set()
    for scan_root in scan_roots:
        root = scan_root.expanduser().resolve()
        if not root.is_dir():
            raise RemoteMigrationError(f"scan root is not a directory: {root}")
        for current, directories, files in os.walk(root, followlinks=False):
            directories.sort()
            if ".git" in directories or ".git" in files:
                clones.add(Path(current))
                directories[:] = []
    return sorted(clones, key=lambda path: str(path).casefold())


def origin_rule(inventory: Inventory, path: Path) -> RepositoryRule | None:
    urls = config_values(path, "remote.origin.url")
    if not urls:
        return None
    matches = [classify_url(inventory, url) for url in urls]
    owned = {match for match in matches if match is not None}
    if owned and any(match is None for match in matches):
        raise RemoteMigrationError(
            f"origin in {path} mixes managed and unmanaged fetch URLs"
        )
    if len(owned) > 1:
        names = ", ".join(sorted(rule.destination_name for rule in owned))
        raise RemoteMigrationError(
            f"origin in {path} refers to multiple owned repositories: {names}"
        )
    return next(iter(owned), None)


def branches_using_remote(path: Path, setting: str, remote: str) -> list[str]:
    result = git(
        path,
        "config",
        "--get-regexp",
        rf"^branch\..*\.{setting}$",
        check=False,
    )
    if result.returncode not in (0, 1):
        raise RemoteMigrationError(
            f"unable to inspect branch tracking in {path}: {result.stderr.strip()}"
        )
    branches: list[str] = []
    for line in result.stdout.splitlines():
        try:
            key, value = line.split(maxsplit=1)
        except ValueError:
            continue
        if value != remote:
            continue
        branches.append(key[len("branch.") : -len(f".{setting}")])
    return sorted(branches)


def plan_clone(inventory: Inventory, path: Path) -> ClonePlan | None:
    rule = origin_rule(inventory, path)
    if rule is None:
        return None
    names = remote_names(path)
    expected_origin = inventory.gitea_url(rule)
    expected_github = inventory.github_url(rule)
    expected_disabled_push = inventory.disabled_github_push_url(rule)
    actions: list[str] = []

    if "github" in names:
        github_urls = config_values(path, "remote.github.url")
        github_rules = [classify_url(inventory, url) for url in github_urls]
        if not github_urls:
            raise RemoteMigrationError(
                f"existing github remote in {path} has no fetch URL"
            )
        if any(item is None for item in github_rules) or set(github_rules) != {rule}:
            raise RemoteMigrationError(
                f"existing github remote in {path} is not the managed GitHub repository"
            )
    else:
        actions.append(f"add github fetch remote {expected_github}")

    if config_values(path, "remote.origin.url") != [expected_origin]:
        actions.append(f"set origin fetch URL to {expected_origin}")
    if config_values(path, "remote.origin.pushurl") != [expected_origin]:
        actions.append(f"set origin push URL to {expected_origin}")
    if config_values(path, "remote.origin.fetch") != [ORIGIN_FETCH_REFSPEC]:
        actions.append("set origin to fetch all branches")
    if config_values(path, "remote.github.url") != [expected_github]:
        actions.append(f"set github fetch URL to {expected_github}")
    if config_values(path, "remote.github.pushurl") != [expected_disabled_push]:
        actions.append("disable direct pushes to the github mirror")
    if config_values(path, "remote.github.fetch") != [GITHUB_FETCH_REFSPEC]:
        actions.append("set github to fetch all branches")
    if config_values(path, "remote.pushDefault") != ["origin"]:
        actions.append("set remote.pushDefault=origin")

    branches = branches_using_remote(path, "remote", "github")
    for branch in branches:
        actions.append(f"move branch {branch!r} tracking from github to origin")
    push_branches = branches_using_remote(path, "pushRemote", "github")
    for branch in push_branches:
        actions.append(f"move branch {branch!r} push target from github to origin")
    dirty = bool(git(path, "status", "--porcelain").stdout)
    return ClonePlan(path, rule, dirty, actions, branches, push_branches)


def selected_rules(
    inventory: Inventory,
    names: list[str],
) -> set[RepositoryRule] | None:
    if not names:
        return None
    selected: set[RepositoryRule] = set()
    for name in names:
        key = name.casefold()
        rule = inventory.github_names.get(key) or inventory.gitea_names.get(key)
        if rule is None:
            raise RemoteMigrationError(
                f"repository is absent from the inventory: {name}"
            )
        selected.add(rule)
    return selected


def build_plans(
    inventory: Inventory,
    roots: list[Path],
    repositories: list[str],
) -> tuple[list[ClonePlan], int]:
    selected = selected_rules(inventory, repositories)
    plans: list[ClonePlan] = []
    ignored = 0
    errors: list[str] = []
    for path in discover_clones(roots):
        try:
            plan = plan_clone(inventory, path)
        except RemoteMigrationError as error:
            errors.append(str(error))
            continue
        if plan is None or (selected is not None and plan.rule not in selected):
            ignored += 1
            continue
        plans.append(plan)
    if errors:
        raise RemoteMigrationError(
            "local clone inventory failed:\n  - " + "\n  - ".join(errors)
        )
    return plans, ignored


def print_plans(plans: list[ClonePlan], ignored: int) -> None:
    changed = 0
    dirty = 0
    for plan in plans:
        state = "dirty" if plan.dirty else "clean"
        dirty += int(plan.dirty)
        if plan.actions:
            changed += 1
            print(f"CHANGE {plan.path} [{plan.rule.destination_name}; {state}]")
            for action in plan.actions:
                print(f"  - {action}")
        else:
            print(f"OK     {plan.path} [{plan.rule.destination_name}; {state}]")
    print(
        f"Summary: managed={len(plans)} changes={changed} dirty={dirty} "
        f"ignored={ignored}"
    )


def rewrite_clone(inventory: Inventory, plan: ClonePlan, *, fetch: bool = True) -> None:
    path = plan.path
    rule = plan.rule
    names = remote_names(path)
    if "github" not in names:
        git(path, "remote", "add", "github", inventory.github_url(rule))

    set_single_config(path, "remote.github.url", inventory.github_url(rule))
    set_single_config(
        path,
        "remote.github.pushurl",
        inventory.disabled_github_push_url(rule),
    )
    set_single_config(
        path,
        "remote.github.fetch",
        GITHUB_FETCH_REFSPEC,
    )
    set_single_config(path, "remote.origin.url", inventory.gitea_url(rule))
    set_single_config(path, "remote.origin.pushurl", inventory.gitea_url(rule))
    set_single_config(path, "remote.origin.fetch", ORIGIN_FETCH_REFSPEC)
    set_single_config(path, "remote.pushDefault", "origin")
    for branch in plan.tracking_branches:
        set_single_config(path, f"branch.{branch}.remote", "origin")
    for branch in plan.push_branches:
        set_single_config(path, f"branch.{branch}.pushRemote", "origin")

    if fetch:
        git(path, "fetch", "--prune", "origin")
        git(path, "fetch", "--prune", "github")


def verify_clone(inventory: Inventory, path: Path, rule: RepositoryRule) -> list[str]:
    problems: list[str] = []
    expected = {
        "remote.origin.url": [inventory.gitea_url(rule)],
        "remote.origin.pushurl": [inventory.gitea_url(rule)],
        "remote.origin.fetch": [ORIGIN_FETCH_REFSPEC],
        "remote.github.url": [inventory.github_url(rule)],
        "remote.github.pushurl": [inventory.disabled_github_push_url(rule)],
        "remote.github.fetch": [GITHUB_FETCH_REFSPEC],
        "remote.pushDefault": ["origin"],
    }
    for key, value in expected.items():
        actual = config_values(path, key)
        if actual != value:
            problems.append(f"{key}={actual!r}, expected {value!r}")
    branches = branches_using_remote(path, "remote", "github")
    if branches:
        problems.append(f"branches still tracking github: {', '.join(branches)}")
    push_branches = branches_using_remote(path, "pushRemote", "github")
    if push_branches:
        problems.append(
            f"branches still pushing to github: {', '.join(push_branches)}"
        )

    origin_ref = git(
        path,
        "rev-parse",
        "--verify",
        f"refs/remotes/origin/{rule.default_branch}",
        check=False,
    )
    github_ref = git(
        path,
        "rev-parse",
        "--verify",
        f"refs/remotes/github/{rule.default_branch}",
        check=False,
    )
    if origin_ref.returncode != 0:
        problems.append(f"missing origin/{rule.default_branch} remote-tracking ref")
    if github_ref.returncode != 0:
        problems.append(f"missing github/{rule.default_branch} remote-tracking ref")
    if origin_ref.returncode == 0 and github_ref.returncode == 0:
        if origin_ref.stdout.strip() != github_ref.stdout.strip():
            problems.append(
                f"default branch differs: origin={origin_ref.stdout.strip()} "
                f"github={github_ref.stdout.strip()}"
            )
    return problems


def command_plan(args: argparse.Namespace) -> int:
    inventory = load_inventory(args.manifest)
    plans, ignored = build_plans(inventory, args.root, args.repository)
    print_plans(plans, ignored)
    return 0


def command_apply(args: argparse.Namespace) -> int:
    if not args.execute:
        raise RemoteMigrationError("apply requires --execute after reviewing plan")
    inventory = load_inventory(args.manifest)
    plans, ignored = build_plans(inventory, args.root, args.repository)
    print_plans(plans, ignored)
    for index, plan in enumerate(plans, start=1):
        print(f"[{index}/{len(plans)}] rewriting {plan.path}")
        rewrite_clone(inventory, plan)
        problems = verify_clone(inventory, plan.path, plan.rule)
        if problems:
            raise RemoteMigrationError(
                f"verification failed for {plan.path}: " + "; ".join(problems)
            )
    print(
        f"Rewrote and verified {len(plans)} owned local clone(s); "
        "nothing was pushed."
    )
    return 0


def command_verify(args: argparse.Namespace) -> int:
    inventory = load_inventory(args.manifest)
    plans, ignored = build_plans(inventory, args.root, args.repository)
    failures = 0
    for plan in plans:
        problems = verify_clone(inventory, plan.path, plan.rule)
        if problems:
            failures += 1
            print(f"FAIL {plan.path} [{plan.rule.destination_name}]")
            for problem in problems:
                print(f"  - {problem}")
        else:
            print(f"OK   {plan.path} [{plan.rule.destination_name}]")
    print(f"Summary: managed={len(plans)} failed={failures} ignored={ignored}")
    return 1 if failures else 0


def add_selection_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root",
        action="append",
        type=Path,
        default=[],
        help=f"workspace root to scan; repeatable (default: {DEFAULT_SCAN_ROOT})",
    )
    parser.add_argument(
        "--repository",
        action="append",
        default=[],
        help="limit operation by source, destination, or historical repository name",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help=(
            "authoritative inventory "
            f"(default: {DEFAULT_MANIFEST.relative_to(REPO_ROOT)})"
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan = subparsers.add_parser("plan", help="print the non-mutating rewrite plan")
    add_selection_arguments(plan)
    plan.set_defaults(func=command_plan)

    apply = subparsers.add_parser(
        "apply",
        help="rewrite remotes and fetch both endpoints",
    )
    add_selection_arguments(apply)
    apply.add_argument(
        "--execute",
        action="store_true",
        help="confirm local config changes",
    )
    apply.set_defaults(func=command_apply)

    verify = subparsers.add_parser(
        "verify",
        help="verify rewritten remote configuration",
    )
    add_selection_arguments(verify)
    verify.set_defaults(func=command_verify)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.root:
        args.root = [DEFAULT_SCAN_ROOT]
    try:
        return int(args.func(args))
    except (RemoteMigrationError, KeyError, TypeError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
