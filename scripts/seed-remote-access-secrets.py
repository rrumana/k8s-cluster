#!/usr/bin/env python3
"""Seed persistent gateway keys in Vault without replacing existing values."""

import argparse
import base64
import json
from pathlib import Path
import secrets
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-ca-file", type=Path)
    parser.add_argument("--public-host-file", type=Path)
    args = parser.parse_args()
    token = json.loads((Path.home() / "vault-init.json").read_text())["root_token"]
    prefix = ["kubectl", "-n", "security", "exec", "-i", "vault-app-replicated-0", "--", "sh", "-ec"]
    shell = "IFS= read -r VAULT_TOKEN\nexport VAULT_TOKEN\n"
    result = subprocess.run(prefix + [shell + "vault kv get -format=json -mount=kv apps/identity/pomerium"], input=token + "\n", text=True, capture_output=True)
    if result.returncode:
        if "No value found" not in result.stderr:
            raise RuntimeError("Cannot read gateway Vault path")
        data, version = {}, 0
    else:
        current = json.loads(result.stdout)["data"]
        data, version = current["data"], current["metadata"]["version"]
    added = []
    for key in ("sharedSecret", "cookieSecret"):
        if key not in data:
            data[key] = base64.b64encode(secrets.token_bytes(32)).decode()
            added.append(key)
    for name in ("sshUserCA", "sshHost"):
        private, public = name + "Key", name + "PublicKey"
        if (private in data) != (public in data):
            raise RuntimeError("Incomplete existing gateway SSH key pair")
        if private not in data:
            with tempfile.TemporaryDirectory(prefix="homelab-gateway-key-") as directory:
                path = Path(directory) / "key"
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "homelab-" + name, "-f", str(path)], check=True)
                data[private], data[public] = path.read_text(), path.with_suffix(".pub").read_text()
            added.append(name)
    if added:
        result = subprocess.run(prefix + [shell + f"vault kv put -cas={version} -mount=kv apps/identity/pomerium @/dev/stdin >/dev/null"], input=token + "\n" + json.dumps(data), text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError("Cannot persist gateway credentials")
        print("Seeded gateway credentials: " + ", ".join(added))
    else:
        print("Retained all existing gateway credentials")
    for path, key in ((args.public_ca_file, "sshUserCAPublicKey"), (args.public_host_file, "sshHostPublicKey")):
        if path:
            if path.exists() and path.read_text() != data[key]:
                raise RuntimeError("Public key file differs; review an intentional rotation")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data[key])
            print("Saved public key: " + str(path))


if __name__ == "__main__":
    main()
