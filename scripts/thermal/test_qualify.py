"""Exercise the complete maintenance sequence using fake telemetry and a virtual clock."""

import argparse
import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import qualify as q


class Rehearsal(unittest.TestCase):
    def simulate(self, failure=None, thermal_only=False):
        with TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            d = Path(tmp)
            (d / "owners").write_text("system/DaemonSet/test\n")
            args = argparse.Namespace(
                thermal_only=thermal_only,
                namespace="lab32-" + "a" * 32,
                out=d / "run",
                meter=d / "meter",
                allowlist=d / "owners",
                max_amps=10,
                other_amps=2,
                max_watts=1100,
                ambient=23,
                notes="simulated",
                disk_mib_s=100,
            )
            if thermal_only:
                args.meter = args.max_amps = args.max_watts = args.other_amps = args.ambient = None
            layout = {
                n: ({f"nvme{i}n1": j * 4 + i for i in range(4)} if j < 4 else {})
                for j, n in enumerate(q.NODES)
            }
            clock = [10000.0]
            count = [0]
            stop_called = []

            def sleep(seconds):
                clock[0] += seconds

            def sample(peers, commands):
                count[0] += 1
                answer = {"ceph": {"bytes": count[0] * 4194304}}
                for n in q.NODES:
                    answer[n] = {
                        "cores": 16,
                        "cpu": [100] * 16,
                        "gpu": 100,
                        "trips": [],
                        "temps": {"cpu": 70},
                        "disk_mib_s": {disk: 200 for disk in layout[n]},
                    }
                if failure == "disk":
                    answer["eva-2"]["disk_mib_s"]["nvme1n1"] = 0
                if failure == "hot" and count[0] > 20:
                    answer["eva-3"]["trips"] = ["over limit"]
                return answer

            def meter(path):
                self.assertFalse(thermal_only)
                watts = 1150 if failure == "power" and count[0] > 15 else 950
                return {"watts": watts, "amps": 9, "volts": 119, "time": clock[0]}

            for fn, replacement in {
                "healthy": lambda: "test-fsid",
                "layout": lambda: layout,
                "inventory": lambda: ["system/DaemonSet/test"],
                "meter_read": meter,
                "host_peer": lambda *args: None,
                "Peer": lambda *args: None,
                "samples": sample,
                "stop": lambda peers: stop_called.append(len(peers)) or True,
            }.items():
                stack.enter_context(patch.object(q, fn, replacement))
            for fn, replacement in {
                "monotonic": lambda: clock[0],
                "time": lambda: clock[0],
                "sleep": sleep,
            }.items():
                stack.enter_context(patch.object(q.time, fn, replacement))
            with contextlib.redirect_stdout(io.StringIO()):
                if failure:
                    with self.assertRaises(RuntimeError):
                        q.qualify(args)
                else:
                    q.qualify(args)
            self.assertEqual(stop_called, [23])
            return json.loads((args.out / "summary.json").read_text())

    def test_full_hour(self):
        s = self.simulate()
        self.assertEqual(s["outcome"], "OBSERVED_ENVELOPE_PASSED")
        self.assertGreaterEqual(s["qualified_seconds"], 3600)

    def test_unmetered_soak(self):
        summary = self.simulate(thermal_only=True)
        self.assertGreaterEqual(summary["qualified_seconds"], 3600)
        self.assertIsNone(summary["peak_observed_watts"])
        self.assertIn("eva-3", self.simulate("hot", thermal_only=True)["detail"])

    def test_missing_drive_load(self):
        self.assertIn("coverage", self.simulate("disk")["detail"])

    def test_thermal_stop(self):
        self.assertIn("eva-3", self.simulate("hot")["detail"])

    def test_meter_stop(self):
        self.assertEqual(self.simulate("power")["peak_observed_watts"], 1150)


if __name__ == "__main__":
    unittest.main()
