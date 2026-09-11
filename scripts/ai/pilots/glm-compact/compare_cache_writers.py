"""Small GPU diagnostic: native 528-byte versus legacy 656-byte FP8 writer.

Does not load weights or change serving state. Both writers receive identical
BF16 inputs. Compare actual quantized bytes/scales, not just the compact
writer against a reference with the same assumed quantization formula.
"""
import json
import torch
from vllm import _custom_ops as ops
from b12x.attention._shared.mla.fp8_zero_rope import concat_and_cache_fp8_mla_zero_rope


def decoded(cache):
    values = cache[..., :512].contiguous().view(torch.float8_e4m3fn).float()
    scales = cache[..., 512:528].contiguous().view(torch.float32)
    return (values.reshape(-1, 4, 128) * scales.reshape(-1, 4, 1)).reshape(-1, 512), scales


def main():
    torch.manual_seed(5311)
    rows, page = 128, 64
    results = []
    for amplitude in (0.001, 0.5, 2.0, 8.0):
        source = (torch.randn(rows, 512, device="cuda") * amplitude).to(torch.bfloat16)
        source[0].zero_()
        slots = torch.arange(rows, device="cuda", dtype=torch.int64)
        compact = torch.zeros((rows // page, page, 528), dtype=torch.uint8, device="cuda")
        padded = torch.zeros((rows // page, page, 656), dtype=torch.uint8, device="cuda")
        concat_and_cache_fp8_mla_zero_rope(source, compact, slots)
        ops.concat_and_cache_mla(
            source, torch.zeros((rows, 64), device="cuda", dtype=torch.bfloat16),
            padded, slots, "fp8_ds_mla", torch.ones(1, device="cuda", dtype=torch.float32),
        )
        torch.cuda.synchronize()
        c, cs = decoded(compact)
        p, ps = decoded(padded)
        src = source.float()
        results.append({
            "amplitude": amplitude,
            "quantized_bytes_equal": torch.equal(compact[..., :512], padded[..., :512]),
            "quantized_bytes_differ": int((compact[..., :512] != padded[..., :512]).sum()),
            "scales_equal": torch.equal(cs, ps),
            "scale_max_abs_difference": float((cs - ps).abs().max()),
            "nonzero_row_scale_max_abs_difference": float((cs.reshape(rows, 4)[1:] - ps.reshape(rows, 4)[1:]).abs().max()),
            "zero_row_scales": {"compact": cs.reshape(rows, 4)[0].tolist(), "padded": ps.reshape(rows, 4)[0].tolist()},
            "decoded_max_abs_difference": float((c - p).abs().max()),
            "compact_rmse_to_input": float((c - src).square().mean().sqrt()),
            "padded_rmse_to_input": float((p - src).square().mean().sqrt()),
            "all_finite": bool(torch.isfinite(c).all() and torch.isfinite(p).all()),
            "padded_rope_all_zero": bool((padded[..., 528:] == 0).all()),
        })
    print(json.dumps({"seed": 5311, "rows": rows, "page": page, "results": results}))
    if not all(r["all_finite"] and r["padded_rope_all_zero"] for r in results):
        raise RuntimeError("Invalid numerical output")


if __name__ == "__main__":
    main()
