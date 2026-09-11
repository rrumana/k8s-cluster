"""Offline compact launcher invariants; no CUDA or model files needed."""
import json
import os
import re
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "cluster/apps/ai/vllm"))
import compact_launch

ENV = {"MODEL_PATH": "/model", "DRAFT_MODEL_PATH": "/draft",
       "DRAFT_MODEL_REVISION": compact_launch.DRAFT_REV,
       "NODE_RANK": "0", "API_BIND_IP": "192.168.1.19", "ABLIT": "0",
       "GLM_MAX_MODEL_LEN": "1000000", "GLM_KV_CACHE_BYTES": "8589934592"}


class LaunchTests(unittest.TestCase):
    def test_manifest_env_names_are_unique(self):
        root = Path(compact_launch.__file__).parent
        for rank in (0, 1):
            text = (root / f"glm-rank-{rank}.yaml").read_text()
            # These manifests use a single ten-space-indented env list. Limit
            # extraction to that block, excluding ports/volumes with names.
            blocks = re.findall(r"^          env:\n(.*?)(?=^          \S|\Z)", text, re.M | re.S)
            self.assertEqual(len(blocks), 1)
            names = re.findall(r"^\s+- \{?name:\s*([^,}\s]+)", blocks[0], re.M)
            self.assertGreater(len(names), 20)
            self.assertEqual(len(names), len(set(names)), f"Duplicate rank {rank} env names")
            self.assertIn("{name: GLM_ADAPTIVE_PREFILL_CONFIG, value: /tuning/prefill.json}", blocks[0])

    def args(self, **changes):
        with patch.dict(os.environ, ENV | changes, clear=True):
            return compact_launch.serving_args()

    def test_geometry_and_speculation(self):
        args = self.args()
        def value(flag):
            return args[args.index(flag) + 1]
        self.assertEqual(value("--block-size"), "2048")
        self.assertEqual(value("--decode-context-parallel-size"), "2")
        self.assertEqual(value("--kv-cache-memory-bytes"), "8589934592")
        self.assertEqual(value("--max-model-len"), "1000000")
        self.assertEqual(value("--prefill-schedule-interval"), "1")
        self.assertEqual(value("--long-prefill-token-threshold"), "7168")
        spec = json.loads(value("--speculative-config"))
        self.assertEqual(spec["quantization"], "modelopt_mxfp8")
        self.assertEqual(spec["draft_tensor_parallel_size"], 2)
        self.assertIn("--enforce-eager", args)
        self.assertNotIn("--headless", args)
        self.assertNotIn("--moe-backend", args)

    def test_worker_is_headless(self):
        self.assertIn("--headless", self.args(NODE_RANK="1"))

    def test_writer_selection_does_not_change_cache_or_serving_geometry(self):
        self.assertEqual(self.args(GLM_FP8_WRITER="native"), self.args(GLM_FP8_WRITER="legacy"))

    def test_transplant_keeps_serving_geometry_and_rejects_other_modes(self):
        transplant = dict(ABLIT="1", ABLIT_METHOD="transplant", ABLIT_LAYERS="15-45",
                          ABLIT_INCLUDE_MTP="1", ABLIT_DIR="/ablit")
        self.assertEqual(self.args(), self.args(**transplant))
        for invalid in ({"ABLIT_METHOD": "auto"}, {"ABLIT_LAYERS": "0-45"},
                        {"ABLIT_INCLUDE_MTP": "0"}, {"ABLIT_DIR": "/unvalidated"},
                        {"ABLIT": "true"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.args(**(transplant | invalid))

    def test_target_only_diagnostic(self):
        args = self.args(GLM_SPECULATION="off")
        self.assertNotIn("--speculative-config", args)
        self.assertIn("--enforce-eager", args)
        self.assertEqual(args[args.index("--max-model-len") + 1], "1000000")
        for setting in ({"GLM_TARGET_GRAPHS": "c1"},
                        {"VLLM_COMPACT_SPEC_REPLAY": "1"},
                        {"VLLM_DFLASH_ONLY_CUDAGRAPH": "1"}):
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                self.args(GLM_SPECULATION="off", **setting)

    def test_fp32_page_alignment(self):
        args = self.args(GLM53_KDA_STATE_DTYPE="float32")
        self.assertEqual(args[args.index("--block-size") + 1], "4096")
        target_tokens = 8192
        draft_tokens = target_tokens * 528 // (4 * 128 * 2 * 2)
        self.assertEqual(draft_tokens, 2112)
        self.assertEqual(draft_tokens % 32, 0)

    def test_selective_graphs(self):
        args = self.args(GLM_TARGET_GRAPHS="c1")
        self.assertNotIn("--enforce-eager", args)
        config = json.loads(args[args.index("--compilation-config") + 1])
        self.assertEqual(config["cudagraph_capture_sizes"], [8])

    def test_adaptive_small_graphs(self):
        args = self.args(GLM_TARGET_GRAPHS="adaptive-small")
        config = json.loads(args[args.index("--compilation-config") + 1])
        self.assertEqual(config["cudagraph_capture_sizes"], [3, 5, 8])
        self.assertEqual(config["max_cudagraph_capture_size"], 8)
        # Mirror the upstream round-up/filter logic: all C1 K=2/4/7 shapes,
        # plus the rounded C2 K=2 shape; no broad target graph allocation.
        shapes = {( ((n+q-1)//q)*q, (n+q-1)//q, q)
                  for n in config["cudagraph_capture_sizes"] for q in [3, 5, 8]
                  if ((n+q-1)//q)*q <= config["max_cudagraph_capture_size"]}
        self.assertEqual(shapes, {(3, 1, 3), (5, 1, 5), (8, 1, 8), (6, 2, 3)})

    def test_reject_unqualified_profiles(self):
        for changes in ({"ABLIT": "1"}, {"GLM_MAX_SEQS": "7"},
                        {"GLM_BATCH_TOKENS": "0"}, {"DRAFT_MODEL_REVISION": "wrong"},
                        {"GLM_MAX_MODEL_LEN": "2000000"}, {"GLM_TARGET_GRAPHS": "all"},
                        {"GLM53_KDA_STATE_DTYPE": "float8"},
                        {"GLM_FP8_WRITER": "unknown"},
                        {"GLM_SPECULATION": "unknown"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.args(**changes)


if __name__ == "__main__":
    unittest.main()
