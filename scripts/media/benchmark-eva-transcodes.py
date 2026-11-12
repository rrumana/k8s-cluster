#!/usr/bin/env python3
"""Run bounded, disposable FFmpeg probes against an existing node-local sample."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import time
import uuid

IMAGE = "harbor.rcrumana.xyz/mirror/linuxserver/jellyfin@sha256:b7eabe1f098f4e850bfd63d6721369117195410a471db1a41748ab768b81a639"
FFMPEG = "/usr/lib/jellyfin-ffmpeg/ffmpeg"
FILTER = ("scale_vaapi=w=1920:h=1080:format=p010,hwdownload,format=p010le,"
          "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc,"
          "tonemapx=tonemap=bt2390:format=nv12,hwupload")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hosts", nargs="+", required=True)
    parser.add_argument("--source-directory", required=True, help="Existing scratch directory on every target; never use an application config directory")
    parser.add_argument("--source-name", required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--streams", type=int, default=4)
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.streams <= 8 or not 1 <= args.seconds <= 300:
        parser.error("Use 1–8 streams and 1–300 seconds")
    if Path(args.source_name).name != args.source_name or not Path(args.source_directory).is_absolute():
        parser.error("The source needs an absolute directory and a file name")
    args.output_directory.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex[:12]
    jobs, results = [], []
    started = time.monotonic()
    try:
        for i in range(args.streams):
            host = args.hosts[i % len(args.hosts)]
            name = f"media-probe-{run_id}-{i}"
            command = ["sudo", "-n", "ctr", "-n", "k8s.io", "run", "--rm", "--cpus", "2",
                       "--memory-limit", "4294967296", "--user", "1000:303", "--device", "/dev/dri/renderD128",
                       "--env", "HOME=/work", "--env", "XDG_CACHE_HOME=/work/.cache",
                       "--mount", f"type=bind,src={args.source_directory},dst=/work,options=rbind:ro",
                       IMAGE, name, FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "warning",
                       "-stats_period", "5", "-progress", "pipe:1", "-threads", "2", "-filter_threads", "2",
                       "-init_hw_device", "vaapi=va:/dev/dri/renderD128", "-filter_hw_device", "va",
                       "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi",
                       "-stream_loop", "-1", "-i", "/work/" + args.source_name,
                       "-t", str(args.seconds), "-vf", FILTER,
                       "-c:v", "h264_vaapi", "-b:v", "12M", "-maxrate", "20M", "-bufsize", "24M",
                       "-an", "-f", "null", "-"]
            # Keep shader caches ephemeral; inputs stay read-only.
            command[command.index("HOME=/work")] = "HOME=/tmp"
            command[command.index("XDG_CACHE_HOME=/work/.cache")] = "XDG_CACHE_HOME=/tmp/.cache"
            log_path = args.output_directory / f"{run_id}-{i}.log"
            handle = log_path.open("w")
            proc = subprocess.Popen(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                                     f"rcrumana@{host}", shlex.join(command)], stdout=handle, stderr=subprocess.STDOUT)
            jobs.append((proc, handle, host, name, log_path))
        for proc, handle, host, name, log_path in jobs:
            code = proc.wait(timeout=max(90, args.seconds * 6))
            handle.close()
            fields = dict(line.split("=", 1) for line in log_path.read_text().splitlines() if "=" in line)
            results.append({"host": host, "container": name, "exit_code": code, "progress": fields})
    finally:
        for proc, handle, host, name, _ in jobs:
            if proc.poll() is None:
                subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", f"rcrumana@{host}",
                                shlex.join(["sudo", "-n", "ctr", "-n", "k8s.io", "tasks", "kill", "--signal", "SIGKILL", name])],
                               timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                proc.wait(timeout=15)
            handle.close()
    result = {"image": IMAGE, "seconds_per_stream": args.seconds, "wall_seconds": time.monotonic() - started,
              "filter": FILTER, "results": results}
    path = args.output_directory / f"{run_id}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if all(r["exit_code"] == 0 for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
