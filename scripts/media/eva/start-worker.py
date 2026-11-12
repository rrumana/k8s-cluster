"""Start a rootless, FFmpeg-only SSH endpoint with GitOps-generated identities."""
import os
from pathlib import Path

state = Path('/tmp/eva-ssh')
state.mkdir(mode=0o700, exist_ok=True)
for source, target in [('host-key/privateKey', 'host_key'), ('client-key/publicKey', 'authorized_keys')]:
    dest = state / target
    dest.write_bytes((Path('/credentials') / source).read_bytes())
    dest.chmod(0o600)
config = state / 'sshd_config'
config.write_text('''Port 2222
ListenAddress 0.0.0.0
HostKey /tmp/eva-ssh/host_key
PidFile /tmp/eva-ssh/sshd.pid
AuthorizedKeysFile /tmp/eva-ssh/authorized_keys
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitRootLogin no
AllowUsers abc
AllowTcpForwarding no
AllowAgentForwarding no
PermitTunnel no
X11Forwarding no
PermitTTY no
PermitUserEnvironment no
StrictModes yes
ClientAliveInterval 5
ClientAliveCountMax 2
ForceCommand exec /opt/eva/bin/python3 /opt/eva/worker.py
LogLevel INFO
''')
os.execv('/opt/eva/bin/sshd', ['/opt/eva/bin/sshd', '-D', '-e', '-f', str(config)])
