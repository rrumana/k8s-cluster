"""Exercise the real pf-sync shell script with offline curl/sleep substitutes.

Run: python3 -m unittest scripts.tests.test_gluetun_pf_sync -v
No cluster access or third-party Python dependencies are required.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "cluster/apps/media/arr/pf-sync-configmap.yaml"

# Each sleep advances one polling interval. curl records preference writes and
# simulates authentication/write failures; it never opens a network connection.
FAKE_COMMAND = r'''
import json, os, signal, sys
from pathlib import Path

root = Path(os.environ["TEST_STATE"])
steps = json.loads((root / "steps").read_text())
index = int((root / "index").read_text())
step = steps[index]
if Path(sys.argv[0]).name == "sleep":
    index += 1
    if index == len(steps):
        os.kill(os.getppid(), signal.SIGTERM)
        sys.exit(0)
    (root / "index").write_text(str(index))
    step = steps[index]
    port = root / "port"
    if step.get("port") is None:
        port.unlink(missing_ok=True)
    else:
        port.write_text(str(step["port"]))
    (root / "generation").write_text(step.get("generation", ""))
    sys.exit(0)

args = sys.argv[1:]
if args[-1].endswith("/auth/login"):
    Path(args[args.index("-o") + 1]).write_text(
        "Fails." if step.get("login_failure") else "Ok."
    )
    print("200", end="")
elif args[-1].endswith("/app/setPreferences"):
    prefs = json.loads(args[args.index("--data-urlencode") + 1][5:])
    binding = prefs.get("current_network_interface")
    failed = ((binding == "lo" and step.get("fail_down")) or
              (binding == "tun0" and step.get("fail_up")))
    with (root / "calls").open("a") as stream:
        stream.write(json.dumps({"step": index, "prefs": prefs,
                                 "success": not bool(failed)}) + "\n")
    sys.exit(22 if failed else 0)
else:
    raise AssertionError("Unexpected API request")
'''


class PortSyncRecovery(unittest.TestCase):
    def run_scenario(self, steps):
        source = textwrap.dedent(CONFIG.read_text().split("  pf-sync.sh: |\n", 1)[1])
        with tempfile.TemporaryDirectory(prefix="pf-sync-test-") as directory:
            root = Path(directory)
            (root / "steps").write_text(json.dumps(steps))
            (root / "index").write_text("0")
            (root / "generation").write_text(steps[0].get("generation", ""))
            if steps[0].get("port") is not None:
                (root / "port").write_text(str(steps[0]["port"]))
            for name in ("curl", "sleep"):
                command = root / name
                command.write_text(f"#!{sys.executable}\n" + FAKE_COMMAND)
                command.chmod(0o755)
            # Keep the script's scratch files inside this test's directory.
            source = source.replace("/tmp/qb-login-response", str(root / "login"))
            source = source.replace("/tmp/c", str(root / "cookies"))
            script = root / "pf-sync.sh"
            script.write_text(source)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       TEST_STATE=str(root), PF_FILE=str(root / "port"),
                       PF_DISCONNECT_FILE=str(root / "generation"),
                       QB_WEBUI_PORT="8020", QB_USERNAME="test", QB_PASSWORD="test",
                       QB_RECONCILE_PERFORMANCE="false",
                       QB_ALTERNATIVE_WEBUI_ENABLED="true",
                       QB_ALTERNATIVE_WEBUI_PATH="/config/test")
            for name in ("GLOBAL_UPLOAD_SLOTS", "UPLOAD_SLOTS_PER_TORRENT", "DISK_IO_TYPE",
                         "ASYNC_IO_THREADS", "HASHING_THREADS", "SEND_BUFFER_LOW_WATERMARK",
                         "SEND_BUFFER_WATERMARK", "SEND_BUFFER_WATERMARK_FACTOR"):
                env[f"QB_{name}"] = "1"
            subprocess.run(["sh", "-n", str(script)], check=True, capture_output=True)
            result = subprocess.run(["sh", str(script)], env=env, capture_output=True,
                                    text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = [json.loads(line) for line in (root / "calls").read_text().splitlines()]
        for call in calls:
            prefs = call["prefs"]
            # These changes must not alter torrent pause/resume or performance settings.
            self.assertNotIn("max_uploads", prefs)
            if "current_network_interface" in prefs:
                self.assertIn(prefs["current_network_interface"], ("lo", "tun0"))
        return calls

    @staticmethod
    def bindings(calls):
        return [(call["step"], call["prefs"]["current_network_interface"],
                 call["prefs"]["listen_port"])
                for call in calls
                if call["success"] and "current_network_interface" in call["prefs"]]

    def test_startup_waits_for_port_and_does_not_repeat_stable_writes(self):
        calls = self.run_scenario([{}, {}, {"port": 60388}, {"port": 60388}])
        self.assertEqual(self.bindings(calls), [(0, "lo", 0), (2, "tun0", 60388)])

    def test_same_port_recovers_after_missing_file(self):
        calls = self.run_scenario([{"port": 60388}, {}, {"port": 60388}])
        self.assertEqual(self.bindings(calls),
                         [(0, "lo", 0), (0, "tun0", 60388),
                          (1, "lo", 0), (2, "tun0", 60388)])

    def test_disconnect_marker_catches_reconnect_between_polls(self):
        calls = self.run_scenario([{"port": 60388},
                                   {"port": 60388, "generation": "disconnect-1"},
                                   {"port": 60388, "generation": "disconnect-1"}])
        self.assertEqual(self.bindings(calls),
                         [(0, "lo", 0), (0, "tun0", 60388),
                          (1, "lo", 0), (1, "tun0", 60388)])

    def test_changed_port_is_applied(self):
        calls = self.run_scenario([{"port": 60388}, {"port": 50000}])
        self.assertEqual(self.bindings(calls)[-1], (1, "tun0", 50000))

    def test_invalid_ports_leave_client_on_loopback(self):
        calls = self.run_scenario([{"port": p} for p in
                                   ("", "abc", 0, -1, 65536, "12345678901234567890")])
        self.assertEqual(self.bindings(calls), [(0, "lo", 0)])

    def test_leading_zeroes_are_valid_json(self):
        calls = self.run_scenario([{"port": "01234"}])
        self.assertEqual(self.bindings(calls)[-1], (0, "tun0", 1234))

    def test_failed_reset_blocks_restore_until_retry_succeeds(self):
        calls = self.run_scenario([{"port": 60388, "fail_down": True}, {"port": 60388}])
        self.assertEqual(self.bindings(calls), [(1, "lo", 0), (1, "tun0", 60388)])

    def test_failed_restore_is_retried(self):
        calls = self.run_scenario([{"port": 60388, "fail_up": True}, {"port": 60388}])
        self.assertEqual(self.bindings(calls), [(0, "lo", 0), (1, "tun0", 60388)])

    def test_http_200_failed_login_does_not_change_preferences(self):
        calls = self.run_scenario([{"port": 60388},
                                   {"port": 60388, "login_failure": True},
                                   {"port": 60388}])
        self.assertFalse(any(call["step"] == 1 for call in calls))
        self.assertEqual(self.bindings(calls)[-2:], [(2, "lo", 0), (2, "tun0", 60388)])


if __name__ == "__main__":
    unittest.main()
