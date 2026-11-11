"""Verify the privileged bootstrap's create-only behavior without a Vault connection."""
import contextlib
import importlib.util
import io
from pathlib import Path
from unittest.mock import Mock

path = Path(__file__).resolve().parents[3] / 'cluster/apps/ai/kagent/secret-bootstrap/provision.py'
spec = importlib.util.spec_from_file_location('provision', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sentinel = 'synthetic-private-value-that-must-not-be-logged'
module.call = Mock(side_effect=[None, {}, {'data': {'data': {'password': sentinel}}}])
output = io.StringIO()
with contextlib.redirect_stdout(output):
    value = module.record('kagent-model', ['password'], lambda: {'password': sentinel})
assert value['password'] == sentinel
assert module.call.call_args_list[1].args == ('POST', '/v1/kv/data/apps/ai/kagent-model', {'options': {'cas': 0}, 'data': {'password': sentinel}})
assert sentinel not in output.getvalue()
module.call = Mock(return_value={'data': {'data': {'password': sentinel}}})
factory = Mock(side_effect=AssertionError('Existing credentials must not be regenerated'))
with contextlib.redirect_stdout(output):
    module.record('kagent-model', ['password'], factory)
assert module.call.call_count == 1 and not factory.called
module.call = Mock(return_value={'data': {'data': {}}})
try:
    module.record('kagent-model', ['password'], factory)
except RuntimeError:
    pass
else:
    raise AssertionError('Incomplete existing credentials accepted')
assert module.call.call_count == 1 and not factory.called
print('Create-only CAS, preservation, incomplete-input rejection and secret-safe logs passed')

for number in range(3):
    value = f'https://vault-app-replicated-{number}.vault-app-replicated-internal.security.svc.cluster.local:8443'
    assert module.validated_leader(value) == value
for value in ['http://vault-active.security.svc:8200',
              'https://untrusted.example:8443',
              'https://vault-app-replicated-0.vault-app-replicated-internal.security.svc.cluster.local:8200',
              'https://user@vault-app-replicated-0.vault-app-replicated-internal.security.svc.cluster.local:8443',
              'https://vault-app-replicated-0.vault-app-replicated-internal.security.svc.cluster.local:8443/unexpected']:
    try:
        module.validated_leader(value)
    except RuntimeError:
        pass
    else:
        raise AssertionError('Unexpected leader accepted: ' + value)
print('Verified HTTPS leader allowlist rejects plaintext, external destinations and malformed addresses')
