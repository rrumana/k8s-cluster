"""Host SSH trust must preserve recovery access and roll back invalid changes."""

import base64
import importlib.util
import os
from pathlib import Path
import struct
import tempfile
import unittest

from scripts.tests.test_admin_forward_auth import ROOT, render, named


SPEC = importlib.util.spec_from_file_location("node_ssh_identity", ROOT / "cluster/platform/base/security/node-ssh-identity/reconcile.py")
trust = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trust)
KEY = "ssh-ed25519 " + base64.b64encode(struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + bytes(range(32))).decode() + " test-only-public-key"


class NodeSSHIdentity(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for path in ["etc/ssh", "usr/lib"]:
            (self.root / path).mkdir(parents=True)
        (self.root / "etc/hostname").write_text("spark-1\n")
        (self.root / "usr/lib/os-release").write_text("ID=ubuntu\n")
        (self.root / "etc/ssh/sshd_config").write_text("Include /etc/ssh/sshd_config.d/*.conf\nPasswordAuthentication no\n")
        (self.root / "etc/ssh/authorized_keys").write_text("existing native key\n")
        self.calls = []
        self.invalid = False

    def run_host(self, root, command):
        self.calls.append(command)
        if command[:2] == ["/usr/sbin/sshd", "-t"] and self.invalid and (root / trust.SNIPPET.lstrip("/")).exists():
            raise RuntimeError("Fixture rejects new configuration")
        if command[:2] == ["/usr/sbin/sshd", "-T"]:
            installed = (root / trust.SNIPPET.lstrip("/")).exists()
            return "\n".join([
                "trustedusercakeys " + (trust.CA if installed else "none"),
                "authorizedprincipalsfile " + (trust.PRINCIPALS if installed else "none"),
                "strictmodes yes", "pubkeyauthentication yes", "passwordauthentication no",
                "permitrootlogin prohibit-password", "authenticationmethods any",
            ])
        return ""

    def reconcile(self):
        return trust.reconcile(self.root, KEY, "spark-1", run=self.run_host, owner_uid=os.getuid())

    def test_idempotent_install_preserves_native_access_and_only_reloads_ssh(self):
        self.reconcile()
        self.reconcile()
        self.assertEqual((self.root / "etc/ssh/authorized_keys").read_text(), "existing native key\n")
        self.assertEqual((self.root / "etc/ssh/sshd_config").read_text(), "Include /etc/ssh/sshd_config.d/*.conf\nPasswordAuthentication no\n")
        self.assertEqual((self.root / "etc/ssh/homelab-principals/rcrumana").read_text(), "rcrumana\n")
        self.assertEqual(self.calls.count(["/bin/systemctl", "reload", "ssh.service"]), 1)
        self.assertFalse(any("restart" in command for command in self.calls))

    def test_rejected_configuration_restores_files_before_reloading(self):
        self.invalid = True
        with self.assertRaisesRegex(RuntimeError, "Fixture rejects"):
            self.reconcile()
        for path in (trust.CA, trust.SNIPPET, trust.PRINCIPALS.replace("%u", "rcrumana")):
            self.assertFalse((self.root / path.lstrip("/")).exists())
        self.assertEqual(self.calls[-2:], [["/usr/sbin/sshd", "-t"], ["/bin/systemctl", "reload", "ssh.service"]])

    def test_refuses_another_account_or_writable_configuration_directory(self):
        directory = self.root / "etc/ssh/homelab-principals"
        directory.mkdir()
        (directory / "root").write_text("rcrumana\n")
        with self.assertRaisesRegex(RuntimeError, "another host account"):
            self.reconcile()
        (directory / "root").unlink()
        directory.chmod(0o777)
        with self.assertRaisesRegex(RuntimeError, "not writable"):
            self.reconcile()

    def test_jobs_are_sequential_node_pinned_and_have_no_network_or_api_credentials(self):
        documents = render("cluster/platform/base/security/node-ssh-identity")
        for index in (1, 2):
            node = "spark-" + str(index)
            job = named(documents, "Job", "ssh-trust-" + node)
            self.assertEqual(job["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], str(index - 1))
            pod = job["spec"]["template"]["spec"]
            self.assertEqual(pod["nodeName"], node)
            self.assertFalse(pod["automountServiceAccountToken"])
            self.assertEqual(pod["serviceAccountName"], "node-ssh-identity")
            mounts = pod["containers"][0]["volumeMounts"]
            self.assertEqual([m["mountPath"] for m in mounts if not m.get("readOnly")], ["/host/etc/ssh"])
            self.assertTrue(next(m for m in mounts if m["name"] == "host")["readOnly"])
        policy = named(documents, "NetworkPolicy", "node-ssh-identity")
        self.assertEqual(policy["spec"]["egress"], [])
        self.assertEqual(policy["spec"]["ingress"], [])


if __name__ == "__main__":
    unittest.main()
