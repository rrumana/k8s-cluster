"""Cache-advice safety checks; never evict real cache or access the cluster."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import release_model_cache


class ReleaseTests(unittest.TestCase):
    def run_helper(self, root, execute=False):
        with patch.object(release_model_cache, "Path", return_value=root), \
             patch("sys.argv", ["test"] + (["--execute"] if execute else [])), \
             contextlib.redirect_stdout(io.StringIO()):
            release_model_cache.main()

    def test_dry_run_and_explicit_execution_leave_files_unchanged(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(release_model_cache.os, "posix_fadvise") as advise:
            root = Path(directory)
            shard = root / "model.safetensors"
            shard.write_bytes(b"synthetic model fixture")
            self.run_helper(root)
            advise.assert_not_called()
            self.run_helper(root, execute=True)
            advise.assert_called_once()
            self.assertEqual(advise.call_args.args[1:3], (0, 0))
            self.assertEqual(advise.call_args.args[3], release_model_cache.os.POSIX_FADV_DONTNEED)
            self.assertEqual(shard.read_bytes(), b"synthetic model fixture")

    def test_rejects_empty_directory_and_symlink_before_any_advice(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(release_model_cache.os, "posix_fadvise") as advise:
            root = Path(directory)
            with self.assertRaises(ValueError):
                self.run_helper(root, execute=True)
            (root / "a.safetensors").write_bytes(b"fixture")
            (root / "z.safetensors").symlink_to(root / "a.safetensors")
            with self.assertRaises(ValueError):
                self.run_helper(root, execute=True)
            advise.assert_not_called()


if __name__ == "__main__":
    unittest.main()
