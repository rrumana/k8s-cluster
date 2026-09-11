"""Legacy vLLM FP8 rounding with compact 528-byte NoPE cache residency.

Use the existing CUDA writer in a small per-call 656-byte scratch record, then
copy only its latent/scales into the persistent compact cache. No target weights,
attention reader, or logical-cache allocation changes. Negative slots are padding.
"""
import torch
import triton
import triton.language as tl
from vllm import _custom_ops as ops

print("[glm53-cache-writer] legacy CUDA rounding into compact 528-byte records", flush=True)


@triton.jit
def _copy_records(source, destination, slots, capacity: tl.constexpr):
    row = tl.program_id(0)
    slot = tl.load(slots + row)
    columns = tl.arange(0, 1024)
    valid = (slot >= 0) & (slot < capacity) & (columns < 528)
    values = tl.load(source + row * 656 + columns, mask=valid, other=0)
    tl.store(destination + slot * 528 + columns, values, mask=valid)


@torch.library.custom_op("glm_compat::write_fp8_compact", mutates_args=("cache",))
def write_legacy_compact(source: torch.Tensor, cache: torch.Tensor, slots: torch.Tensor) -> None:
    rows = slots.numel()
    if rows == 0:
        return
    if source.ndim != 2 or source.shape[1] != 512 or source.shape[0] < rows:
        raise ValueError("Require [tokens,512] latent input")
    if source.dtype not in (torch.bfloat16, torch.float16):
        raise ValueError("Require BF16/FP16 source")
    if cache.dtype != torch.uint8 or cache.ndim != 3 or cache.shape[-1] != 528 or not cache.is_contiguous():
        raise ValueError("Require contiguous uint8 [blocks,page,528] cache")
    if slots.ndim != 1 or slots.dtype != torch.int64:
        raise ValueError("Require flat int64 slots")
    scratch = torch.empty(((rows + 63) // 64, 64, 656), dtype=torch.uint8, device=source.device)
    scratch_slots = torch.where(slots >= 0, torch.arange(rows, dtype=torch.int64, device=source.device), -1)
    ops.concat_and_cache_mla(
        source[:rows], torch.zeros((rows, 64), dtype=source.dtype, device=source.device),
        scratch, scratch_slots, "fp8_ds_mla",
        torch.ones(1, dtype=torch.float32, device=source.device),
    )
    _copy_records[(rows,)](scratch, cache, slots, capacity=cache.shape[0] * cache.shape[1], num_warps=4)


@write_legacy_compact.register_fake
def _fake(source: torch.Tensor, cache: torch.Tensor, slots: torch.Tensor) -> None:
    return None
