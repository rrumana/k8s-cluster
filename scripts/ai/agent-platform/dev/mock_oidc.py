#!/usr/bin/env python3
"""Loopback HTTPS discovery/JWKS fixture; no tokens or external provider calls.

Scoped mock investigators never use MCP, so the empty key set is deliberate:
startup uses the real TLS/discovery path, while tool invocation fails closed.
"""
import argparse
import json
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self):
        issuer = f'https://127.0.0.1:{self.server.server_port}'
        if self.path == '/.well-known/openid-configuration':
            body = {'issuer':issuer, 'jwks_uri':issuer+'/jwks'}
        elif self.path == '/jwks': body = {'keys':[]}
        else:
            self.send_response(404); self.end_headers(); return
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,required=True)
    parser.add_argument('--cert',required=True)
    parser.add_argument('--key',required=True)
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert,args.key)
    server.socket = context.wrap_socket(server.socket,server_side=True)
    server.serve_forever()
