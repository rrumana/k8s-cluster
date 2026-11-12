"""Execute an SSH FFmpeg request without exposing a shell or Jellyfin database."""
import ctypes
import os
import shlex
import signal
import subprocess
import sys
import time

BINARIES = {'/usr/lib/jellyfin-ffmpeg/ffmpeg', '/usr/lib/jellyfin-ffmpeg/ffprobe'}


def parse_command(command):
    args = shlex.split(command)
    if not args or args[0] not in BINARIES:
        raise ValueError('Only the pinned Jellyfin FFmpeg and FFprobe are available')
    return args


def main():
    try:
        args = parse_command(os.environ.get('SSH_ORIGINAL_COMMAND', ''))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 126
    if args[0] == '/usr/lib/jellyfin-ffmpeg/ffmpeg' and '-i' in args:
        if '-filter_threads' not in args:
            args[1:1] = ['-filter_threads', '2']
        if '-filter_complex_threads' not in args:
            args[1:1] = ['-filter_complex_threads', '2']
    child = None

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, stop)
    # SSH session teardown must not leave a detached encoder behind.
    parent = os.getppid()
    if parent == 1:
        return 143
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'PR_SET_PDEATHSIG')
    if os.getppid() != parent:
        return 143
    os.environ.update(TMPDIR='/cache/tmp', XDG_CACHE_HOME='/cache/shaders')
    parent = os.getpid()
    def bind_encoder():
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'PR_SET_PDEATHSIG')
        if os.getppid() != parent:
            os.kill(os.getpid(), signal.SIGKILL)
    capabilities = '-hwaccels' in args
    child = subprocess.Popen(args, start_new_session=True, preexec_fn=bind_encoder,
                             stdout=subprocess.PIPE if capabilities else None,
                             text=capabilities)
    try:
        if capabilities:
            output, _ = child.communicate()
            # Mesa's VAAPI/Vulkan frame import fails on these Evas, and the
            # image has no working OpenCL device. Use Jellyfin's native VAAPI
            # copy-back / SIMD tone-mapping path instead of those pipelines.
            sys.stdout.write('\n'.join(line for line in output.splitlines()
                                       if line.strip() not in {'vulkan', 'opencl'}) + '\n')
            return child.returncode
        return child.wait()
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


if __name__ == '__main__':
    sys.exit(main())
