#!/usr/bin/env python3
"""Check maintained documentation, local links and tracked scratch files."""

from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit


GUIDES = {
    "architecture.md", "operations.md", "recovery.md", "security-access.md",
    "storage-backups.md", "data-services.md", "ai.md", "media.md",
    "observability.md", "delivery.md", "agent-platform.md",
}
PROSE_SUFFIXES = {".md", ".markdown", ".rst", ".adoc", ".txt"}
SCRATCH_ROOTS = {".tmp", "artifacts", "__pycache__"}
LINK = re.compile(r"(?<!!)\[[^\]\n]+\]\((<[^>]+>|[^\s)]+)(?:\s+['\"][^\n]*['\"])?\)")


def repository_files(root):
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, check=True, capture_output=True,
    )
    return sorted({Path(p.decode()) for p in result.stdout.split(b"\0") if p})


def legal_or_machine_input(path):
    name = path.name.upper()
    return (
        re.fullmatch(r"(?:LICENSE|LICENCE|NOTICE|COPYING)(?:[._-].*)?", name)
        or (path.suffix == ".txt" and path.name.startswith("requirements"))
        or (path.name == "NOTES.txt" and "templates" in path.parts)
    )


def check(root):
    root = root.resolve()
    failures = []
    files = repository_files(root)
    for path in files:
        full = root / path
        if not full.is_file():
            continue  # A tracked file deleted in the working tree.
        if any(part in SCRATCH_ROOTS for part in path.parts) or path.suffix in {".pyc", ".pyo"}:
            failures.append(f"{path}: generated scratch must not be committed")
        if path.parts[0] == "docs":
            if len(path.parts) != 2 or path.name not in GUIDES:
                failures.append(f"{path}: consolidate into a maintained guide; keep results outside the checkout")
        elif path.suffix.lower() in PROSE_SUFFIXES and path != Path("README.md"):
            if not legal_or_machine_input(path):
                failures.append(f"{path}: explanatory documentation belongs in docs/")

    for path in [Path("README.md"), *(Path("docs") / name for name in sorted(GUIDES))]:
        full = root / path
        if not full.is_file():
            failures.append(f"{path}: maintained guide is missing")
            continue
        contents = re.sub(r"(?ms)^```.*?^```[^\n]*", "", full.read_text())
        for match in LINK.finditer(contents):
            target = unquote(match.group(1).strip("<>"))
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue
            destination = (full.parent / parsed.path).resolve()
            if not destination.is_relative_to(root):
                failures.append(f"{path}: local link leaves the repository: {target}")
            elif not destination.exists():
                failures.append(f"{path}: broken local link: {target}")
    return failures


def main():
    root = Path(__file__).resolve().parents[1]
    failures = check(root)
    if failures:
        print("Repository checks failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print("Repository documentation, links and scratch checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
