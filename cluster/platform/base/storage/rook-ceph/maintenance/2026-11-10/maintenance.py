"""One-shot, checkpointed recovery -> deep scrub -> rolling BlueStore fsck/trim.

Deployed through GitOps. Never opens raw devices in the coordinator. The temporary
OSD init container uses Ceph's allocator-aware offline tool, not whole-disk discard.
"""
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

RUN = "20261110"
FSID = "30000b52-f7e2-4045-91c1-22032522ab99"
STATE = "ceph-maintenance-20261110-r2-state"
INIT = "post-rebalance-trim-20261110"
HOLD = "ceph.rook.io/do-not-reconcile"
EXPECTED = set(range(15))
POLL = 20
ALLOWED_WARNINGS = {"BLUESTORE_SLOW_OP_ALERT", "PG_NOT_SCRUBBED", "PG_NOT_DEEP_SCRUBBED"}

# Executed in an init container AFTER Rook's raw activation/BlueFS expansion.
# It always lets the OSD start, even when a check/trim fails. The coordinator
# reads its termination receipt and then halts the sequence on any failure.
WORKER = r'''
import json, os, pathlib, re, stat, subprocess, sys, time
osd, uuid, fsid, run = sys.argv[1:5]
p = pathlib.Path('/var/lib/ceph/osd/ceph-' + osd)
receipt = dict(run=run, osd=int(osd), uuid=uuid, fsid=fsid, success=False)
marker = p / ('.post-rebalance-trim-' + run + '.json')
preflight = len(sys.argv) > 5 and sys.argv[5] == 'preflight'
try:
    for name, expected in [('whoami', osd), ('fsid', uuid), ('ceph_fsid', fsid), ('type', 'bluestore')]:
        if (p / name).read_text().strip() != expected:
            raise RuntimeError('OSD identity mismatch: ' + name)
    device = (p / 'block').resolve(strict=True)
    s = device.stat()
    if not stat.S_ISBLK(s.st_mode):
        raise RuntimeError('block is not a block device')
    disk = pathlib.Path('/sys/dev/block/%d:%d' % (os.major(s.st_rdev), os.minor(s.st_rdev)))
    if int((disk / 'queue/discard_max_bytes').read_text()) <= 0:
        raise RuntimeError('device does not advertise discard')
    # This run is for single-device raw OSDs only. Do not silently omit a DB/WAL.
    if any((p / name).exists() or (p / name).is_symlink() for name in ['block.db', 'block.wal']):
        raise RuntimeError('unexpected separate DB/WAL device; manual review required')
    receipt['device'] = str(device)
    if preflight:
        print(json.dumps(dict(receipt, preflight=True)), flush=True)
        sys.exit(0)
    if marker.exists():
        old = json.loads(marker.read_text())
        if all(old.get(k) == receipt[k] for k in ['run', 'osd', 'uuid', 'fsid']) and old.get('success'):
            receipt = dict(old, cached=True)
        else:
            raise RuntimeError('existing trim receipt has unexpected identity/status')
    else:
        def tool(action, extra=()):
            command = ['timeout', '--signal=TERM', '--kill-after=60', '1800',
                       '/usr/bin/ceph-bluestore-tool', '--no-mon-config',
                       action, '--path', str(p), '--log-file', '/dev/stderr', '--log-level', '1', *extra]
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            print(action + ': ' + result.stdout[-6000:], flush=True)
            if result.returncode:
                raise RuntimeError(action + ' exited ' + str(result.returncode))
            return result.stdout
        # The trim tool explicitly requires a healthy allocator. Deep scrub alone
        # verifies RADOS data, so also check offline BlueStore metadata here.
        tool('fsck')
        receipt['fsck_ok'] = True
        def counters():
            v = (disk / 'stat').read_text().split()
            if len(v) < 15:
                raise RuntimeError('discard counters unavailable')
            return int(v[11]), int(v[13])
        before = counters()
        # In Ceph 20.2.5 try_discard() otherwise silently returns without I/O,
        # even though trim_free_space() still prints 'trim done'. CLI only;
        # ongoing OSD discard policy is deliberately unchanged.
        output = tool('trim', ['--yes-i-really-really-mean-it', '--bdev-enable-discard=true',
                               '--bdev-async-discard-threads=0'])
        after = counters()
        if 'device bdev-block trim done' not in output or re.search(
                r'does not support trim|_discard[^\n]*(?:failed|error)|Input/output error|Operation not supported', output, re.I):
            raise RuntimeError('trim reported an unsupported/failed operation')
        receipt['discard_ios'] = after[0] - before[0]
        receipt['discard_bytes'] = (after[1] - before[1]) * 512
        if receipt['discard_ios'] <= 0 or receipt['discard_bytes'] <= 0:
            raise RuntimeError('no discard observed at the block layer')
        receipt.update(success=True, completed_at=time.time())
        tmp = marker.with_suffix('.next')
        tmp.write_text(json.dumps(receipt))
        tmp.replace(marker)
except Exception as error:
    receipt['error'] = str(error)
    print('maintenance failed: ' + str(error), flush=True)
    if preflight:
        sys.exit(1)  # The read-only preflight must never alter a live OSD.
pathlib.Path('/dev/termination-log').write_text(json.dumps(receipt))
print(json.dumps(receipt), flush=True)
# A failed maintenance check must not leave this OSD stuck in Init:Error.
sys.exit(0)
'''


