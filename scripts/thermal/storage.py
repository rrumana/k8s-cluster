"""Run inside the Rook toolbox. Seed and remove only an explicitly named scratch namespace."""

import concurrent.futures as futures
import json
import random
import re
import select
import sys
import time
import os
import rados

POOL = "ceph-block-app-replicated"
OBJECTS = 16384
SIZE = 4 * 1024 * 1024
MARKER = "lab32-manifest"
MANIFEST = f"LAB32-v1 {OBJECTS} {SIZE}".encode()


def key(i):
    return f"thermal-{i:05d}"


def main():
    mode, namespace = sys.argv[1:]
    if not re.fullmatch(r"lab32-[a-f0-9]{32}", namespace):
        raise ValueError("expected dedicated LAB-32 UUID namespace")
    with rados.Rados(conffile="/etc/ceph/ceph.conf") as cluster:
        with cluster.open_ioctx(POOL) as io:
            io.set_namespace(namespace)
            if mode == "prepare":
                if next(iter(io.list_objects()), None) is not None:
                    raise ValueError("namespace already occupied; choose a fresh UUID")
                for i in range(OBJECTS):
                    io.write_full(key(i), os.urandom(SIZE))
                io.write_full(MARKER, MANIFEST)
                return
            if mode == "cleanup":
                # Also permits cleanup of interrupted preparation. Never delete unknown names.
                for i in range(OBJECTS):
                    try:
                        io.remove_object(key(i))
                    except rados.ObjectNotFound:
                        pass
                try:
                    io.remove_object(MARKER)
                except rados.ObjectNotFound:
                    pass
                return
            if mode != "read" or io.read(MARKER) != MANIFEST:
                raise ValueError("scratch dataset unavailable")

            # Discard buffers in the worker rather than retaining them in futures.
            def read_one():
                return len(io.read(key(random.randrange(OBJECTS)), SIZE))

            total = 0
            pending = set()
            depth = 0
            last = time.monotonic()
            with futures.ThreadPoolExecutor(max_workers=4) as threads:
                while time.monotonic() - last < 25:
                    if select.select([sys.stdin], [], [], 0 if pending else 0.2)[0]:
                        line = sys.stdin.readline()
                        if not line:
                            break
                        cmd = json.loads(line)
                        if cmd.get("stop"):
                            break
                        depth = cmd["depth"]
                        if not 0 <= depth <= 4:
                            raise ValueError("invalid queue depth")
                        last = time.monotonic()
                        print(json.dumps({"bytes": total}), flush=True)
                    while len(pending) < depth:
                        pending.add(threads.submit(read_one))
                    if pending:
                        done, pending = futures.wait(
                            pending, timeout=0.1, return_when=futures.FIRST_COMPLETED
                        )
                        for f in done:
                            if f.result() != SIZE:
                                raise IOError("short read")
                            total += SIZE


main()
