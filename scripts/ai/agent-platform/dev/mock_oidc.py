#!/usr/bin/env python3
"""Loopback HTTPS discovery/JWKS fixture for synthetic local actor identities."""
import argparse
import base64
import json
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self):
        issuer = f'https://127.0.0.1:{self.server.server_port}'
        if self.path == '/.well-known/openid-configuration':
            body = {'issuer':issuer, 'jwks_uri':issuer+'/jwks'}
        elif self.path == '/jwks': body = {'keys':[self.server.jwk]}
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
    modulus = subprocess.check_output(['openssl','rsa','-in',args.key,'-noout','-modulus'], text=True, stderr=subprocess.DEVNULL).strip().split('=',1)[1]
    number = bytes.fromhex(modulus)
    server.jwk = {'kty':'RSA','alg':'RS256','kid':'local-fixture','use':'sig','n':base64.urlsafe_b64encode(number).rstrip(b'=').decode(),'e':'AQAB'}
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert,args.key)
    server.socket = context.wrap_socket(server.socket,server_side=True)
    server.serve_forever()