def stamp(value):
    # Ceph emits compact UTC offsets (+0000). Python 3.9 in the deployed Ceph
    # image rejects those in fromisoformat(), although newer Python accepts
    # them. strptime's %z supports the actual wire format on both runtimes.
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt).timestamp()
        except ValueError:
            pass
    raise ValueError("invalid or timezone-less Ceph timestamp: " + repr(value))


def event(message, **fields):
    print(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(), message=message, **fields)), flush=True)


def pg_stats(data):
    return data.get("pg_map", data)["pg_stats"]


def integrity(status, pgs):
    if status.get("fsid") != FSID:
        raise RuntimeError("unexpected Ceph cluster identity")
    if status["health"]["status"] == "HEALTH_ERR":
        raise RuntimeError("Ceph HEALTH_ERR; maintenance halted")
    for pg in pgs:
        flags = set(pg["state"].split("+"))
        counts = pg["stat_sum"]
        if flags & {"inconsistent", "incomplete", "unfound"} or any(
            counts.get(k, 0) for k in ["num_scrub_errors", "num_shallow_scrub_errors", "num_deep_scrub_errors", "num_objects_unfound"]
        ):
            raise RuntimeError("PG data-integrity error: " + pg["pgid"])


def clean(status, pgs, osdmap, idle=False):
    integrity(status, pgs)
    osds = osdmap["osds"]
    if {o["osd"] for o in osds} != EXPECTED or any(o["up"] != 1 or o["in"] != 1 for o in osds):
        return False
    if len(status.get("quorum", [])) != 3 or not status["mgrmap"]["available"]:
        return False
    if set(status["health"]["checks"]) - ALLOWED_WARNINGS:
        return False
    flags = set(osdmap.get("flags", "").split(","))
    if flags & {"noscrub", "nodeep-scrub", "nodeep_scrub", "pause", "pauserd", "pausewr", "norecover", "nobackfill", "noup"}:
        return False
    # PG merging progresses a few groups at a time and can briefly look clean
    # between batches. Do not mistake that gap for completed rebalancing.
    if not osdmap.get("pools") or any(
        p["pg_num"] != p["pg_num_target"] or p["pg_placement_num"] != p["pg_placement_num_target"]
        for p in osdmap["pools"]
    ):
        return False
    allowed = {"active", "clean"} if idle else {"active", "clean", "scrubbing", "deep"}
    return bool(pgs) and all({"active", "clean"} <= set(p["state"].split("+")) <= allowed for p in pgs)


def remaining(pgs, since):
    return [p for p in pgs if stamp(p["last_deep_scrub_stamp"]) <= since]


