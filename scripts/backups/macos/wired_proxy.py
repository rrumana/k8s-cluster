"""Loopback CONNECT relay bound to Ethernet; TLS remains end-to-end to RGW."""
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import sys

HOST = 's3.rcrumana.xyz'

def connect_wired(address):
    remote = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == 'darwin':
            # macOS routes by destination even after binding a local address.
            # IP_BOUND_IF pins the outgoing packets to the Ethernet interface.
            remote.setsockopt(socket.IPPROTO_IP, 25, socket.if_nametoindex('en7'))
        remote.settimeout(15)
        remote.bind((address, 0))
        remote.connect((HOST, 443))
        return remote
    except BaseException:
        remote.close()
        raise

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            request = self.rfile.readline(8192).decode('ascii').strip().split()
            if len(request) != 3 or request[0] != 'CONNECT' or request[1] != HOST + ':443':
                self.connection.sendall(b'HTTP/1.1 403 Forbidden\r\n\r\n')
                return
            for _ in range(100):
                line = self.rfile.readline(8192)
                if line in (b'\r\n', b'\n', b''):
                    break
            else:
                return
            with connect_wired(self.server.outgoing_ip) as remote:
                remote.settimeout(None)
                self.connection.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
                sockets = [self.connection, remote]
                while True:
                    ready, _, _ = select.select(sockets, [], [], 120)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(256 * 1024)
                        if not data:
                            return
                        target = remote if source is self.connection else self.connection
                        target.sendall(data)
        except (OSError, ValueError, UnicodeError):
            return

if __name__ == '__main__':
    os.umask(0o077)
    outgoing = sys.argv[1]
    state_path = Path(sys.argv[2])
    with Server(('127.0.0.1', 0), Handler) as server:
        server.outgoing_ip = outgoing
        state = {'pid': os.getpid(), 'port': server.server_address[1],
                 'proxy_url': f'http://127.0.0.1:{server.server_address[1]}',
                 'destination': HOST + ':443', 'outgoing_address': outgoing}
        state_path.write_text(json.dumps(state, indent=2) + '\n')
        print(json.dumps(state), flush=True)
        server.serve_forever(poll_interval=0.5)
