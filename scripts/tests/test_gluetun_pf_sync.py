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

def sync_kernel():
    prefs_file = root / "preferences"
    prefs = json.loads(prefs_file.read_text()) if prefs_file.exists() else {}
    iface = prefs.get("current_network_interface")
    lines = ["  sl local_address rem_address st"]
    if iface == "tun0" and not step.get("missing_listener") and not step.get("tunnel_down"):
        address = step.get("address", "10.2.0.2")
        hexadecimal = "".join(f"{int(x):02X}" for x in reversed(address.split(".")))
        lines.append(f"0: {hexadecimal}:{prefs['listen_port']:04X} 00000000:0000 0A")
    if iface == "lo" and step.get("stale_listener"):
        lines.append("1: 0200020A:EBE4 00000000:0000 0A")
    (root / "tcp").write_text("\n".join(lines) + "\n")
    (root / "ifindex").write_text(str(step.get("ifindex", 720)))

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
    sync_kernel()
    sys.exit(0)

if Path(sys.argv[0]).name == "ip":
    if not step.get("tunnel_down"):
        print("720: tun0 inet " + step.get("address", "10.2.0.2") + "/32 scope global tun0")
    sys.exit(0)

args = sys.argv[1:]
if args[-1].endswith("/auth/login"):
    Path(args[args.index("-o") + 1]).write_text(
        "Fails." if step.get("login_failure") else "Ok."
    )
    print("204" if step.get("login_204") else "200", end="")
elif args[-1].endswith("/app/setPreferences"):
    prefs = json.loads(args[args.index("--data-urlencode") + 1][5:])
    binding = prefs.get("current_network_interface")
    failed = ((binding == "lo" and step.get("fail_down")) or
              (binding == "tun0" and step.get("fail_up")))
    with (root / "calls").open("a") as stream:
        stream.write(json.dumps({"step": index, "prefs": prefs,
                                 "success": not bool(failed)}) + "\n")
    if not failed and binding:
        (root / "preferences").write_text(json.dumps(prefs))
    sys.exit(22 if failed else 0)
