"""One-shot CAS-protected replacement of the dedicated kagent model key only."""
import os
import json
from pathlib import Path
import secrets
import urllib.parse
import urllib.request

BASE=os.environ.get('VAULT_ADDR', 'https://vault-active.security.svc:8200')
TOKEN=Path('/bootstrap-auth/token').read_text().strip()
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}))
ROTATION='20261111-embedding-startup-log-repair'

def call(method,path,data=None):
    request=urllib.request.Request(BASE+path,method=method,data=None if data is None else json.dumps(data).encode(),headers={'X-Vault-Token':TOKEN,'Content-Type':'application/json'})
    with OPENER.open(request,timeout=20) as r:return json.load(r) if r.status!=204 else {}

leader=call('GET','/v1/sys/leader')['leader_address']
u=urllib.parse.urlsplit(leader)
hosts={f'vault-app-replicated-{n}.vault-app-replicated-internal.security.svc.cluster.local' for n in range(3)}
if (u.scheme!='https' or u.port!=8443 or u.hostname not in hosts
        or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment):
    raise RuntimeError('Unexpected Vault leader address')
BASE=leader.rstrip('/')
path='/v1/kv/data/apps/ai/kagent-model'
current=call('GET',path)['data']
if current['data'].get('rotation-id')==ROTATION:
    print('Already rotated; no change')
else:
    if current['metadata']['version']!=1:
        raise RuntimeError('Unexpected key version; refusing to overwrite')
    value={**current['data'],'api-key':secrets.token_urlsafe(48),'rotation-id':ROTATION}
    call('POST',path,{'options':{'cas':1},'data':value})
    check=call('GET',path)['data']
    if check['data']!=value or check['metadata']['version']!=2:raise RuntimeError('Rotation verification failed')
    print('Dedicated kagent model key rotated to version2; no key material logged')
