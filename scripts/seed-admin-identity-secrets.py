#!/usr/bin/env python3
"""Idempotently seed Vault client secrets for administrator OIDC applications."""

import argparse
import json
from pathlib import Path
import secrets
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault-init-file", type=Path, default=Path.home() / "vault-init.json")
    parser.add_argument("--vault-pod", default="vault-app-replicated-0")
    args = parser.parse_args()
    token = json.loads(args.vault_init_file.read_text())["root_token"]
    prefix = ["kubectl", "-n", "security", "exec", "-i", args.vault_pod, "--", "sh", "-ec"]
    shell = "IFS= read -r VAULT_TOKEN\nexport VAULT_TOKEN\n"
    result = subprocess.run(prefix + [shell + "vault kv get -format=json -mount=kv apps/identity/admin-oidc"],
                            input=token + "\n", text=True, capture_output=True)
    if result.returncode:
        if "No value found" not in result.stderr:
            raise RuntimeError("Could not read the administrator OIDC Vault path")
        data, version = {}, 0
    else:
        current = json.loads(result.stdout)["data"]
        data, version = current["data"], current["metadata"]["version"]
    added = []
    for app in ("argocd", "grafana", "harbor", "vault", "pomerium"):
        key = app + "-client-secret"
        if key not in data:
            data[key] = secrets.token_urlsafe(48)
            added.append(app)
        elif not isinstance(data[key], str) or not data[key]:
            raise RuntimeError("Existing OIDC client secret is invalid: " + app)
    if added:
        command = f"vault kv put -cas={version} -mount=kv apps/identity/admin-oidc @/dev/stdin >/dev/null"
        result = subprocess.run(prefix + [shell + command], input=token + "\n" + json.dumps(data),
                                text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError("Could not write OIDC prerequisites; no existing credentials were overwritten")
        print("Created client secrets for: " + ", ".join(added))
    else:
        print("Retained all existing administrator OIDC client secrets.")


if __name__ == "__main__":
    main()