def plan_init(deployment, osd, uuid):
    """Validate operator-owned shape before constructing a reversible change."""
    meta, spec = deployment["metadata"], deployment["spec"]
    pod = spec["template"]["spec"]
    if spec.get("replicas") != 1 or spec["strategy"]["type"] != "Recreate":
        raise RuntimeError("unexpected OSD deployment scale/strategy")
    if not any(o["kind"] == "CephCluster" and o["name"] == "rook-ceph" and o.get("controller") for o in meta["ownerReferences"]):
        raise RuntimeError("OSD deployment is not Rook owned")
    if HOLD in meta.get("labels", {}):
        raise RuntimeError("OSD already has a maintenance/reconcile hold")
    if pod["nodeSelector"]["kubernetes.io/hostname"] not in {"eva-1", "eva-2", "eva-3", "eva-4"}:
        raise RuntimeError("unexpected OSD host")
    osdc = next(c for c in pod["containers"] if c["name"] == "osd")
    env = {e["name"]: e.get("value") for e in osdc["env"]}
    if env.get("ROOK_OSD_ID") != str(osd) or env.get("ROOK_OSD_UUID") != uuid or osdc["command"] != ["ceph-osd"]:
        raise RuntimeError("OSD deployment identity/command mismatch")
    template = next(c for c in pod["initContainers"] if c["name"] == "expand-bluefs")
    if template["command"] != ["ceph-bluestore-tool"] or template["args"] != ["bluefs-bdev-expand", "--path", f"/var/lib/ceph/osd/ceph-{osd}"]:
        raise RuntimeError("unsupported Rook activation layout")
    if template["image"] != "quay.io/ceph/ceph:v20.2.5" or osdc["image"] != template["image"]:
        raise RuntimeError("Ceph image changed; review native trim semantics before proceeding")
    if any(c["name"] == INIT for c in pod["initContainers"]):
        raise RuntimeError("unexpected existing trim init container")
    result = copy.deepcopy(template)
    result.update(name=INIT, command=["/usr/bin/python3"], args=["-c", WORKER, str(osd), uuid, FSID, RUN],
                  terminationMessagePath="/dev/termination-log", terminationMessagePolicy="File")
    return result


