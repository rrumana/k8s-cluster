"""Leased, local direct reader on the already-running OSD. No write-capable device fd."""

import ctypes
import json
import mmap
import os
from pathlib import Path
import select
import signal
import stat
import sys

osd, expected = sys.argv[1:]
path = Path("/var/lib/ceph/osd") / ("ceph-" + str(int(osd))) / "block"
if path.resolve().name != expected or not stat.S_ISBLK(path.stat().st_mode):
    raise RuntimeError(
        f"OSD {osd} block link differs from discovered device {expected}"
    )


def stream(parent):
    # SIGKILL even if the supervisor is terminated before its finally block.
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
        os._exit(1)
    signal.alarm(95 * 60)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECT)
    with mmap.mmap(-1, 4 * 1024 * 1024) as buffer:
        while True:
            if os.readv(fd, [buffer]) == 0:
                os.lseek(fd, 0, os.SEEK_SET)


pid = None
signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
try:
    while select.select([sys.stdin], [], [], 25)[0]:
        line = sys.stdin.readline()
        if not line:
            break
        cmd = json.loads(line)
        if cmd.get("stop"):
            break
        if pid and os.waitpid(pid, os.WNOHANG)[0]:
            pid = None
            raise RuntimeError("direct reader exited")
        if cmd["active"] and not pid:
            parent = os.getpid()
            pid = os.fork()
            if pid == 0:
                try:
                    stream(parent)
                finally:
                    os._exit(1)
        print(json.dumps({"osd": int(osd), "reading": bool(pid)}), flush=True)
finally:
    if pid:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
