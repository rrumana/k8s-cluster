"""Offline, fail-closed launcher for the coupled Qwen pilot."""
import ipaddress
import os
from pathlib import Path
import resource


def gid_for(hca: str, address: str) -> str:
    port = Path("/sys/class/infiniband") / hca / "ports/1"
    target = ipaddress.IPv4Address(address)
    for path in sorted((port / "gids").iterdir(), key=lambda p: int(p.name)):
        try:
            kind = (port / "gid_attrs/types" / path.name).read_text().strip()
            gid = ipaddress.IPv6Address(path.read_text().strip())
        except OSError:
            continue
        if kind == "RoCE v2" and gid.ipv4_mapped == target:
            return path.name
    raise RuntimeError(f"no IPv4 RoCE v2 GID for {address} on {hca}")


root = Path(os.environ["MODEL_PATH"])
if (root / ".ready").read_text().strip() != os.environ["MODEL_REVISION"]:
    raise RuntimeError("model readiness revision mismatch")
if not os.environ.get("VLLM_API_KEY"):
    raise RuntimeError("VLLM_API_KEY is required; refusing an unauthenticated LAN listener")
resource.setrlimit(resource.RLIMIT_MEMLOCK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
primary_gid = gid_for(os.environ["NCCL_IB_HCA"], os.environ["VLLM_HOST_IP"])
secondary_gid = gid_for(os.environ["SECONDARY_HCA"], os.environ["SECONDARY_IP"])
if primary_gid != secondary_gid:
    raise RuntimeError("RoCE rails expose different GID indexes")
os.environ["NCCL_IB_HCA"] = f'={os.environ["NCCL_IB_HCA"]},{os.environ["SECONDARY_HCA"]}'
os.environ["NCCL_IB_GID_INDEX"] = primary_gid

args = [
    "vllm", "serve", str(root), "--served-model-name", "qwen3.8-flash-next",
    "--tensor-parallel-size", "2", "--distributed-executor-backend", "mp",
    "--nnodes", "2", "--node-rank", os.environ["NODE_RANK"],
    "--master-addr", "192.168.100.10", "--master-port", "25038",
    "--gpu-memory-utilization", "0.80", "--max-model-len", "262144",
    "--max-num-seqs", "4", "--max-num-batched-tokens", "8192",
    "--kv-cache-dtype", "fp8", "--load-format", "safetensors",
    "--safetensors-load-strategy", "lazy", "--enable-chunked-prefill",
    "--enable-expert-parallel", "--all2all-backend", "allgather_reducescatter",
    "--speculative-config", '{"method":"mtp","num_speculative_tokens":3}',
    "--compilation-config", '{"mode":0,"cudagraph_mode":"FULL_DECODE_ONLY"}',
    "--reasoning-parser", "qwen3", "--enable-auto-tool-choice",
    "--tool-call-parser", "qwen3_coder", "--mm-encoder-tp-mode", "data",
]
if os.environ["NODE_RANK"] == "0":
    args += ["--host", "192.168.1.19", "--port", "8000"]
else:
    args.append("--headless")
os.execvp(args[0], args)
