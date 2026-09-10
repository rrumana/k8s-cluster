#!/usr/bin/env python3
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
PATH = ROOT / "cluster/apps/ai/vllm/verify_ablit.py"
spec = importlib.util.spec_from_file_location("verify_ablit", PATH)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


class VerifyAblitTest(unittest.TestCase):
    def setUp(self):
        self.old = verify.LAYERS, verify.HIDDEN, verify.WIDTHS
        verify.LAYERS, verify.HIDDEN, verify.WIDTHS = {15, 16}, 2, (2, 4)
        self.temp = tempfile.TemporaryDirectory(prefix="verify-ablit-test.")
        self.root = Path(self.temp.name)

    def tearDown(self):
        verify.LAYERS, verify.HIDDEN, verify.WIDTHS = self.old
        self.temp.cleanup()

    def populate(self):
        layers = {}
        for layer, width in ((15, 2), (16, 4)):
            data = bytes([layer]) * (2 * width * 2)
            (self.root / f"L{layer}.bin").write_bytes(data)
            layers[str(layer)] = {"dtype": "BF16", "shape": [2, width],
                "nbytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        (self.root / "MANIFEST.json").write_text(json.dumps({"schema": 1,
            "donor": verify.DONOR, "donor_sha": verify.REVISION, "layers": layers}))
        (self.root / ".ready").write_text(verify.REVISION + "\n")

    def test_valid_fixture(self):
        self.populate()
        self.assertEqual(verify.validate(self.root)["donor_sha"], verify.REVISION)

    def test_truncated_payload_rejected(self):
        self.populate()
        with (self.root / "L16.bin").open("r+b") as handle:
            handle.truncate(3)
        with self.assertRaisesRegex(RuntimeError, "wrong-sized"):
            verify.validate(self.root)

    def test_corrupt_payload_rejected(self):
        self.populate()
        path = self.root / "L15.bin"
        data = bytearray(path.read_bytes()); data[0] ^= 1; path.write_bytes(data)
        with self.assertRaisesRegex(RuntimeError, "sha256 mismatch"):
            verify.validate(self.root)

    def test_symlink_payload_rejected(self):
        self.populate()
        path = self.root / "L15.bin"
        target = self.root / "outside.bin"
        path.replace(target); path.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "linked"):
            verify.validate(self.root)

    def test_symlink_manifest_rejected(self):
        self.populate()
        path = self.root / "MANIFEST.json"
        target = self.root / "manifest-target.json"
        path.replace(target); path.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "non-symlink"):
            verify.validate(self.root)

    def test_wrong_revision_rejected(self):
        self.populate()
        (self.root / ".ready").write_text("main\n")
        with self.assertRaisesRegex(RuntimeError, "revision"):
            verify.validate(self.root)


if __name__ == "__main__":
    unittest.main()
