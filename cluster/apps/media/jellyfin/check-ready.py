"""Initialize the shared transcode marker after Jellyfin's startup cleanup."""
import json
from pathlib import Path
import time
import urllib.request
import urllib.error

try:
    with urllib.request.urlopen('http://127.0.0.1:8096/System/Info/Public', timeout=3) as response:
        info = json.load(response)
except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
    raise SystemExit(1)
if not info.get('Version'):
    raise SystemExit(1)
identity = None
for process in Path('/proc').iterdir():
    if not process.name.isdigit():
        continue
    try:
        argv = (process / 'cmdline').read_bytes().split(b'\0')
        if argv[0] == b'/usr/bin/jellyfin':
            identity = [int(process.name), (process / 'stat').read_text().split()[21]]
            break
    except OSError:
        continue
if identity is None:
    raise SystemExit(1)
state = Path('/run/rffmpeg/api-ready.json')
previous = json.loads(state.read_text()) if state.exists() else {}
if previous.get('identity') != identity:
    state.write_text(json.dumps({'identity': identity, 'since': time.monotonic()}))
    raise SystemExit(1)
if time.monotonic() - previous['since'] < 10:
    raise SystemExit(1)
marker = Path('/cache/transcodes/.jellyfin-transcode')
marker.parent.mkdir(parents=True, exist_ok=True)
marker.touch()
