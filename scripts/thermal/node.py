"""Remote node process for LAB-32. Receives leased load commands on stdin."""

import ctypes as C
import glob
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess as sp
import sys
import time


def cuda_load():
    # Fixed 3 x 64 MiB device buffers; SGEMM repeatedly exercises the GB10.
    rt, bl = C.CDLL("libcudart.so"), C.CDLL("libcublas.so")
    handle = C.c_void_p()
    n = 4096
    size = n * n * 4

    def ok(status):
        if status:
            raise RuntimeError(f"CUDA/cuBLAS status {status}")

    ok(bl.cublasCreate_v2(C.byref(handle)))
    buffers = [C.c_void_p() for _ in range(3)]
    for buf in buffers:
        ok(rt.cudaMalloc(C.byref(buf), C.c_size_t(size)))
        ok(rt.cudaMemset(buf, 0x3C, C.c_size_t(size)))
    one, zero = C.c_float(1), C.c_float(0)
    a, b, c = buffers
    while True:
        for _ in range(16):
            ok(
                bl.cublasSgemm_v2(
                    handle, 0, 0, n, n, n, C.byref(one), a, n, b, n, C.byref(zero), c, n
                )
            )
        ok(rt.cudaDeviceSynchronize())


def cpu_load(cpu):
    os.sched_setaffinity(0, {cpu})
    os.nice(19)
    while True:
        hashlib.pbkdf2_hmac("sha256", b"LAB-32", b"thermal", 200000)


def read(path):
    return Path(path).read_text().strip()


def sensors():
    result = {}
    alarms = []
    for directory in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        chip = read(directory / "name")
        for source in directory.glob("temp*_input"):
            stem = source.name.split("_")[0]
            label = directory / (stem + "_label")
            name = read(label) if label.exists() else stem
            key = f"{directory.resolve().parent.name}/{chip}/{name}"
            if key in result:
                key += "/" + directory.name
            value = int(read(source)) / 1000
            if value < -5 or value > 150:
                raise ValueError(f"invalid sensor {key}: {value}")
            result[key] = value
            for suffix in ("crit", "emergency"):
                limit = directory / (stem + "_" + suffix)
                if limit.exists():
                    threshold = int(read(limit)) / 1000
                    if 0 < threshold <= 150 and value >= threshold:
                        alarms.append(f"{key} crossed hardware {suffix} {threshold} C")
            for suffix in ("crit_alarm", "emergency_alarm"):
                alarm = directory / (stem + "_" + suffix)
                if alarm.exists() and int(read(alarm)):
                    alarms.append(f"{key} asserted {suffix}")
    return result, alarms


def cpu_ticks():
    return [
        tuple(map(int, line.split()[1:9]))
        for line in Path("/proc/stat").read_text().splitlines()
        if line.startswith("cpu") and line[3:4].isdigit()
    ]


def device_sample(eva, temps):
    if eva:
        paths = glob.glob("/sys/class/drm/card*/device/gpu_busy_percent")
        if len(paths) != 1:
            raise ValueError("expected exactly one AMD GPU utilization counter")
        return int(read(paths[0]))
    fields = "utilization.gpu,temperature.gpu,clocks_event_reasons.hw_thermal_slowdown,clocks_event_reasons.sw_thermal_slowdown"
    row = (
        sp.check_output(
            ["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits"],
            text=True,
            timeout=4,
        )
        .strip()
        .split(", ")
    )
    util, temp, hw, sw = row
    if (hw, sw) != ("Not Active", "Not Active"):
        raise RuntimeError(f"GPU thermal slowdown flags {hw}, {sw}")
    temps["GB10/nvidia/GPU"] = float(temp)
    return int(util)


