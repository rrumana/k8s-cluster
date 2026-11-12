"""Wait for the real Jellyfin API rather than its temporary startup listener."""
import json
import urllib.request
import urllib.error

try:
    with urllib.request.urlopen('http://127.0.0.1:8096/System/Info/Public', timeout=3) as response:
        info = json.load(response)
except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
    raise SystemExit(1)
if not info.get('Version'):
    raise SystemExit(1)
