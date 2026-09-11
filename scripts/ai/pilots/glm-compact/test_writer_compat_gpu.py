"""GPU gate: byte-exact legacy output, scatter/padding and repeated graph replay."""
import json
import torch
from vllm import _custom_ops as ops
from glm_fp8_writer_compat import write_legacy_compact


def main():
    torch.manual_seed(5312)
    records = []
    for rows in (3, 5, 8, 128):
        source = torch.randn(rows, 512, device="cuda", dtype=torch.bfloat16)
        source[0].zero_()
        slots = torch.randperm(256, device="cuda")[:rows].to(torch.int64)
        slots[-1] = -1
        compact = torch.zeros((4, 64, 528), dtype=torch.uint8, device="cuda")
        padded = torch.zeros((4, 64, 656), dtype=torch.uint8, device="cuda")
        def reference():
            padded.zero_()
            ops.concat_and_cache_mla(source, torch.zeros((rows,64), device="cuda", dtype=source.dtype),
                                     padded, slots, "fp8_ds_mla", torch.ones(1, device="cuda"))
        # Compile outside capture, then exercise the same custom-op path used
        # by the serving backend. Neither method accesses real serving caches.
        write_legacy_compact(source, compact, slots)
        torch.cuda.synchronize()
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph):
            write_legacy_compact(source, compact, slots)
        for repeat in range(3):
            source.normal_(mean=0, std=0.5 + repeat)
            source[0].zero_()
            compact.zero_()
            graph.replay()
            reference()
            torch.cuda.synchronize()
            exact = torch.equal(compact, padded[..., :528])
            records.append({"rows": rows, "repeat": repeat, "exact": exact})
            if not exact:
                raise AssertionError(f"Legacy compact mismatch: rows={rows}, repeat={repeat}")
    print(json.dumps({"pass": True, "checks": records}))


if __name__ == "__main__":
    main()
