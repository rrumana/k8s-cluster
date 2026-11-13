#!/usr/bin/env python3
"""Install pinned homelab clients; optionally configure Gitea browser login.

Uses a separate user prefix and changes no default Kubernetes or Vault context.
The Git helper settings apply only to https://git.rcrumana.xyz.
"""

import argparse
import hashlib
import io
import os
from pathlib import Path
import platform
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile


RELEASES = {
    "darwin_arm64": [
        ("vault", "https://releases.hashicorp.com/vault/2.2.1/vault_2.2.1_darwin_arm64.zip", "9bcf30cfa62f2fb68ed0b928bc51e4a4f2cf291f2356c63db2a8fca6bbd5f8f1"),
        ("pomerium-cli", "https://github.com/pomerium/cli/releases/download/v0.34.1/pomerium-cli-darwin-arm64.zip", "9aa2dcd209345e318b27d7e3a126e1bb1a7e40052c77635bd478cce862ccd664"),
        ("git-credential-oauth", "https://github.com/hickford/git-credential-oauth/releases/download/v0.18.0/git-credential-oauth_0.18.0_darwin_arm64.tar.gz", "25f8a01d0f323c43a571b644ba785b8d9013ac6e9097d95ad5ba78f8007376d9"),
    ],
    "linux_amd64": [
        ("vault", "https://releases.hashicorp.com/vault/2.2.1/vault_2.2.1_linux_amd64.zip", "079435de8ff146bdec4cdbe3be71d672ef4e59e4df6af0f2dba672e71be21a68"),
        ("pomerium-cli", "https://github.com/pomerium/cli/releases/download/v0.34.1/pomerium-cli-linux-amd64.tar.gz", "f9b7fae78f45388509b8829d578958719a549701a8aeb012f8ba56653a8047c0"),
        ("git-credential-oauth", "https://github.com/hickford/git-credential-oauth/releases/download/v0.18.0/git-credential-oauth_0.18.0_linux_amd64.tar.gz", "3c7ae191a1dae34735585729bba565e27aac33a3b069f891e830ddca2caa5bbc"),
    ],
}


def binary_from_archive(data, url, name):
    if url.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            matches = [x for x in archive.infolist() if Path(x.filename).name == name and not x.is_dir()]
            if len(matches) != 1:
                raise RuntimeError("Unexpected release archive layout for " + name)
            return archive.read(matches[0])
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        matches = [x for x in archive.getmembers() if Path(x.name).name == name and x.isfile()]
        if len(matches) != 1:
            raise RuntimeError("Unexpected release archive layout for " + name)
        return archive.extractfile(matches[0]).read()


def atomic_install(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
        temporary.write(data)
        temporary.flush()
        os.fchmod(temporary.fileno(), 0o755)
        name = temporary.name
    os.replace(name, target)


def configure_git(binary):
    section = "credential.https://git.rcrumana.xyz."
    config = ["git", "config", "--global"]
    # An empty first helper resets the inherited chain for this host only.
    helpers = [""]
    if platform.system() == "Darwin":
        helpers.append("osxkeychain")
    # Also supports headless sessions that cannot show a Keychain dialog.
    helpers.extend(["cache --timeout=28800", str(binary)])
    subprocess.run(config + ["--unset-all", section + "helper"], check=False)
    for helper in helpers:
        subprocess.run(config + ["--add", section + "helper", helper], check=True)
    settings = {
        "oauthClientId": "a4792ccc-144e-407e-86c9-5e7d8d9c3269",
        "oauthAuthURL": "https://git.rcrumana.xyz/login/oauth/authorize",
        "oauthTokenURL": "https://git.rcrumana.xyz/login/oauth/access_token",
    }
    for key, value in settings.items():
        subprocess.run(config + [section + key, value], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configure-git", action="store_true")
    args = parser.parse_args()
    architecture = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    system = platform.system().lower() + "_" + str(architecture)
    if system not in RELEASES:
        parser.error("Supported platforms: " + ", ".join(RELEASES))
    prefix = Path.home() / ".local/share/rcrumana/access/bin"
    prefix.mkdir(parents=True, exist_ok=True)
    for name, url, checksum in RELEASES[system]:
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise RuntimeError("Release checksum mismatch for " + name)
        atomic_install(prefix / name, binary_from_archive(data, url, name))
        print("Installed verified " + name)
    atomic_install(prefix / "homelab-vault", Path(__file__).with_name("homelab-vault").read_bytes())
    if args.configure_git:
        configure_git(prefix / "git-credential-oauth")
        print("Configured browser OAuth for git.rcrumana.xyz")
    print("Client directory: " + str(prefix))


if __name__ == "__main__":
    main()
