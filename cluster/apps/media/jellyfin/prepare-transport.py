import os
from pathlib import Path
import subprocess

state = Path('/run/rffmpeg')
state.mkdir(exist_ok=True)
for directory in ['/config/data/data', '/config/data/metadata', '/config/cache', '/config/log']:
    Path(directory).mkdir(parents=True, exist_ok=True)
key = state / 'id_ed25519'
key.write_bytes(Path('/credentials/client/privateKey').read_bytes())
key.chmod(0o600)
host_key = Path('/credentials/host/publicKey').read_text().strip()
hosts = [f'jellyfin-ffmpeg-{i}.jellyfin-ffmpeg.media.svc.cluster.local' for i in range(4)]
(state / 'known_hosts').write_text(''.join(f'[{host}]:2222 {host_key}\n' for host in hosts))
subprocess.run(['/opt/eva/bin/rffmpeg', 'init', '--no-root', '--yes'], check=True)
for host in hosts:
    subprocess.run(['/opt/eva/bin/rffmpeg', 'add', host], check=True)
