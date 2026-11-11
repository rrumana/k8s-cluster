"""Delete only this completed run's receipt files; never open an OSD device."""
import json
import os
import stat

FSID = "30000b52-f7e2-4045-91c1-22032522ab99"
RUN = "20261110"
NAMES = (".post-rebalance-trim-20261110.json", ".post-rebalance-trim-20261110.next")
for row in json.loads(os.environ["RECEIPTS"]):
    osd = row["osd"]
    fd = os.open("/osds/" + str(osd), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        def read(name):
            f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(f) as data:
                return data.read()
        for name, expected in [("whoami", str(osd)), ("fsid", row["uuid"]),
                               ("ceph_fsid", FSID), ("type", "bluestore")]:
            if read(name).strip() != expected:
                raise RuntimeError("OSD identity mismatch: %s/%s" % (osd, name))
        for name in NAMES:
            try:
                before = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                print(json.dumps({"osd": osd, "file": name, "status": "already absent"}), flush=True)
                continue
            if not stat.S_ISREG(before.st_mode):
                raise RuntimeError("refusing non-regular receipt file")
            receipt = json.loads(read(name))
            expected = {"run": RUN, "osd": osd, "uuid": row["uuid"], "fsid": FSID,
                        "success": True, "fsck_ok": True}
            if any(receipt.get(k) != v for k, v in expected.items()):
                raise RuntimeError("receipt identity/status mismatch for OSD " + str(osd))
            after = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                raise RuntimeError("receipt changed during validation")
            os.unlink(name, dir_fd=fd)
            print(json.dumps({"osd": osd, "file": name, "status": "removed"}), flush=True)
    finally:
        os.close(fd)
print("completed receipt cleanup", flush=True)