class Runtime:
    def __init__(self):
        root = Path("/var/run/secrets/kubernetes.io/serviceaccount")
        self.token = root / "token"
        self.context = ssl.create_default_context(cafile=str(root / "ca.crt"))
        self.api = "https://" + os.environ["KUBERNETES_SERVICE_HOST"] + ":" + os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
        self.ns = "/api/v1/namespaces/rook-ceph/"
        self.apps = "/apis/apps/v1/namespaces/rook-ceph/deployments/"
        self.jobs = "/apis/batch/v1/namespaces/rook-ceph/jobs/"
        self.wait_previous_coordinator()
        raw = self.http("GET", self.ns + "configmaps/" + STATE)["data"]["state.json"]
        self.checkpoint_raw = raw
        self.state = json.loads(raw)
        if self.state.get("run") != RUN or self.state.get("fsid") != FSID:
            raise RuntimeError("invalid maintenance checkpoint identity")

    def wait_previous_coordinator(self):
        previous = os.environ.get("PREVIOUS_COORDINATOR_JOB")
        if not previous:
            return
        expected_uid = os.environ["PREVIOUS_COORDINATOR_UID"]
        for attempt in range(30):
            try:
                old = self.http("GET", self.jobs + previous)
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                old = None
            if old and old["metadata"]["uid"] != expected_uid:
                raise RuntimeError("previous coordinator Job identity changed")
            pods = self.http("GET", self.ns + "pods?" + urllib.parse.urlencode({
                "labelSelector": "app.kubernetes.io/name=ceph-post-rebalance-maintenance"}))["items"]
            running = any(p.get("status", {}).get("phase") not in {"Failed", "Succeeded"}
                          and any(o.get("uid") == expected_uid for o in p["metadata"].get("ownerReferences", []))
                          for p in pods)
            if not running and (old is None or old["spec"].get("suspend")):
                return
            event("waiting for previous coordinator to stop", job=previous)
            time.sleep(POLL)
        raise RuntimeError("previous coordinator did not stop; refusing concurrent writers")

    def http(self, method, path, body=None, patch="application/merge-patch+json"):
        headers = {"Authorization": "Bearer " + self.token.read_text().strip()}
        if body is not None:
            headers["Content-Type"] = patch if method == "PATCH" else "application/json"
        request = urllib.request.Request(self.api + path, None if body is None else json.dumps(body).encode(), headers, method=method)
        with urllib.request.urlopen(request, context=self.context, timeout=25) as response:
            return json.load(response)

    def save(self):
        self.state["updated_at"] = datetime.now(timezone.utc).isoformat()
        path = self.ns + "configmaps/" + STATE
        current = self.http("GET", path)
        if current["data"]["state.json"] != self.checkpoint_raw:
            raise RuntimeError("checkpoint changed by another writer; refusing concurrent maintenance")
        raw = json.dumps(self.state)
        self.http("PATCH", path, {"metadata": {"resourceVersion": current["metadata"]["resourceVersion"]},
                                  "data": {"state.json": raw}})
        self.checkpoint_raw = raw

    def ceph(self, *args, json_result=True):
        mon = Path("/etc/rook-mon/data").read_text().strip()
        # Endpoint ConfigMap entries are a=v2:IP:PORT/0,b=... . The toolbox uses
        # the same endpoint conversion; keys/keyrings never appear in output.
        endpoints = ",".join(item.split("=", 1)[-1] for item in mon.split(","))
        Path("/tmp/ceph.conf").write_text("[global]\nfsid = " + FSID + "\nmon_host = " + endpoints + "\n")
        command = ["ceph", "--conf", "/tmp/ceph.conf", "--keyring", "/etc/ceph-admin/keyring", *map(str, args)]
        if json_result:
            command += ["--format", "json"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise RuntimeError("ceph " + " ".join(map(str, args)) + ": " + result.stderr[-1000:])
        return json.loads(result.stdout) if json_result else result.stdout

    def snapshot(self):
        s = self.ceph("status")
        p = pg_stats(self.ceph("pg", "dump", "pgs"))
        o = self.ceph("osd", "dump")
        integrity(s, p)
        return s, p, o

    def wait_clean(self, idle=True):
        count = 0
        while count < 3:
            snap = self.snapshot()
            count = count + 1 if clean(*snap, idle=idle) else 0
            event("waiting for stable clean PGs", consecutive=count,
                  pg_states=snap[0]["pgmap"]["pgs_by_state"], checks=list(snap[0]["health"]["checks"]),
                  pg_changes=[dict(pool=p["pool_name"], current=p["pg_num"], target=p["pg_num_target"])
                              for p in snap[2]["pools"] if p["pg_num"] != p["pg_num_target"]
                              or p["pg_placement_num"] != p["pg_placement_num_target"]])
            if count < 3:
                time.sleep(POLL)
        return snap

    def scrub(self):
        if "scrub_since" not in self.state:
            self.wait_clean()
            self.state.update(phase="deep-scrub", scrub_since=time.time(), pending={})
            self.save()
        since = self.state["scrub_since"]
        while True:
            snap = self.snapshot()
            pgs = snap[1]
            todo = remaining(pgs, since)
            pending = self.state["pending"]
            ids = {p["pgid"] for p in todo}
            self.state["pending"] = pending = {k: v for k, v in pending.items() if k in ids}
            self.state["scrub_progress"] = dict(total=len(pgs), remaining=len(todo))
            self.save()
            if not clean(*snap):
                event("scrub scheduling paused until recovery/health settles")
                time.sleep(POLL)
                continue
            if not todo:
                final = self.wait_clean()
                if remaining(final[1], since):
                    continue  # Includes PGs created/split while we were waiting.
                self.state.update(phase="trim", deep_scrub_completed_at=time.time(), scrub_pgs=len(final[1]))
                self.save()
                event("all current PGs deep-scrubbed without errors", pgs=len(final[1]))
                return
            active_ids = {p["pgid"] for p in pgs if "scrubbing" in p["state"].split("+")}
            active = len(active_ids)
            for p in todo:
                pgid = p["pgid"]
                if pgid not in pending and pgid not in active_ids:
                    # Persist intent before requesting; resume can safely requeue.
                    pending[pgid] = time.time()
                    self.save()
                    # Queue every remaining PG as regular work. Forced deep-scrub
                    # bypasses osd_max_scrubs; schedule-deep-scrub honors Ceph's
                    # concurrency, reservations, recovery and scheduling policy.
                    # The installed CLI exposes the periodic scheduling command
                    # through the primary OSD's admin interface.
                    self.ceph("tell", "osd." + str(p["acting_primary"]),
                              "schedule-deep-scrub", pgid, json_result=False)
                    event("queued native deep scrub", pg=pgid)
                    # This command backdates the persistent PG history, keeping
                    # the scrub due across daemon restarts. Do not periodically
                    # requeue/deprioritize PGs that are waiting in Ceph's queue.
            event("deep scrub progress", total=len(pgs), remaining=len(todo), requested=list(pending), active=active)
            time.sleep(POLL)

    def deployment(self, osd):
        return self.http("GET", self.apps + "rook-ceph-osd-" + str(osd))

    def patch_deployment(self, d, changes):
        # A concurrent operator/user edit must be reviewed, never overwritten.
        tests = [{"op": "test", "path": "/metadata/uid", "value": d["metadata"]["uid"]},
                 {"op": "test", "path": "/metadata/resourceVersion", "value": d["metadata"]["resourceVersion"]}]
        return self.http("PATCH", self.apps + d["metadata"]["name"], tests + changes, "application/json-patch+json")

    def restore(self):
        a = self.state.get("active")
        if not a:
            return
        d = self.deployment(a["osd"])
        if d["metadata"]["uid"] != a["deployment_uid"]:
            raise RuntimeError("OSD deployment was replaced; refusing automatic restore")
        changes = []
        init = d["spec"]["template"]["spec"]["initContainers"]
        for i, c in enumerate(init):
            if c["name"] == INIT:
                changes.append({"op": "remove", "path": f"/spec/template/spec/initContainers/{i}"})
        if d["metadata"].get("labels", {}).get(HOLD) == "true":
            changes.append({"op": "remove", "path": "/metadata/labels/ceph.rook.io~1do-not-reconcile"})
        if changes:
            self.patch_deployment(d, changes)
            event("restored OSD deployment", osd=a["osd"])
        if a.get("noout_owned"):
            self.ceph("osd", "unset-group", "noout", "osd." + str(a["osd"]), json_result=False)
        self.state["active"] = None
        self.save()

    def wait_receipt(self, a):
        started = time.monotonic()
        while time.monotonic() - started < 4500:
            d = self.deployment(a["osd"])
            if d["metadata"]["uid"] != a["deployment_uid"]:
                raise RuntimeError("OSD deployment identity changed during maintenance")
            selector = ",".join(k + "=" + v for k, v in d["spec"]["selector"]["matchLabels"].items())
            pods = self.http("GET", self.ns + "pods?" + urllib.parse.urlencode({"labelSelector": selector}))["items"]
            for p in pods:
                if p["metadata"].get("deletionTimestamp"):
                    continue
                for init in p.get("status", {}).get("initContainerStatuses", []):
                    term = init.get("state", {}).get("terminated")
                    if init["name"] == INIT and term:
                        receipt = json.loads(term.get("message", "{}"))
                        if any(receipt.get(k) != v for k, v in {"run": RUN, "osd": a["osd"], "uuid": a["uuid"], "fsid": FSID}.items()):
                            raise RuntimeError("missing/mismatched OSD maintenance receipt")
                        if not receipt.get("success") or not receipt.get("fsck_ok") or receipt.get("discard_bytes", 0) <= 0:
                            raise RuntimeError("OSD metadata check/trim failed: " + json.dumps(receipt))
                        return receipt
            # No second OSD can be touched even if the controller restarts here.
            if not any(c["name"] == INIT for c in d["spec"]["template"]["spec"]["initContainers"]):
                raise RuntimeError("temporary trim init container disappeared")
            osds = self.ceph("osd", "dump")["osds"]
            if {o["osd"] for o in osds} != EXPECTED or any(
                (o["up"] != 1 or o["in"] != 1) for o in osds if o["osd"] != a["osd"]
            ) or self.ceph("status")["health"]["status"] == "HEALTH_ERR":
                raise RuntimeError("another OSD/cluster failed during trim; restoring current OSD")
            event("waiting for offline fsck/trim receipt", osd=a["osd"])
            time.sleep(POLL)
        raise RuntimeError("offline OSD maintenance deadline exceeded")

    def trim_one(self, osd, uuid):
        a = self.state.get("active")
        if not a:
            snap = self.wait_clean()
            d = self.deployment(osd)
            plan_init(d, osd, uuid)
            if not self.ceph("osd", "ok-to-stop", osd).get("ok_to_stop"):
                raise RuntimeError("Ceph does not permit stopping OSD " + str(osd))
            current = next(o for o in snap[2]["osds"] if o["osd"] == osd)
            a = dict(osd=osd, uuid=uuid, deployment_uid=d["metadata"]["uid"],
                     noout_owned="noout" not in current["state"] and "noout" not in snap[2].get("flags", "").split(","))
            self.state["active"] = a
            self.save()
        if not a.get("patched") and not a.get("receipt"):
            d = self.deployment(osd)
            if d["metadata"]["uid"] != a["deployment_uid"]:
                raise RuntimeError("OSD deployment replaced before trim")
            present = any(c["name"] == INIT for c in d["spec"]["template"]["spec"]["initContainers"])
            if present:
                if d["metadata"].get("labels", {}).get(HOLD) != "true":
                    raise RuntimeError("trim init exists without expected reconcile hold")
            else:
                # Also covers a coordinator restart after persisting intent but
                # before its first deployment PATCH. Recheck before stopping it.
                if a["noout_owned"]:
                    # A previous attempt may have set noout before crashing.
                    # Clear our flag before the normal health gate, then re-arm.
                    self.ceph("osd", "unset-group", "noout", "osd." + str(osd), json_result=False)
                self.wait_clean()
                d = self.deployment(osd)
                init = plan_init(d, osd, uuid)
                if not self.ceph("osd", "ok-to-stop", osd).get("ok_to_stop"):
                    raise RuntimeError("Ceph no longer permits stopping OSD " + str(osd))
                if a["noout_owned"]:
                    self.ceph("osd", "set-group", "noout", "osd." + str(osd), json_result=False)
                self.patch_deployment(d, [
                    {"op": "add", "path": "/metadata/labels/ceph.rook.io~1do-not-reconcile", "value": "true"},
                    {"op": "add", "path": "/spec/template/spec/initContainers/-", "value": init}])
                event("offline OSD metadata check/trim started", osd=osd, uuid=uuid)
            a["patched"] = True
            self.save()
        if not a.get("receipt"):
            a["receipt"] = self.wait_receipt(a)
            self.save()
        # Removing the temporary init causes one more normal Recreate rollout.
        # Native exclusive device locking prevents concurrent OSD/tool access.
        receipt = a["receipt"]
        self.state.setdefault("trimmed", {})[str(osd)] = receipt
        self.save()
        self.restore()
        self.wait_clean()
        event("OSD trim verified and normal deployment restored", **receipt)

    def run(self):
        if self.state.get("phase") == "complete":
            event("maintenance already complete; nothing to repeat")
            return
        previous = os.environ.get("PREVIOUS_COORDINATOR_JOB")
        if previous and not self.state.get("native_scheduler_handoff"):
            error = self.state.get("error")
            if self.state["phase"] != "deep-scrub" or self.state.get("active") or error not in {
                None, "maintenance interrupted by signal 15"
            }:
                raise RuntimeError("coordinator handoff requires review; refusing to clear unrelated failure")
            self.state["native_scheduler_handoff"] = dict(
                previous_job=previous, previous_uid=os.environ["PREVIOUS_COORDINATOR_UID"],
                previous_error=error, at=datetime.now(timezone.utc).isoformat())
            self.state.pop("error", None)
            self.save()
            event("resumed checkpoint with native scrub scheduling")
        if self.state.get("error"):
            self.restore()
            raise RuntimeError("previous maintenance failure requires review: " + self.state["error"])
        if self.state["phase"] in {"waiting-recovery", "deep-scrub"}:
            self.scrub()
        if self.state["phase"] != "trim":
            raise RuntimeError("unsupported checkpoint phase")
        active = self.state.get("active")
        if active:
            self.trim_one(active["osd"], active["uuid"])
        snap = self.wait_clean()
        uuids = {o["osd"]: o["uuid"] for o in snap[2]["osds"]}
        for osd in sorted(EXPECTED):
            if str(osd) not in self.state.get("trimmed", {}):
                self.trim_one(osd, uuids[osd])
        self.state.update(phase="complete", completed_at=time.time())
        self.save()
        event("deep scrub and all 15 OSD trims complete")


def main():
    runtime = Runtime()
    def interrupted(signum, frame):
        raise RuntimeError("maintenance interrupted by signal " + str(signum))
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        runtime.run()
    except Exception as error:
        event("maintenance halted", error=str(error))
        # Preserve the original failure when a later retry refuses to proceed.
        runtime.state.setdefault("error", str(error))
        try:
            runtime.save()
        finally:
            runtime.restore()
        raise


if __name__ == "__main__":
    main()
