"""Execute an SSH FFmpeg request without exposing a shell or Jellyfin database."""
import ctypes
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time

BINARIES = {'/usr/lib/jellyfin-ffmpeg/ffmpeg', '/usr/lib/jellyfin-ffmpeg/ffprobe'}
ATTACHMENTS = Path('/config/data/data/attachments')
CWD_PREFIX = 'eva-attachment-cwd-v1'


def parse_command(command):
    args = shlex.split(command)
    cwd = None
    if args and args[0] == CWD_PREFIX:
        if len(args) < 4:
            raise ValueError('Incomplete attachment request')
        requested = Path(args[1])
        if not requested.is_absolute() or '..' in requested.parts or not requested.is_relative_to(ATTACHMENTS):
            raise ValueError('Attachment working directory must be in the shared attachments tree')
        cwd = requested.resolve(strict=True)
        if not cwd.is_relative_to(ATTACHMENTS.resolve(strict=True)) or not cwd.is_dir():
            raise ValueError('Attachment working directory must resolve inside the shared attachments tree')
        args = args[2:]
        if args[0] != '/usr/lib/jellyfin-ffmpeg/ffmpeg' or not any(a.startswith('-dump_attachment:') for a in args[1:]):
            raise ValueError('A working directory is only supported for attachment extraction')
    if not args or args[0] not in BINARIES:
        raise ValueError('Only the pinned Jellyfin FFmpeg and FFprobe are available')
    return args, cwd


def main():
    try:
        args, cwd = parse_command(os.environ.get('SSH_ORIGINAL_COMMAND', ''))
    except (ValueError, OSError) as exc:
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
    child = subprocess.Popen(args, cwd=cwd, start_new_session=True, preexec_fn=bind_encoder,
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