def supervise():
    config = json.loads(sys.argv[1])
    node = os.uname().nodename.split(".")[0]
    if node != config["node"]:
        raise ValueError("SSH host mismatch: " + node)
    eva = node.startswith("eva-")
    cpus = sorted(os.sched_getaffinity(0))
    previous = cpu_ticks()
    previous_time = time.monotonic()
    disks = config["disks"]

    def sectors():
        return {d: int(read(f"/sys/block/{d}/stat").split()[2]) for d in disks}

    last_read = sectors()
    workers = []
    gpu = None

    # Children run separate process groups so stress-ng grandchildren are stopped too.
    def launch(args):
        parent = os.getpid()

        def guard_child():
            if C.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
                os._exit(1)
            signal.alarm(95 * 60)

        return sp.Popen(
            args,
            stdin=sp.DEVNULL,
            stdout=sp.DEVNULL,
            start_new_session=True,
            preexec_fn=guard_child,
        )

    try:
        while select.select([sys.stdin], [], [], 25)[0]:
            line = sys.stdin.readline()
            if not line:
                break
            command = json.loads(line)
            if command.get("stop"):
                break
            if any(p.poll() is not None for p in workers) or (
                gpu and gpu.poll() is not None
            ):
                raise RuntimeError("load worker exited")
            count = command["cpu"]
            if not 0 <= count <= len(cpus):
                raise ValueError("requested CPU count exceeds affinity")
            if not gpu and command["gpu"]:
                if eva:
                    gpu = launch([sys.executable, "-c", os.environ["LAB32_AMD"]])
                else:
                    gpu = launch([sys.executable, "-c", CUDA_SOURCE])
            while len(workers) < count:
                workers.append(
                    launch([sys.executable, "-c", CPU_SOURCE, str(cpus[len(workers)])])
                )
            temps, trips = sensors()
            util = device_sample(eva, temps)
            required = (
                ("k10temp", "amdgpu", "nvme") if eva else ("acpitz", "nvidia", "nvme")
            )
            for group in required:
                if not any(group in key for key in temps):
                    raise RuntimeError("missing sensor group " + group)
            for dev in disks:
                if dev.rsplit("n", 1)[0] + "/nvme/Composite" not in temps:
                    raise RuntimeError("missing composite SSD sensor for " + dev)
            for key, value in temps.items():
                chip = key.split("/")[1]
                kind = (
                    "cpu"
                    if chip == "k10temp" or chip.startswith("acpitz")
                    else (
                        "gpu"
                        if chip in ("nvidia", "amdgpu")
                        else (
                            "ssd"
                            if chip == "nvme" and key.endswith("/Composite")
                            else "other"
                        )
                    )
                )
                if value >= config["limits"][kind]:
                    trips.append(f"{key} {value} C reached {config['limits'][kind]} C")
            ticks, now, current = cpu_ticks(), time.monotonic(), sectors()
            busy = []
            for i in cpus:
                diff = [b - a for a, b in zip(previous[i], ticks[i])]
                busy.append(
                    100 * (1 - (diff[3] + diff[4]) / sum(diff)) if sum(diff) else 0
                )
            rates = {
                d: (current[d] - last_read[d]) * 512 / (now - previous_time) / 1048576
                for d in disks
            }
            freq = [
                int(read(f)) / 1000
                for f in glob.glob(
                    "/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq"
                )
            ]
            print(
                json.dumps(
                    dict(
                        cpu_mhz=freq,
                        node=node,
                        cores=len(cpus),
                        cpu=busy,
                        gpu=util,
                        temps=temps,
                        disk_mib_s=rates,
                        trips=trips,
                    )
                ),
                flush=True,
            )
            if trips and not config.get("observe_only"):
                break
            previous, previous_time, last_read = ticks, now, current
    finally:
        processes = workers + ([gpu] if gpu else [])
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for p in processes:
                try:
                    os.killpg(p.pid, sig)
                except ProcessLookupError:
                    pass
            if processes and sig == signal.SIGTERM:
                time.sleep(1)
        for p in processes:
            p.wait()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    # This file also travels over SSH as source; child modes do not require an installed file.
    # Source strings are supplied by the coordinator (inspect cannot recover python -c source).
    CPU_SOURCE = os.environ["LAB32_CPU"]
    CUDA_SOURCE = os.environ["LAB32_CUDA"]
    supervise()
