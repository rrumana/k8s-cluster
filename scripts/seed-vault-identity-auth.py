#!/usr/bin/env python3
"""Authorize the scoped GitOps Vault identity reconciler using local recovery access."""

import json
from pathlib import Path
import subprocess


def main():
    root = Path(__file__).resolve().parents[1]
    token = json.loads((Path.home() / "vault-init.json").read_text())["root_token"]
    prefix = ["kubectl", "-n", "security", "exec", "-i", "vault-app-replicated-0", "--", "sh", "-ec"]
    shell = "IFS= read -r VAULT_TOKEN\nexport VAULT_TOKEN\n"

    def write(command, value):
        result = subprocess.run(prefix + [shell + command], input=token + "\n" + value, text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError("Could not bootstrap the scoped Vault identity reconciler")

    policy = (root / "cluster/platform/base/security/vault-identity/reconciler-policy.hcl").read_text()
    write("vault policy write vault-identity-reconciler - >/dev/null", policy)
    role = {
        "bound_service_account_names": ["vault-identity-reconciler"],
        "bound_service_account_namespaces": ["security"],
        "audience": "vault",
        "token_policies": ["vault-identity-reconciler"],
        "token_ttl": "10m",
        "token_max_ttl": "10m",
    }
    write("vault write auth/kubernetes/role/vault-identity-reconciler @/dev/stdin >/dev/null", json.dumps(role))
    print("Authorized the narrowly scoped Vault identity reconciler; no root token was stored in Kubernetes.")


if __name__ == "__main__":
    main()
