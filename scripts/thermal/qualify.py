#!/usr/bin/env python3
"""LAB-32 controller. Run on a workstation outside the six-node load."""

import argparse
import concurrent.futures
import datetime
import inspect
import json
import math
import os
from pathlib import Path
import re
import select
import shlex
import signal
import subprocess as sp
import sys
import time
import uuid
import node

HERE = Path(__file__).resolve().parent
NODES = [f"eva-{i}" for i in range(1, 5)] + ["spark-1", "spark-2"]
TOOL = ["kubectl", "-n", "rook-ceph", "exec", "-i", "deploy/rook-ceph-tools", "--"]
SSH = [
    "ssh",
    "-T",
    "-oBatchMode=yes",
    "-oConnectTimeout=5",
    "-oServerAliveInterval=5",
    "-oServerAliveCountMax=2",
]
LIMITS = {"cpu": 95, "gpu": 85, "ssd": 70, "other": 85}
PERIOD = 5


def command(args):
    return sp.check_output(args, text=True, timeout=8)


def ceph(*args):
    return json.loads(command(TOOL + ["ceph", *args, "--format=json"]))


def healthy():
    status = ceph("status")
    pgs = status["pgmap"]["pgs_by_state"]
    if (
        status["health"]["status"] != "HEALTH_OK"
        or len(status["quorum"]) < 3
        or not pgs
        or any(set(x["state_name"].split("+")) != {"active", "clean"} for x in pgs)
    ):
        raise RuntimeError(
            f"Ceph health/quorum/PG gate: {status['health']['status']} {pgs}"
        )
    if (status["osdmap"]["num_up_osds"], status["osdmap"]["num_in_osds"]) != (16, 16):
        raise RuntimeError("OSDs left the test")
    if status["fsid"] != "30000b52-f7e2-4045-91c1-22032522ab99":
        raise RuntimeError("unexpected Ceph cluster")
    return status["fsid"]


def layout():
    maps = {n: {} for n in NODES}
    tree = ceph("osd", "tree")["nodes"]
    osds = {
        r["id"]
        for r in tree
        if r["type"] == "osd" and r["status"] == "up" and r["reweight"] > 0
    }
    for r in ceph("osd", "metadata"):
        host, dev = r["hostname"], r["devices"]
        if (
            host not in NODES[:4]
            or not re.fullmatch(r"nvme\d+n\d+", dev)
            or r["id"] not in osds
            or dev in maps[host]
        ):
            raise ValueError(f"unexpected OSD mapping {host}/{dev}")
        maps[host][dev] = r["id"]
    if len(osds) != 16 or any(len(maps[n]) != 4 for n in NODES[:4]):
        raise ValueError("expected 16 up/in NVMe OSDs, four per Eva")
    return maps


def inventory():
    pods = json.loads(command(["kubectl", "get", "pods", "-A", "-o", "json"]))["items"]
    owners = set()
    for p in pods:
        if p["status"]["phase"] in ("Succeeded", "Failed"):
            continue
        m = p["metadata"]
        refs = [r for r in m.get("ownerReferences", []) if r.get("controller")]
        owner = refs[0]["kind"] + "/" + refs[0]["name"] if refs else "Pod/" + m["name"]
        owners.add(m["namespace"] + "/" + owner)
    return sorted(owners)


