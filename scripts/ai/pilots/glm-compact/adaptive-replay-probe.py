#!/usr/bin/env python3
"""GPU probe: compact/native recurrent state across changing verification lengths.

Run only during an isolated diagnostic window, not a timed inference benchmark.
Extends the pinned recipe's fixed-eight-token equivalence test to 8/3/5 queries.
This tests kernels, not the full serving lifecycle or general answer quality.
"""
import json
import os
import torch
from vllm.model_executor.layers.mamba.ops.compact_kda_replay import compact_kda_replay
from vllm.third_party.flash_linear_attention.ops.kda import fused_recurrent_kda

torch.manual_seed(29)
device = "cuda"
heads, width = 4, 128
indices = torch.arange(1, 17, device=device, dtype=torch.int32).reshape(2, 8)
state_name = os.environ.get("PROBE_KDA_STATE_DTYPE", "float16")
state_dtype = {"float16": torch.float16, "float32": torch.float32}[state_name]
initial = torch.randn(17, heads, width, width, device=device, dtype=state_dtype) * 0.1
full, compact = initial.clone(), initial.clone()
prior = torch.ones(2, device=device, dtype=torch.int32)
a_log = torch.randn(1, 1, heads, 1, device=device, dtype=torch.float32) * 0.1
bias = torch.randn(heads * width, device=device, dtype=torch.float32) * 0.1
receipts = []
for step, length in enumerate([8, 3, 5, 8, 3, 5]):
    def rand(*shape):
        return torch.randn(*shape, device=device, dtype=torch.bfloat16) * 0.2
    q, k, v, gate = [rand(1, 2 * length, heads, width) for _ in range(4)]
    beta = rand(1, 2 * length, heads)
    cu = torch.arange(0, 2 * length + 1, length, device=device, dtype=torch.int32)
    common = dict(q=q, k=k, v=v, g=gate, beta=beta, a_log=a_log,
                  g_bias=bias, compute_gate=True, sigmoid_beta=True,
                  lower_bound=-5.0, use_qk_l2norm_in_kernel=True,
                  cu_seqlens=cu, num_accepted_tokens=prior)
    before = compact.clone()
    native_out, _ = fused_recurrent_kda(initial_state=full,
        compact_spec_replay=False, ssm_state_indices=indices, **common)
    compact_out, _ = fused_recurrent_kda(initial_state=compact,
        compact_spec_replay=True, ssm_state_indices=indices[:, :1].contiguous(), **common)
    output_error = (native_out.float() - compact_out.float()).abs().max().item()
    verify_state_error = (before.float() - compact.float()).abs().max().item()
    accepted = torch.tensor([length, 1] if step % 2 == 0 else [2, length],
                            device=device, dtype=torch.int32)
    compact_kda_replay(k=k, v=v, raw_g=gate, raw_beta=beta, A_log=a_log,
        dt_bias=bias, lower_bound=-5.0, state=compact, cu_seqlens=cu,
        state_indices=indices[:, 0].contiguous(), num_accepted_tokens=accepted)
    torch.cuda.synchronize()
    expected = torch.stack([full[indices[i, accepted[i]-1]] for i in range(2)])
    actual = compact[indices[:, 0]]
    replay_error = (expected.float() - actual.float()).abs().max().item()
    receipt = dict(step=step, query_length=length, accepted=accepted.tolist(),
                   output_max_abs=output_error, verification_state_max_abs=verify_state_error,
                   replay_state_max_abs=replay_error)
    print(json.dumps(receipt), flush=True)
    assert output_error == verify_state_error == replay_error == 0.0, receipt
    receipts.append(receipt)
    prior = accepted
print(json.dumps({"pass": True, "state_dtype": state_name, "steps": len(receipts)}), flush=True)
