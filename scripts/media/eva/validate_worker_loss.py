"""Restart one isolated validation worker and verify failure plus a fresh retry."""
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
helpers = (HERE / 'validate_transport.py').read_text().split('\ndef main():', 1)[0]
remote = helpers + '''
os.environ['RFFMPEG_CONFIG'] = '/transport/rffmpeg.yml'
SOURCE = '/test-media/eva-real-hdr.mkv'
root = Path('/cache/validation-worker-loss') / uuid.uuid4().hex[:12]
job = subprocess.Popen(command(root / 'lost', 300, ['-re']), stdin=subprocess.PIPE,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    time.sleep(4)
    rows = active()
    assert len(rows) == 1 and rows[0][1] == 1, rows
    print(json.dumps({'worker': rows[0][0].split('.')[0], 'directory': str(root)}), flush=True)
    code = job.wait(timeout=30)
    assert code != 0, code
    run(command(root / 'retry', 8))
    probe = json.loads(run([FFPROBE, '-v', 'error', '-show_format', '-of', 'json',
                           '-i', str(root / 'retry/index.m3u8')]).stdout)
    assert float(probe['format']['duration']) >= 7.9
    print(json.dumps({'interrupted_returncode': code, 'fresh_retry': 'passed'}), flush=True)
finally:
    if job.poll() is None:
        job.terminate()
        try: job.wait(timeout=10)
        except subprocess.TimeoutExpired:
            job.kill()
            job.wait()
    job.stdin.close()
'''
command = ['kubectl', 'exec', '-i', '-n', 'media', 'deployment/jellyfin-eva-validation',
           '-c', 'jellyfin', '--', 's6-setuidgid', 'abc', '/opt/eva/bin/python3', '-']
client = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
client.stdin.write(remote)
client.stdin.close()
try:
    first = json.loads(client.stdout.readline())
    worker, directory = first['worker'], first['directory']
    if not re.fullmatch(r'jellyfin-ffmpeg-[0-3]', worker) or not re.fullmatch(r'/cache/validation-worker-loss/[a-f0-9]{12}', directory):
        raise RuntimeError('Unexpected validation worker identity')
    # Do not restart a worker that has a different user's/application's job.
    guard = f'''from pathlib import Path
import os, signal
for p in Path('/proc').iterdir():
 if p.name.isdigit():
  try:
   command=(p/'cmdline').read_bytes()
   if command.startswith(b'/usr/lib/jellyfin-ffmpeg/ffmpeg\\0'):
    assert {directory.encode()!r} in command, 'Worker has a non-validation job'
  except OSError: pass
os.kill(1,signal.SIGTERM)
'''
    restart = subprocess.run(['kubectl', 'exec', '-n', 'media', worker, '-c', 'ffmpeg',
                              '--', '/opt/eva/bin/python3', '-c', guard], capture_output=True, text=True)
    rest = client.stdout.read()
    code = client.wait(timeout=45)
    if code:
        raise RuntimeError(f'Worker-loss validation failed: {code}')
    print(json.dumps(first))
    print(rest.strip())
    subprocess.run(['kubectl', 'rollout', 'status', 'statefulset/jellyfin-ffmpeg',
                    '-n', 'media', '--timeout=45s'], check=True)
finally:
    if client.poll() is None:
        client.terminate()
        client.wait(timeout=10)
