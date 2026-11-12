"""Run inside the private validation Pod as abc; use only disposable test media."""
import concurrent.futures
from fractions import Fraction
import json
import os
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import time
import uuid

FFMPEG = '/opt/eva/bin/ffmpeg'
FFPROBE = '/opt/eva/bin/ffprobe'
RAW = '/usr/lib/jellyfin-ffmpeg/ffmpeg'
FILTER = ('scale_vaapi=w=1920:h=1080:format=p010,hwdownload,format=p010le,'
          'setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc,'
          'tonemapx=tonemap=bt2390:format=nv12,hwupload')
SOURCE = os.environ.get('EVA_VALIDATION_SOURCE', '/test-media/eva-capacity-hdr.mkv')


def run(args, timeout=180):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr[-4000:])
    return result


def command(directory, seconds=60, extra=None):
    directory.mkdir(parents=True, exist_ok=True)
    return [FFMPEG, '-hide_banner', '-nostdin', '-loglevel', 'warning',
            '-stats_period', '5', '-progress', 'pipe:1', '-threads', '2', '-filter_threads', '2',
            '-init_hw_device', 'vaapi=va:/dev/dri/renderD128', '-filter_hw_device', 'va',
            '-hwaccel', 'vaapi', '-hwaccel_output_format', 'vaapi',
            *(extra or []), '-stream_loop', '-1', '-i', SOURCE, '-t', str(seconds),
            '-vf', FILTER, '-c:v', 'h264_vaapi', '-b:v', '12M', '-maxrate', '20M',
            '-bufsize', '24M', '-g', '96', '-force_key_frames', 'expr:gte(t,n_forced*4)',
            '-c:a', 'aac', '-ac', '2', '-b:a', '192k', '-f', 'hls', '-hls_time', '4',
            '-hls_list_size', '0', '-hls_segment_filename', str(directory / 'segment-%03d.ts'),
            str(directory / 'index.m3u8')]


def active():
    with sqlite3.connect('/run/rffmpeg/rffmpeg.db') as db:
        return db.execute('SELECT h.hostname, COUNT(*) FROM processes p JOIN hosts h ON h.id=p.host_id '
                          'WHERE p.cmd LIKE "ffmpeg % -i %" GROUP BY h.hostname').fetchall()


def validate_controls(root):
    result = {}
    for name, sig in [('cancel', signal.SIGTERM), ('killed-wrapper', signal.SIGKILL)]:
        process = subprocess.Popen(command(root / name, 300, ['-re']), stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(4)
            process.send_signal(sig)
            result[name + '_returncode'] = process.wait(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdin.close()
        time.sleep(2)
        run([FFPROBE, '-v', 'error', '-show_entries', 'format=duration', '-i', SOURCE])
        assert not active()
    return result


def main():
    if os.getuid() != 1000:
        raise RuntimeError('Run as the Jellyfin service user (abc)')
    os.environ['RFFMPEG_CONFIG'] = '/transport/rffmpeg.yml'
    fixture = Path('/cache/validation-media/eva-capacity-hdr.mkv')
    if not fixture.exists():
        run([FFMPEG, '-hide_banner', '-nostdin', '-loglevel', 'warning',
             '-init_hw_device', 'vaapi=va:/dev/dri/renderD128', '-filter_hw_device', 'va',
             '-f', 'lavfi', '-i', 'testsrc2=size=3840x2160:rate=24',
             '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '60',
             '-vf', 'format=p010le,hwupload', '-c:v', 'hevc_vaapi', '-profile:v', 'main10',
             '-b:v', '94M', '-maxrate', '94M', '-bufsize', '188M',
             '-bsf:v', 'hevc_metadata=colour_primaries=9:transfer_characteristics=16:matrix_coefficients=9',
             '-color_primaries', 'bt2020', '-color_trc', 'smpte2084', '-colorspace', 'bt2020nc',
             '-c:a', 'aac', '-ac', '2', str(fixture)], timeout=300)
    root = Path('/cache/validation') / uuid.uuid4().hex[:12]
    root.mkdir(parents=True)
    result = {'directory': str(root), 'source': json.loads(run([FFPROBE, '-v', 'error',
              '-show_format', '-show_streams', '-of', 'json', '-i', SOURCE]).stdout)}
    source_video = next(s for s in result['source']['streams'] if s['codec_type'] == 'video')
    source_fps = float(Fraction(source_video['avg_frame_rate']))
    if os.environ.get('EVA_VALIDATION_CONTROLS_ONLY') == 'true':
        result.update(validate_controls(root))
        result['result'] = 'passed'
        print(json.dumps({k:v for k,v in result.items() if k != 'source'}, indent=2))
        return
    jobs = []
    started = time.monotonic()
    try:
        for i in range(8):
            folder = root / f'stream-{i}'
            log = (root / f'stream-{i}.log').open('w')
            process = subprocess.Popen(command(folder), stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT)
            jobs.append((process, log, folder))
        time.sleep(5)
        result['active_at_five_seconds'] = active()
        assert sorted(n for _, n in result['active_at_five_seconds']) == [2, 2, 2, 2], result
        for process, log, _ in jobs:
            assert process.wait(timeout=180) == 0
            log.close()
        result['wall_seconds'] = time.monotonic() - started
        result['streams'] = []
        for i, (_, _, folder) in enumerate(jobs):
            progress = dict(line.split('=', 1) for line in (root / f'stream-{i}.log').read_text().splitlines() if '=' in line)
            probe = json.loads(run([FFPROBE, '-v', 'error', '-show_streams', '-show_format',
                                   '-of', 'json', str(folder / 'index.m3u8')]).stdout)
            video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
            assert (video['codec_name'], video['width'], video['height']) == ('h264', 1920, 1080)
            assert float(probe['format']['duration']) >= 59
            assert int(progress['frame']) >= int(60 * source_fps) - 1
            assert float(progress['fps']) >= source_fps
            result['streams'].append({'fps': progress['fps'], 'frames': progress['frame'],
                                      'duration': probe['format']['duration']})
        seek = root / 'seek'
        run(command(seek, 8, ['-ss', '20']))
        run([FFMPEG, '-v', 'error', '-i', str(seek / 'index.m3u8'), '-t', '2', '-f', 'null', '-'])
        result['seek_and_decode'] = 'passed'
        result.update(validate_controls(root))
        result['result'] = 'passed'
    finally:
        for process, log, _ in jobs:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            log.close()
        Path('/run/rffmpeg/transport-validation.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
