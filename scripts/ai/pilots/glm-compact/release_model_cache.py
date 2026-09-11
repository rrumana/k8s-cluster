"""One-shot operator diagnostic after loading; never alters model file data.

Release only reclaimable clean page cache for regular safetensors in the
serving container's /model mount. No recursion, global drop_caches, or tuning
daemon. DONTNEED is advisory, so file bytes are NOT bytes actually reclaimed.
"""
import argparse
import json
import os
from pathlib import Path
import stat


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    root = Path("/model")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Require the existing /model directory mount")
    shards = sorted(root.glob("*.safetensors"))
    if not shards:
        raise ValueError("No model shards found")
    sizes = []
    # Validate all targets before issuing the first advisory eviction.
    for shard in shards:
        info = shard.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Not a regular model shard: {shard.name}")
        sizes.append(info.st_size)
    if args.execute:
        for shard in shards:
            fd = os.open(shard, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("Shard changed type")
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
    print(json.dumps({"execute": args.execute, "root": str(root),
                      "shards": len(shards), "file_bytes": sum(sizes),
                      "note": "Advisory clean-cache eviction only; model files unchanged"}))


if __name__ == "__main__":
    main()
