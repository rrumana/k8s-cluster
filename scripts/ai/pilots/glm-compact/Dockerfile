# Context is the pinned coolbho3k recipe checkout, not this repository.
ARG BASE=glm53-compact-base:ab1102a
FROM ${BASE}
COPY docker/glm_decode_first_scheduler.py /usr/local/lib/python3.12/dist-packages/glm_decode_first_scheduler.py
COPY scheduler_profiles/adaptive.json /opt/glm53/adaptive-scheduler.json
COPY chat_template_mm.jinja /opt/glm53/chat_template.jinja
# Kubernetes bypasses the upstream entrypoint. Bake source patches; their
# runtime behavior remains selected by the declarative environment.
RUN GLM53_SPINWAIT_MS=16 python3 /opt/glm53/patch_spinwait.py \
    && python3 /opt/glm53/patch_adaptive_k.py \
    && GLM53_DENSE_FP8=dense,kda python3 /opt/glm53/patch_dense_fp8.py \
    && python3 -m py_compile /usr/local/lib/python3.12/dist-packages/glm_decode_first_scheduler.py
# Never log the API credential resolved from VLLM_API_KEY.
RUN python3 - <<'PY'
from pathlib import Path
root = Path('/usr/local/lib/python3.12/dist-packages/vllm')
paths = [root / 'entrypoints/serve/utils/api_utils.py', root / 'entrypoints/utils.py']
anchor = '    non_default_args = get_non_default_args(args)\n    logger.info("non-default args: %s", non_default_args)'
replacement = '    non_default_args = get_non_default_args(args)\n    if non_default_args.get("api_key"):\n        non_default_args["api_key"] = "<redacted>"\n    logger.info("non-default args: %s", non_default_args)'
matches = [p for p in paths if p.is_file() and anchor in p.read_text()]
assert len(matches) == 1, 'API logging source lock mismatch'
p = matches[0]
s = p.read_text()
assert s.count(anchor) == 1
p.write_text(s.replace(anchor, replacement))
compile(p.read_text(), str(p), 'exec')
PY
# Preserve a diagnostic route to the original recurrent-state precision.
# Default stays identical to the community compact image; each rank must select
# the same dtype declaratively. This does not change attention KV precision.
RUN python3 - <<'PY'
from pathlib import Path
p = Path('/usr/local/lib/python3.12/dist-packages/vllm/model_executor/layers/mamba/mamba_utils.py')
s = p.read_text()
old = '        return (state_dtype, torch.float16)\n'
new = '''        import os
        state_precision = os.environ.get("GLM53_KDA_STATE_DTYPE", "float16")
        if state_precision not in ("float16", "float32"):
            raise ValueError("GLM53_KDA_STATE_DTYPE must be float16 or float32")
        return (state_dtype, getattr(torch, state_precision))
'''
assert s.count(old) == 1, 'KDA dtype source lock mismatch'
p.write_text(s.replace(old, new))
compile(p.read_text(), str(p), 'exec')
PY
RUN python3 - <<'PY'
import os
import torch
from vllm.model_executor.layers.mamba.mamba_utils import MambaStateDtypeCalculator
for name in ('float16', 'float32'):
    os.environ['GLM53_KDA_STATE_DTYPE'] = name
    assert MambaStateDtypeCalculator.kda_state_dtype(torch.bfloat16, 'auto') == (torch.bfloat16, getattr(torch, name))
os.environ['GLM53_KDA_STATE_DTYPE'] = 'invalid'
try:
    MambaStateDtypeCalculator.kda_state_dtype(torch.bfloat16, 'auto')
except ValueError:
    pass
else:
    raise AssertionError('Invalid KDA dtype accepted')
print('KDA state precision selector passed')
PY
LABEL org.opencontainers.image.source="https://github.com/coolbho3k/GLM-5.3-Flash-NVFP4-DFlash2-2x-DGX-Spark" \
      org.opencontainers.image.revision="ab1102a8fd2c8a7102bdbfcda0f1402e37504073"
