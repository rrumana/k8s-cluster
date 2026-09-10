"""CPU-only launch argument tests; no models, CUDA, fabric or secrets loaded."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cluster/apps/ai/vllm"))
import launch


class MemoryArgsTest(unittest.TestCase):
    def test_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(launch.glm_memory_args(), ["--max-model-len", "131072"])

    def test_explicit_per_rank_budget(self):
        with patch.dict(os.environ, {"GLM_MAX_MODEL_LEN": "500000", "GLM_KV_CACHE_BYTES": "12348030976"}, clear=True):
            self.assertEqual(launch.glm_memory_args(), ["--max-model-len", "500000", "--kv-cache-memory-bytes", "12348030976"])

    def test_invalid_context(self):
        for value in ("0", "-1", "1000001", "oops"):
            with self.subTest(value=value), patch.dict(os.environ, {"GLM_MAX_MODEL_LEN": value}, clear=True):
                with self.assertRaises(ValueError):
                    launch.glm_memory_args()

    def test_invalid_cache(self):
        for value in ("0", "-1", str(16 * 1024**3 + 1), "11.5Gi"):
            with self.subTest(value=value), patch.dict(os.environ, {"GLM_KV_CACHE_BYTES": value}, clear=True):
                with self.assertRaises(ValueError):
                    launch.glm_memory_args()


if __name__ == "__main__":
    unittest.main()
