#!/usr/bin/env python3
"""Start isolated local dependencies and real app binaries for e2e tests."""
import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / 'apps/agent-platform'
CACHE = Path.home() / '.cache/agent-platform'
# Never route fixture traffic through a caller's proxy.
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def ready(url, process, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if process.poll() is not None:
            raise RuntimeError(f'{url} process exited with {process.returncode}')
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if 200 <= response.status < 300: return
        except (OSError, urllib.error.URLError): pass
        time.sleep(.2)
    raise RuntimeError(f'{url} did not become ready')


class Stack:
    def __init__(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix='e2e-', dir=CACHE))
        self.processes = {}
        self.target = Path(os.environ.get('CARGO_TARGET_DIR', str(APP / 'target'))).resolve()
        self.pg_started = False
        self.ports = {}
        for name in ('postgres', 'temporal', 'api', 'research', 'kagent', 'oidc'):
            candidate = port()
            while candidate in self.ports.values(): candidate = port()
            self.ports[name] = candidate
        self.env = {k: v for k, v in os.environ.items() if not (k.startswith(('TEMPORAL_', 'KAGENT_', 'RESEARCH_', 'AGENT_PLATFORM_')) or k.startswith('PG') or k.lower().endswith('_proxy') or k in ('DATABASE_URL', 'BRIDGE_TOKEN', 'OWNER_SUBJECT', 'LISTEN_ADDRESS', 'TEST_MODE'))}
        self.env.update({
            'CARGO_TARGET_DIR': str(self.target),
            'DATABASE_URL': f'postgresql://127.0.0.1:{self.ports["postgres"]}/postgres?sslmode=disable',
            'BRIDGE_TOKEN': secrets.token_hex(32),
            'OWNER_SUBJECT': 'local-e2e-owner',
            'RESEARCH_ACTIVITY_TOKEN': secrets.token_hex(32),
            'TEMPORAL_ADDRESS': f'127.0.0.1:{self.ports["temporal"]}',
            'TEMPORAL_NAMESPACE': 'default',
            'TEMPORAL_CONFIG_FILE': str(self.work / 'temporal.toml'),
            'TEMPORAL_TASK_QUEUE': 'local-e2e-research',
            'RESEARCH_ACTIVITY_URL': f'http://127.0.0.1:{self.ports["research"]}/activities',
            'KAGENT_URL': f'http://127.0.0.1:{self.ports["kagent"]}',
            'KAGENT_TOKEN_PATH': str(self.work / 'kagent-token'),
            'KAGENT_AGENT_NAMESPACE': 'agents',
            'KAGENT_PLAN_AGENT': 'fixture-plan',
            'KAGENT_PLAN_REVIEW_AGENT': 'fixture-plan-review',
            'KAGENT_RESEARCH_AGENT': 'fixture-research',
            'KAGENT_SCOPED_RESEARCH_AGENT': 'fixture-scoped-research',
            'KAGENT_INCREMENTAL_RESEARCH_AGENT': 'fixture-incremental-research',
            'KAGENT_INCREMENTAL_DRAFT_AGENT': 'fixture-incremental-draft',
            'KAGENT_INCREMENTAL_REVIEW_AGENT': 'fixture-incremental-review',
            'KAGENT_INCREMENTAL_EDIT_AGENT': 'fixture-incremental-edit',
            'RETRIEVAL_JWT_ISSUER': f'https://127.0.0.1:{self.ports["oidc"]}',
            'RETRIEVAL_JWT_AUDIENCE': 'local-public-retrieval',
            'RETRIEVAL_CA_PATH': str(self.work / 'ca.crt'),
            'RETRIEVAL_ATESPACE': 'local-fixture',
            'RETRIEVAL_TEST_UPSTREAM_URL': f'http://127.0.0.1:{self.ports["kagent"]}/mcp',
            'KAGENT_DRAFT_AGENT': 'fixture-draft',
            'KAGENT_REVIEW_AGENT': 'fixture-review',
            'TEST_MODE': 'true',
            'RESEARCH_TEST_MODE': 'true',
            'PROACTIVE_TEST_MODE': 'true',
        })
        self.api = f'http://127.0.0.1:{self.ports["api"]}'
        self.mock = f'http://127.0.0.1:{self.ports["kagent"]}'
        (self.work / 'access.json').write_text(__import__('json').dumps({'api_url': self.api, 'owner_subject': self.env['OWNER_SUBJECT'], 'bridge_token': self.env['BRIDGE_TOKEN']}))
        os.chmod(self.work / 'access.json', 0o600)
        (self.work / 'temporal.toml').write_text('')
        (self.work / 'kagent-token').write_text(secrets.token_hex(32) + '\n')
        os.chmod(self.work / 'kagent-token', 0o600)

    def spawn(self, name, args, extra=None):
        env = self.env | (extra or {})
        logfile = open(self.work / f'{name}.log', 'ab', buffering=0)
        try:
            process = subprocess.Popen(args, cwd=APP, env=env, stdout=logfile, stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            logfile.close()
        self.processes[name] = process
        return process

    def start_worker(self):
        self.spawn('worker', [str(self.target / 'debug/agent-workflow')])

    def start_dispatcher(self):
        self.spawn('dispatcher', [str(self.target / 'debug/dispatcher')])

    def stop(self, name):
        process = self.processes.pop(name, None)
        if process is None: return
        if process.poll() is None:
            process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)

    def restart_worker(self):
        self.stop('worker')
        self.start_worker()
        time.sleep(1)
        if self.processes['worker'].poll() is not None: raise RuntimeError('worker did not restart')

    def start(self):
        print('Building real local binaries (first build may take several minutes)…', flush=True)
        subprocess.run(['cargo', 'build', '--locked', '-p', 'agent-api', '-p', 'agent-workflow', '-p', 'agent-research'], cwd=APP, env=self.env, check=True)
        subprocess.run(['initdb', '-D', str(self.work / 'postgres'), '--auth=trust', '--no-locale'], env=self.env, check=True, stdout=subprocess.DEVNULL)
        # Dedicated cluster, socket directory and TCP port; never touch an existing server.
        subprocess.run(['pg_ctl', '-D', str(self.work / 'postgres'), '-l', str(self.work / 'postgres.log'), '-o', f'-h 127.0.0.1 -k {self.work} -p {self.ports["postgres"]}', 'start'], env=self.env, check=True, stdout=subprocess.DEVNULL)
        self.pg_started = True
        subprocess.run([str(self.target / 'debug/agent-api'), 'migrate'], cwd=APP, env=self.env, check=True)
        temporal = self.spawn('temporal', ['temporal', 'server', 'start-dev', '--headless', '--ip', '127.0.0.1', '--port', str(self.ports['temporal']), '--db-filename', str(self.work / 'temporal.sqlite')])
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if temporal.poll() is not None: raise RuntimeError('Temporal exited during startup')
            try:
                result = subprocess.run(['temporal', 'operator', 'namespace', 'describe', '--address', self.env['TEMPORAL_ADDRESS'], '--namespace', 'default'], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                if result.returncode == 0: break
            except subprocess.TimeoutExpired: pass
            time.sleep(.5)
        else: raise RuntimeError('Temporal namespace did not become ready')
        mock = self.spawn('kagent', [sys.executable, str(HERE / 'mock_kagent.py'), '--port', str(self.ports['kagent'])])
        ready(self.mock + '/healthz', mock)
        api = self.spawn('api', [str(self.target / 'debug/agent-api')], {'LISTEN_ADDRESS': f'127.0.0.1:{self.ports["api"]}'})
        ready(self.api + '/readyz', api)
        # Real scoped-retrieval startup uses a dedicated local TLS identity;
        # the mock Kagent never makes MCP requests or accesses external URLs.
        for args in [
            ['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(self.work/'ca.key'),'-out',str(self.work/'ca.crt'),'-subj','/CN=local-e2e-ca','-days','1','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign'],
            ['openssl','req','-newkey','rsa:2048','-nodes','-keyout',str(self.work/'oidc.key'),'-out',str(self.work/'oidc.csr'),'-subj','/CN=localhost'],
        ]: subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=20)
        (self.work/'oidc.ext').write_text('subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n')
        subprocess.run(['openssl','x509','-req','-in',str(self.work/'oidc.csr'),'-CA',str(self.work/'ca.crt'),'-CAkey',str(self.work/'ca.key'),'-CAcreateserial','-out',str(self.work/'oidc.crt'),'-days','1','-extfile',str(self.work/'oidc.ext')],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=20)
        for name in ['ca.key','oidc.key']: os.chmod(self.work/name,0o600)
        oidc = self.spawn('oidc',[sys.executable,str(Path(__file__).with_name('mock_oidc.py')),'--port',str(self.ports['oidc']),'--cert',str(self.work/'oidc.crt'),'--key',str(self.work/'oidc.key')])
        context = ssl.create_default_context(cafile=str(self.work/'ca.crt'))
        oidc_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
        deadline = time.monotonic()+15
        while time.monotonic()<deadline:
            if oidc.poll() is not None: raise RuntimeError('local OIDC fixture exited')
            try:
                with oidc_opener.open(self.env['RETRIEVAL_JWT_ISSUER']+'/.well-known/openid-configuration',timeout=1) as response:
                    if response.status==200: break
            except OSError: pass
            time.sleep(.1)
        else: raise RuntimeError('local OIDC fixture not ready')
        research = self.spawn('research', [str(self.target / 'debug/agent-research')], {'LISTEN_ADDRESS': f'127.0.0.1:{self.ports["research"]}'})
        ready(f'http://127.0.0.1:{self.ports["research"]}/healthz', research)
        self.start_worker()
        self.start_dispatcher()

    def close(self, success):
        for name in reversed(list(self.processes)):
            self.stop(name)
        if self.pg_started:
            subprocess.run(['pg_ctl', '-D', str(self.work / 'postgres'), '-m', 'fast', 'stop'], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if success: shutil.rmtree(self.work)
        else: print(f'Local fixture logs retained at {self.work}', file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--case', choices=['all','planner-retry','scope-audit','scope-lifecycle','incremental','incremental-deadline','planner-normalization'], default='all', help='Run the full suite or a focused case')
    parser.add_argument('--keep', action='store_true', help='keep the isolated stack running after tests until Ctrl-C')
    args = parser.parse_args()
    stack = Stack(); success = False
    try:
        stack.start()
        spec = importlib.util.spec_from_file_location('e2e', APP / 'tests/e2e_local.py')
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        def deadline(_signum, _frame): raise TimeoutError('End-to-end test exceeded 10 minutes')
        previous = signal.signal(signal.SIGALRM, deadline)
        signal.alarm(600)
        try:
            if args.case == 'planner-retry': module.planner_retry_cases(stack)
            elif args.case == 'scope-audit': module.scope_audit_cases(stack)
            elif args.case == 'scope-lifecycle': module.scope_lifecycle_cases(stack)
            elif args.case == 'incremental': module.incremental_case(stack)
            elif args.case == 'incremental-deadline': module.incremental_deadline_case(stack)
            elif args.case == 'planner-normalization': module.planner_normalization_case(stack)
            else: module.run(stack)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        success = True
        print('Local end-to-end tests passed.', flush=True)
        if args.keep:
            print(f'API: {stack.api}; local credentials: {stack.work / "access.json"} (mode 0600). Press Ctrl-C to stop.', flush=True)
            try:
                while True: time.sleep(1)
            except KeyboardInterrupt: pass
    finally:
        stack.close(success)

if __name__ == '__main__': main()