elif args[-1].endswith("/app/preferences"):
    print((root / "preferences").read_text())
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
            (root / "tcp").write_text("  sl local_address rem_address st\n")
            (root / "ifindex").write_text(str(steps[0].get("ifindex", 720)))
            for name in ("curl", "sleep", "ip"):
                command = root / name
                command.write_text(f"#!{sys.executable}\n" + FAKE_COMMAND)
                command.chmod(0o755)
            # Keep the script's scratch files inside this test's directory.
            source = source.replace("/tmp/qb-login-response", str(root / "login"))
            source = source.replace("/tmp/c", str(root / "cookies"))
            source = source.replace("/proc/net/tcp", str(root / "tcp"))
            source = source.replace("/sys/class/net/tun0/ifindex", str(root / "ifindex"))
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

    def test_reset_and_restore_are_in_separate_polling_intervals(self):
        calls = self.run_scenario([{"port": 60388}] * 4)
        self.assertEqual(self.bindings(calls), [(0, "lo", 0), (1, "tun0", 60388)])

    def test_same_port_recovers_after_missing_file(self):
        calls = self.run_scenario([{"port": 60388}] * 3 + [{}, {"port": 60388}] + [{"port": 60388}])
        self.assertEqual(self.bindings(calls),
                         [(0, "lo", 0), (1, "tun0", 60388), (3, "lo", 0), (4, "tun0", 60388)])

    def test_disconnect_marker_catches_reconnect_between_polls(self):
        calls = self.run_scenario([{"port": 60388}] * 3 +
                                 [{"port": 60388, "generation": "disconnect-1"}] * 3)
        self.assertEqual(self.bindings(calls),
                         [(0, "lo", 0), (1, "tun0", 60388), (3, "lo", 0), (4, "tun0", 60388)])

    def test_changed_port_also_resets_adapter(self):
        calls = self.run_scenario([{"port": 60388}] * 3 + [{"port": 50000}] * 3)
        self.assertEqual(self.bindings(calls)[-2:], [(3, "lo", 0), (4, "tun0", 50000)])

    def test_same_address_and_port_on_recreated_interface_reset_adapter(self):
        calls = self.run_scenario([{"port": 60388}] * 3 +
                                 [{"port": 60388, "ifindex": 721}] * 3)
        self.assertEqual(self.bindings(calls)[-2:], [(3, "lo", 0), (4, "tun0", 60388)])

    def test_tunnel_absent_with_stale_port_file_stays_on_loopback(self):
        calls = self.run_scenario([{"port": 60388, "tunnel_down": True}] * 3)
        self.assertEqual(self.bindings(calls), [(0, "lo", 0)])

    def test_http_success_without_kernel_listener_retries_rebind(self):
        calls = self.run_scenario([{"port": 60388, "missing_listener": True}] * 5 +
                                 [{"port": 60388}] * 3)
        self.assertEqual(self.bindings(calls),
                         [(0, "lo", 0), (1, "tun0", 60388), (4, "lo", 0), (5, "tun0", 60388)])

    def test_existing_kernel_listener_must_close_before_restore(self):
        calls = self.run_scenario([{"port": 60388}, {"port": 60388, "stale_listener": True},
                                  {"port": 60388}, {"port": 60388}])
        self.assertEqual(self.bindings(calls), [(0, "lo", 0), (2, "tun0", 60388)])

    def test_invalid_ports_leave_client_on_loopback(self):
        calls = self.run_scenario([{"port": p} for p in
                                   ("", "abc", 0, -1, 65536, "12345678901234567890")])
        self.assertEqual(self.bindings(calls), [(0, "lo", 0)])

    def test_leading_zeroes_are_valid_json(self):
        calls = self.run_scenario([{"port": "01234"}] * 3)
        self.assertEqual(self.bindings(calls)[-1], (1, "tun0", 1234))

    def test_failed_reset_blocks_restore_until_retry_succeeds(self):
        calls = self.run_scenario([{"port": 60388, "fail_down": True}] + [{"port": 60388}] * 3)
        self.assertEqual(self.bindings(calls), [(1, "lo", 0), (2, "tun0", 60388)])

    def test_failed_restore_is_retried(self):
        calls = self.run_scenario([{"port": 60388}, {"port": 60388, "fail_up": True}] +
                                 [{"port": 60388}] * 2)
        self.assertEqual(self.bindings(calls), [(0, "lo", 0), (2, "tun0", 60388)])

    def test_http_204_login_and_original_limits_with_tracker_fallback(self):
        calls = self.run_scenario([{"port": 60388, "login_204": True}] * 3)
        self.assertEqual(self.bindings(calls), [(0, "lo", 0), (1, "tun0", 60388)])
        policy = next(c["prefs"] for c in calls if "max_connec" in c["prefs"])
        self.assertEqual(policy["max_connec"], 1000)
        self.assertEqual(policy["connection_speed"], 150)
        self.assertEqual(policy["max_concurrent_http_announces"], 50)
        self.assertFalse(policy["announce_to_all_tiers"])
        self.assertFalse(policy["announce_to_all_trackers"])
        self.assertFalse(policy["lsd"])
        self.assertNotIn("up_limit", policy)
        self.assertNotIn("dl_limit", policy)

    def test_http_200_failed_login_does_not_change_preferences(self):
        calls = self.run_scenario([{"port": 60388}] * 3 +
                                 [{"port": 60388, "login_failure": True}] + [{"port": 60388}] * 3)
        self.assertFalse(any(call["step"] == 3 for call in calls))
        self.assertEqual(self.bindings(calls)[-2:], [(4, "lo", 0), (5, "tun0", 60388)])


if __name__ == "__main__":
    unittest.main()