def store(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def record(directory, obj):
    row = {"utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), **obj}
    with (directory / "samples.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
        f.flush()


class Peer:
    def __init__(self, args):
        self.p = sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, text=True, bufsize=1)

    def exchange(self, cmd):
        self.p.stdin.write(json.dumps(cmd) + "\n")
        self.p.stdin.flush()
        if not select.select([self.p.stdout], [], [], 10)[0]:
            raise RuntimeError("worker telemetry timeout")
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError("worker stopped; see preceding diagnostics")
        return json.loads(line)

    def close(self):
        try:
            self.p.stdin.close()  # EOF stops children, including on coordinator disconnect.
        except BrokenPipeError:
            pass


def host_peer(host, disks, observe_only=False):
    env = {
        "LAB32_CPU": "import hashlib, os, sys\n"
        + inspect.getsource(node.cpu_load)
        + "\ncpu_load(int(sys.argv[1]))",
        "LAB32_CUDA": "import ctypes as C\n"
        + inspect.getsource(node.cuda_load)
        + "\ncuda_load()",
        "LAB32_AMD": (HERE / "amd.py").read_text(),
    }
    cfg = {
        "node": host,
        "disks": list(disks),
        "limits": LIMITS,
        "observe_only": observe_only,
    }
    remote = [
        "timeout",
        "100m",
        "env",
        *[f"{k}={v}" for k, v in env.items()],
        "python3",
        "-u",
        "-c",
        (HERE / "node.py").read_text(),
        json.dumps(cfg),
    ]
    return Peer(SSH + [host, shlex.join(remote)])


def storage_command(mode, namespace):
    return TOOL + [
        "timeout",
        "100m",
        "python3",
        "-u",
        "-c",
        (HERE / "storage.py").read_text(),
        mode,
        namespace,
    ]


def stop(peers):
    for peer in peers.values():
        peer.close()
    deadline = time.monotonic() + 27
    bad = []
    for name, peer in peers.items():
        try:
            rc = peer.p.wait(timeout=max(0.1, deadline - time.monotonic()))
            if rc:
                bad.append((name, rc))
        except sp.TimeoutExpired:
            peer.p.terminate()
            bad.append((name, "no stop acknowledgement"))
    if bad:
        print("Verify remote shutdown:", bad, file=sys.stderr, flush=True)
    return not bad


def samples(peers, commands):
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(peers)) as executor:
        tasks = {
            n: executor.submit(peer.exchange, commands[n]) for n, peer in peers.items()
        }
        return {n: f.result() for n, f in tasks.items()}


def off_commands():
    return {n: {"cpu": 0, "gpu": False} for n in NODES}


def meter_read(path):
    m = json.loads(path.read_text())
    if not 0 <= time.time() - m["time"] <= 90:
        raise RuntimeError("meter observation older than 90 seconds or future-dated")
    for key in ("watts", "amps", "volts"):
        if not math.isfinite(m[key]) or m[key] <= 0:
            raise ValueError(f"invalid meter {key}")
    return m


def qualify(a):
    if not math.isfinite(a.disk_mib_s) or a.disk_mib_s <= 0:
        raise ValueError("minimum per-drive throughput must be positive")
    if a.thermal_only:
        if any(v is not None for v in (a.meter, a.max_amps, a.max_watts, a.other_amps)):
            raise ValueError("meter options apply only to combined power qualification")
    else:
        if None in (a.meter, a.max_amps, a.max_watts, a.other_amps, a.ambient):
            raise ValueError("combined qualification requires meter, power limits, reserve and ambient")
        if not math.isfinite(a.ambient):
            raise ValueError("invalid ambient temperature")
        if not math.isfinite(a.other_amps) or not 0 <= a.other_amps < 12:
            raise ValueError("supply a conservative upper bound for other branch loads")
        if a.max_amps + a.other_amps > 12:
            raise ValueError(
                "PDU limit plus reserved non-PDU current must be <= 12 A on this 15 A circuit"
            )
        if not all(
            math.isfinite(v) and v > 0 for v in (a.max_amps, a.max_watts, a.disk_mib_s)
        ):
            raise ValueError("limits and minimum per-drive throughput must be positive")
    fsid = healthy()
    maps = layout()
    allowed = set(a.allowlist.read_text().splitlines())

    def check_inventory():
        unexpected = set(inventory()) - allowed
        if unexpected:
            raise RuntimeError(
                "unapproved active workload(s): " + ", ".join(sorted(unexpected))
            )

    check_inventory()
    if not a.thermal_only:
        baseline = meter_read(a.meter)
        if baseline["amps"] >= a.max_amps or baseline["watts"] >= a.max_watts:
            raise ValueError("PDU already at stop limit")
    a.out.mkdir(parents=True, exist_ok=False)
    peers = {}
    peak_w = peak_a = 0
    peak_cpu = {n: 0 for n in NODES}
    peak_gpu = {n: 0 for n in NODES}
    maxima = {}
    good_seconds = total_seconds = gap = 0
    outcome = "ABORTED"
    detail = "startup"
    try:
        store(
            a.out / "plan.json",
            {
                "thermal_only": a.thermal_only,
                "nodes": maps,
                "fsid": fsid,
                "approved_workloads": sorted(allowed),
                "branch_rating_amps": 15,
                "reserved_other_amps": a.other_amps,
                "max_meter_amps": a.max_amps,
                "max_meter_watts": a.max_watts,
                "min_disk_mib_s": a.disk_mib_s,
                "ambient_c": a.ambient,
                "installation": a.notes,
                "temperature_stops_c": LIMITS,
                "namespace": a.namespace,
            },
        )
        for name in NODES:
            peers[name] = host_peer(name, maps[name])
        by_lane = []
        for i in range(4):
            for n in NODES[:4]:
                dev, osd = sorted(maps[n].items())[i]
                name = f"osd-{osd}"
                by_lane.append(name)
                peers[name] = Peer(
                    [
                        "kubectl",
                        "-n",
                        "rook-ceph",
                        "exec",
                        "-i",
                        "deploy/rook-ceph-" + name,
                        "-c",
                        "osd",
                        "--",
                        "timeout",
                        "100m",
                        "python3",
                        "-u",
                        "-c",
                        (HERE / "osd.py").read_text(),
                        str(osd),
                        dev,
                    ]
                )
        idle_osds = {k: {"active": False} for k in by_lane}
        peers["ceph"] = Peer(storage_command("read", a.namespace))
        initial = samples(peers, {**off_commands(), **idle_osds, "ceph": {"depth": 0}})
        if any(initial[n]["trips"] for n in NODES):
            raise RuntimeError(
                "baseline over temperature: "
                + str([t for n in NODES for t in initial[n]["trips"]])
            )
        cores = {n: initial[n]["cores"] for n in NODES}
        # Increase CPU duty first, then add GPUs individually, then increase client concurrency.
        stages = [
            ("baseline", 0, 0, 0),
            ("cpu-25", 0.25, 0, 0),
            ("cpu-50", 0.5, 0, 0),
            ("cpu-100", 1, 0, 0),
        ]
        stages.extend((f"gpu-{n}", 1, i, 0) for i, n in enumerate(NODES, 1))
        stages.extend((f"read-qd{q}", 1, 6, q) for q in (1, 2, 4))
        stages.extend((f"ssd-{i}", 1, 6, 4) for i in (4, 8, 12, 16))
        stages.append(("soak", 1, 6, 4))
        last_check = 0
        last_bytes = 0
        for stage, fraction, gpus, depth in stages:
            begin = time.monotonic()
            wall_begin = time.time()
            print(
                stage,
                "" if a.thermal_only else "— record a fresh meter reading after the load settles",
                flush=True,
            )
            previous = None
            qualified = None
            while True:
                now = time.monotonic()
                m = None
                if not a.thermal_only:
                    m = meter_read(a.meter)
                    peak_w = max(peak_w, m["watts"])
                    peak_a = max(peak_a, m["amps"])
                    if m["amps"] >= a.max_amps or m["watts"] >= a.max_watts:
                        record(a.out, {"stage": stage, "stop_meter": m})
                        raise RuntimeError(
                            f"PDU reached stop at {m['amps']} A / {m['watts']} W"
                        )
                if now - last_check >= 30:
                    if healthy() != fsid:
                        raise RuntimeError("cluster identity changed")
                    check_inventory()
                    last_check = now
                commands = {
                    n: {"cpu": math.ceil(cores[n] * fraction), "gpu": i < gpus}
                    for i, n in enumerate(NODES)
                }
                drives = (
                    16
                    if stage == "soak"
                    else int(stage[4:]) if stage.startswith("ssd-") else 0
                )
                commands.update(
                    {name: {"active": i < drives} for i, name in enumerate(by_lane)}
                )
                row = samples(peers, {**commands, "ceph": {"depth": depth}})
                dt = now - previous if previous is not None else 0
                if dt > 20:
                    raise RuntimeError("sampling stalled")
                previous = now
                client_bytes = row["ceph"]["bytes"]
                qualifies = (
                    dt > 0
                    and client_bytes > last_bytes
                    and all(
                        min(row[n]["cpu"]) >= 95 and row[n]["gpu"] >= 95 for n in NODES
                    )
                    and all(
                        rate >= a.disk_mib_s
                        for n in NODES[:4]
                        for rate in row[n]["disk_mib_s"].values()
                    )
                )
                last_bytes = client_bytes
                for n in NODES:
                    if set(row[n]["temps"]) != set(initial[n]["temps"]):
                        raise RuntimeError("thermal telemetry coverage changed on " + n)
                    for sensor, value in row[n]["temps"].items():
                        name = n + "/" + sensor
                        maxima[name] = max(value, maxima.get(name, value))
                record(
                    a.out,
                    {
                        "stage": stage,
                        "meter": m,
                        "nodes": row,
                        "qualified_sample": qualifies,
                    },
                )
                trips = [f"{n}: {t}" for n in NODES for t in row[n]["trips"]]
                if trips:
                    raise RuntimeError(", ".join(trips))
                if stage == "soak":
                    for n in NODES:
                        peak_cpu[n] = max(peak_cpu[n], min(row[n]["cpu"]))
                        peak_gpu[n] = max(peak_gpu[n], row[n]["gpu"])
                if stage != "soak":
                    if now - begin >= 20 and (a.thermal_only or m["time"] >= wall_begin + 15):
                        break
                    if now - begin > 120:
                        raise RuntimeError("stage meter confirmation missing")
                else:
                    if qualified is None:
                        if qualifies:
                            qualified = now
                        elif now - begin > 180:
                            raise RuntimeError(
                                "full CPU/GPU/read coverage never reached"
                            )
                    else:
                        total_seconds += dt
                        good_seconds += dt if qualifies else 0
                        gap = 0 if qualifies else gap + dt
                        if gap > 30:
                            raise RuntimeError(
                                "lost simultaneous full-load coverage for >30s"
                            )
                        if now - qualified >= 3600:
                            if good_seconds / total_seconds < 0.95:
                                raise RuntimeError("less than 95% qualifying coverage")
                            if (
                                min(peak_cpu.values()) < 99
                                or min(peak_gpu.values()) < 99
                            ):
                                raise RuntimeError(
                                    "near-100% peak was not observed on every CPU set and GPU"
                                )
                            outcome = "OBSERVED_ENVELOPE_PASSED"
                            detail = "one-hour combined load completed"
                            break
                time.sleep(max(0, PERIOD - (time.monotonic() - now)))
    except (Exception, KeyboardInterrupt) as e:
        detail = str(e) or type(e).__name__
        raise
    finally:
        stopped = stop(peers)
        if outcome == "OBSERVED_ENVELOPE_PASSED":
            try:
                healthy()
            except Exception as e:
                outcome = "INCONCLUSIVE"
                detail = "post-load Ceph health: " + str(e)
        if not stopped and outcome == "OBSERVED_ENVELOPE_PASSED":
            outcome = "INCONCLUSIVE"
        summary = dict(
            outcome=outcome,
            detail=detail,
            thermal_only=a.thermal_only,
            peak_observed_watts=None if a.thermal_only else peak_w,
            peak_observed_amps=None if a.thermal_only else peak_a,
            peak_min_core_utilization=peak_cpu,
            peak_gpu_utilization=peak_gpu,
            peak_temperatures_c=maxima,
            qualified_seconds=good_seconds,
            soak_seconds=total_seconds,
            workers_acknowledged_stop=stopped,
        )
        store(a.out / "summary.json", summary)
        print(outcome, detail, "—", a.out / "summary.json", flush=True)
    if outcome != "OBSERVED_ENVELOPE_PASSED":
        raise RuntimeError(outcome)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("preflight")
    sub.add_parser("inventory")
    sub.add_parser("cooldown").add_argument("output", type=Path)
    for name in ("prepare", "cleanup"):
        p = sub.add_parser(name)
        p.add_argument("namespace")
        p.add_argument("--confirm-scratch", action="store_true", required=True)
    p = sub.add_parser("meter")
    p.add_argument("path", type=Path)
    for key in ("watts", "amps", "volts"):
        p.add_argument("--" + key, type=float, required=True)
    p = sub.add_parser("run")
    p.add_argument("namespace")
    p.add_argument("--allowlist", type=Path, required=True)
    p.add_argument("--thermal-only", action="store_true")
    p.add_argument("--meter", type=Path)
    p.add_argument("--out", type=Path, required=True)
    for key in ("max-watts", "max-amps", "other-amps", "ambient"):
        p.add_argument("--" + key, type=float)
    p.add_argument("--disk-mib-s", type=float, required=True)
    p.add_argument("--notes", required=True)
    p.add_argument("--confirm-window", action="store_true", required=True)
    a = parser.parse_args()
    if a.mode == "cooldown":
        maps = layout()
        peers = {}
        try:
            for n in NODES:
                peers[n] = host_peer(n, maps[n], observe_only=True)
            with a.output.open("x") as out:
                start = time.monotonic()
                while True:
                    row = samples(peers, off_commands())
                    print(
                        json.dumps({"time": time.time(), "nodes": row}),
                        file=out,
                        flush=True,
                    )
                    if time.monotonic() - start >= 120:
                        break
                    time.sleep(5)
            print("Cooldown logged. Ceph", healthy())
        finally:
            stop(peers)
    elif a.mode == "inventory":
        print("\n".join(inventory()))
    elif a.mode == "meter":
        if any(not math.isfinite(v) or v <= 0 for v in (a.watts, a.amps, a.volts)):
            parser.error("invalid reading")
        tmp = a.path.with_name(a.path.name + "." + uuid.uuid4().hex)
        store(tmp, dict(watts=a.watts, amps=a.amps, volts=a.volts, time=time.time()))
        tmp.replace(a.path)
    elif a.mode == "preflight":
        print("Ceph", healthy(), flush=True)
        maps = layout()
        peers = {}
        try:
            for n in NODES:
                peers[n] = host_peer(n, maps[n], observe_only=True)
            data = samples(peers, off_commands())
            for n in NODES:
                print(n, data[n]["cores"], "CPUs", maps[n], data[n]["temps"])
                if n.startswith("eva"):
                    sp.run(
                        SSH + [n, "python3 - probe"],
                        input=(HERE / "amd.py").read_bytes(),
                        check=True,
                        timeout=10,
                    )
                else:
                    command(
                        SSH
                        + [
                            n,
                            "python3 -c "
                            + shlex.quote(
                                "import ctypes;ctypes.CDLL('libcudart.so');ctypes.CDLL('libcublas.so')"
                            ),
                        ]
                    )
            trips = [f"{n}: {t}" for n in NODES for t in data[n]["trips"]]
            if trips:
                raise SystemExit("NO-GO at current baseline: " + ", ".join(trips))
            print("Suggested scratch namespace: lab32-" + uuid.uuid4().hex)
        finally:
            stop(peers)
    elif a.mode in ("prepare", "cleanup"):
        healthy()
        if a.mode == "prepare":
            pool = next(
                p
                for p in ceph("df")["pools"]
                if p["name"] == "ceph-block-app-replicated"
            )
            if pool["stats"]["max_avail"] < 256 * 1024**3:
                raise RuntimeError(
                    "scratch pool has less than 256 GiB logical headroom"
                )
        sp.run(storage_command(a.mode, a.namespace), check=True)
    else:
        qualify(a)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main()
