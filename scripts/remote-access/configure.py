#!/usr/bin/env python3
"""Add isolated homelab Kubernetes and SSH profiles, preserving work defaults."""

import argparse
import json
from pathlib import Path
import platform
import subprocess


def write_private(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(content)
    path.chmod(0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configure-shell", action="store_true")
    args = parser.parse_args()
    home = Path.home()
    prefix = home / ".local/share/rcrumana/access/bin"
    settings = home / ".config/rcrumana"
    settings.mkdir(parents=True, exist_ok=True, mode=0o700)
    plugin = prefix / "pomerium-cli"
    if not plugin.is_file():
        parser.error("Run install.py first")
    kubeconfig = home / ".kube/homelab-sso.json"
    config = {
        "apiVersion": "v1", "kind": "Config",
        "clusters": [{"name": "homelab-sso", "cluster": {"server": "https://kube.rcrumana.xyz"}}],
        "users": [{"name": "homelab-sso", "user": {"exec": {
            "apiVersion": "client.authentication.k8s.io/v1", "command": str(plugin),
            "args": ["k8s", "exec-credential", "https://kube.rcrumana.xyz"],
            "interactiveMode": "IfAvailable", "provideClusterInfo": True,
        }}}],
        "contexts": [{"name": "homelab-sso", "context": {"cluster": "homelab-sso", "user": "homelab-sso"}}],
        "current-context": "homelab-sso",
    }
    if kubeconfig.exists():
        old = json.loads(kubeconfig.read_text())
        if any(item["name"] != "homelab-sso" for key in ("clusters", "contexts", "users") for item in old.get(key, [])):
            raise RuntimeError("Existing separate kubeconfig contains other profiles; review before replacing")
    write_private(kubeconfig, json.dumps(config, indent=2) + "\n")
    identity = home / ".ssh/homelab-sso"
    identity.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not identity.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "homelab-sso-client-binding", "-f", str(identity)], check=True)
    public_host = Path(__file__).with_name("gateway-host.pub").read_text().strip()
    if not public_host.startswith("ssh-ed25519 "):
        raise RuntimeError("Unexpected gateway host key format")
    write_private(settings / "known_hosts", "homelab-sso-gateway " + public_host + "\n")
    nodes = json.loads(Path(__file__).with_name("nodes.json").read_text())
    hosts = []
    for node in nodes:
        hosts.extend([
            "Host homelab-" + node,
            "    HostName ssh.rcrumana.xyz",
            "    Port 22",
            "    User rcrumana@" + node,
            "    IdentityFile " + str(identity),
            "    IdentitiesOnly yes",
            "    HostKeyAlias homelab-sso-gateway",
            "    StrictHostKeyChecking yes",
            "    UserKnownHostsFile " + str(settings / "known_hosts"),
            "    ProxyCommand " + str(plugin) + " tcp --listen - %h:%p",
            "    ServerAliveInterval 30",
            "    ServerAliveCountMax 3",
        ])
    write_private(settings / "ssh.conf", "\n".join(hosts + ["Host *", ""]))
    ssh_config = home / ".ssh/config"
    include = "Include ~/.config/rcrumana/ssh.conf\n"
    content = ssh_config.read_text() if ssh_config.exists() else ""
    if include.strip() not in content.splitlines():
        if ssh_config.is_symlink():
            raise RuntimeError("SSH config is managed elsewhere; add " + include.strip())
        write_private(ssh_config, include + content)
    commands = prefix.parent / "commands"
    commands.mkdir(exist_ok=True)
    for name in ("homelab-vault", "homelab-kubectl"):
        target = prefix / name
        if name == "homelab-kubectl":
            target.write_bytes(Path(__file__).with_name(name).read_bytes())
            target.chmod(0o755)
        link = commands / name
        if link.is_symlink():
            link.unlink()
        elif link.exists():
            raise RuntimeError("Refusing to replace unrelated command " + str(link))
        link.symlink_to(target)
    if args.configure_shell:
        if platform.system() != "Darwin":
            parser.error("Declare the command directory in your Linux shell configuration")
        shell_config = home / ".zshrc"
        source = 'source "$HOME/.config/rcrumana/access.zsh"\n'
        content = shell_config.read_text() if shell_config.exists() else ""
        if shell_config.is_symlink():
            raise RuntimeError("Shell config is managed elsewhere; add " + source.strip())
        write_private(settings / "access.zsh", 'export PATH="$HOME/.local/share/rcrumana/access/commands:$PATH"\n')
        if source.strip() not in content.splitlines():
            write_private(shell_config, content.rstrip() + "\n" + source)
    print("Configured homelab-kubectl, homelab-vault and SSH: " + ", ".join("homelab-" + node for node in nodes))
    print("Existing Kubernetes context, native Vault cache and other SSH hosts are unchanged.")


if __name__ == "__main__":
    main()
