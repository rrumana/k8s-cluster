"""Install the gateway's public SSH trust on the two Ubuntu cluster workers.

Run by a short-lived, node-pinned GitOps hook. Host root is read-only except
/etc/ssh; no Kubernetes token or network access is needed. Existing host keys,
authorized keys, passwords and unrelated SSH configuration are preserved.
"""

import base64
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile


CA = "/etc/ssh/homelab-user-ca.pub"
PRINCIPALS = "/etc/ssh/homelab-principals/%u"
SNIPPET = "/etc/ssh/sshd_config.d/00-homelab-sso.conf"


def host_command(root, arguments):
    def enter():
        os.chroot(root)
        os.chdir("/")
    result = subprocess.run(arguments, preexec_fn=enter, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError("Host command failed: " + arguments[0])
    return result.stdout


def effective(root, node, run=host_command):
    text = run(root, ["/usr/sbin/sshd", "-T", "-C", f"user=rcrumana,host={node},addr=10.44.0.1"])
    return dict(line.split(None, 1) for line in text.splitlines() if " " in line)


def safe_directory(path, owner_uid=0):
    if path.is_symlink():
        raise RuntimeError("Refusing a symlinked SSH configuration directory")
    path.mkdir(mode=0o755, parents=False, exist_ok=True)
    info = path.stat()
    if info.st_uid != owner_uid or info.st_mode & 0o022:
        raise RuntimeError("SSH configuration directories must be root-owned and not writable by others")


def atomic_write(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(data)
        temporary.flush()
        os.fchmod(temporary.fileno(), mode)
        name = temporary.name
    os.replace(name, path)


def validate_key(key):
    lines = key.strip().splitlines()
    if len(lines) != 1 or not lines[0].startswith("ssh-ed25519 "):
        raise RuntimeError("Expected one public Ed25519 CA")
    raw = base64.b64decode(lines[0].split()[1], validate=True)
    if len(raw) != 51 or raw[:15] != struct.pack(">I", 11) + b"ssh-ed25519" or raw[15:19] != struct.pack(">I", 32):
        raise RuntimeError("Malformed public Ed25519 CA")


def reconcile(root, key, node, run=host_command, owner_uid=0):
    if node not in ("spark-1", "spark-2") or (root / "etc/hostname").read_text().strip() != node:
        raise RuntimeError("The job must match its explicitly configured Spark host")
    if 'ID=ubuntu' not in (root / "usr/lib/os-release").read_text().splitlines():
        raise RuntimeError("This installer is only for Ubuntu workers")
    validate_key(key)
    before = effective(root, node, run)
    if before.get("trustedusercakeys") not in ("none", CA):
        raise RuntimeError("Existing SSH CA trust needs an explicit migration")
    if before.get("authorizedprincipalsfile") not in ("none", PRINCIPALS):
        raise RuntimeError("Existing SSH principals need an explicit migration")
    if before.get("strictmodes") != "yes" or before.get("pubkeyauthentication") != "yes":
        raise RuntimeError("SSH must enforce StrictModes and public-key authentication")
    ssh = root / "etc/ssh"
    safe_directory(ssh, owner_uid)
    safe_directory(ssh / "sshd_config.d", owner_uid)
    safe_directory(ssh / "homelab-principals", owner_uid)
    if any(p.name != "rcrumana" for p in (ssh / "homelab-principals").iterdir()):
        raise RuntimeError("The gateway CA must not authorize another host account")
    desired = {
        root / CA.lstrip("/"): (key.strip() + "\n").encode(),
        ssh / "homelab-principals/rcrumana": b"rcrumana\n",
        root / SNIPPET.lstrip("/"): (
            "# Managed by the node-ssh-identity GitOps application.\n"
            f"TrustedUserCAKeys {CA}\nAuthorizedPrincipalsFile {PRINCIPALS}\n"
        ).encode(),
    }
    snapshots = {}
    for path in desired:
        if path.is_symlink():
            raise RuntimeError("Refusing to replace a symlinked SSH trust file")
        if path.exists() and path.stat().st_uid != owner_uid:
            raise RuntimeError("SSH trust files must be root-owned")
        snapshots[path] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode)) if path.exists() else None
    ca_before = snapshots[root / CA.lstrip("/")]
    if ca_before and ca_before[0].split()[:2] != key.encode().split()[:2]:
        raise RuntimeError("Existing gateway CA differs; review a deliberate rotation")
    changed = any(snapshots[path] != (data, 0o644) for path, data in desired.items())
    try:
        for path, data in desired.items():
            if snapshots[path] != (data, 0o644):
                atomic_write(path, data)
        run(root, ["/usr/sbin/sshd", "-t"])
        after = effective(root, node, run)
        if after.get("trustedusercakeys") != CA or after.get("authorizedprincipalsfile") != PRINCIPALS:
            raise RuntimeError("The SSH include did not activate the expected trust settings")
        for field in ("strictmodes", "pubkeyauthentication", "passwordauthentication", "permitrootlogin", "authenticationmethods", "authorizedkeysfile"):
            if before.get(field) != after.get(field):
                raise RuntimeError("Unrelated SSH authentication settings would change")
        if changed:
            run(root, ["/bin/systemctl", "reload", "ssh.service"])
        run(root, ["/bin/systemctl", "is-active", "--quiet", "ssh.service"])
    except Exception:
        for path, snapshot in snapshots.items():
            if snapshot is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, *snapshot)
        # Reloading the original, validated config is safe even if the failed
        # attempt reached its reload step. Existing SSH sessions remain open.
        run(root, ["/usr/sbin/sshd", "-t"])
        if changed:
            run(root, ["/bin/systemctl", "reload", "ssh.service"])
        raise
    print(f"{node}: public CA and rcrumana principal verified; SSH {'reloaded' if changed else 'already current'}")


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("Host trust installation requires root")
    reconcile(Path("/host"), Path("/identity/user-ca.pub").read_text(), os.environ["NODE_NAME"])
