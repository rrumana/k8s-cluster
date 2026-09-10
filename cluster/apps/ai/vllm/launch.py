"""Fail-closed local-weight/RoCE checks, then exec vLLM as PID 1.

No downloads, package installation, or mutable upstream patches at pod startup.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import resource
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
from pair_barrier import synchronize


def wait_for_rag():
    # Optional companions must not become a hard dependency for primary chat.
    # Enable only when both RAG Deployments are intentionally running.
    if os.environ.get("WAIT_FOR_RAG", "false") != "true":
        return
    # Pooling startup profiling temporarily consumes more memory than steady
    # serving. Let the local companion settle before GLM takes its snapshot.
    service = "qwen3-embedding" if os.environ["NODE_RANK"] == "0" else "qwen3-reranker"
    endpoint = f"http://{service}.ai.svc.cluster.local:8000/health"
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        try:
            with urlopen(endpoint, timeout=5) as response:
                if response.status == 200:
                    time.sleep(5)
                    return
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(5)
    raise RuntimeError("Local RAG companion did not become ready before GLM startup")


def verify_model(directory, revision):
    root = Path(directory)
    if (root / ".ready").read_text().strip() != revision:
        raise RuntimeError(f"Model revision marker mismatch: {root}")
    if not (root / "config.json").is_file():
        raise RuntimeError(f"Model configuration missing: {root}")


def resolve_gid(hca, address, sysfs=Path("/sys/class/infiniband")):
    port = sysfs / hca / "ports/1"
    target = ipaddress.IPv4Address(address)
    for path in sorted((port / "gids").iterdir(), key=lambda p: int(p.name)):
        try:
            kind = (port / "gid_attrs/types" / path.name).read_text().strip()
        except OSError:
            # ConnectX exports unpopulated slots whose type reads return EINVAL.
            continue
        if kind == "RoCE v2":
            gid = ipaddress.IPv6Address(path.read_text().strip())
            if gid.ipv4_mapped == target:
                return path.name
    raise RuntimeError(f"No IPv4 RoCE v2 GID for {address} on {hca}")


def configure_fabric():
    primary = os.environ["NCCL_IB_HCA"]
    gid = resolve_gid(primary, os.environ["VLLM_HOST_IP"])
    hcas = [primary]
    secondary = os.environ.get("FABRIC_SECONDARY_HCA")
    if secondary:
        second_gid = resolve_gid(secondary, os.environ["FABRIC_SECONDARY_IP"])
        if second_gid != gid:
            raise RuntimeError("The two RoCE rails have different GID indexes; align them or disable the secondary rail")
        hcas.append(secondary)
    os.environ["NCCL_IB_HCA"] = "=" + ",".join(hcas)
    os.environ["NCCL_IB_GID_INDEX"] = gid


def glm_memory_args():
    context = int(os.environ.get("GLM_MAX_MODEL_LEN", "131072"))
    if not 4096 <= context <= 1_000_000:
        raise ValueError("GLM_MAX_MODEL_LEN must be between 4096 and 1000000")
    args = ["--max-model-len", str(context)]
    # Pin bytes per rank: free RAM must remain available to node/companion
    # workloads instead of being silently consumed by the KV autosizer.
    if "GLM_KV_CACHE_BYTES" in os.environ:
        cache_bytes = int(os.environ["GLM_KV_CACHE_BYTES"])
        if not 1 <= cache_bytes <= 16 * 1024**3:
            raise ValueError("GLM_KV_CACHE_BYTES must be positive and at most 16 GiB")
        args += ["--kv-cache-memory-bytes", str(cache_bytes)]
    return args


def main():
    verify_model(os.environ["MODEL_PATH"], os.environ["MODEL_REVISION"])
    args = ["vllm", "serve", os.environ["MODEL_PATH"]]
    if os.environ.get("SERVING_ROLE") == "glm":
        verify_model(os.environ["DRAFT_MODEL_PATH"], os.environ["DRAFT_MODEL_REVISION"])
        if os.environ.get("ABLIT", "0") != "0":
            if os.environ.get("ABLIT") != "1" or os.environ.get("ABLIT_METHOD") != "transplant":
                raise ValueError("Only explicit, validated ABLIT=1 / transplant is supported")
            from verify_ablit import validate
            validate(Path(os.environ["ABLIT_DIR"]) / "transplant")
            print("Pinned ablit transplant verified; stock disk weights remain unchanged", flush=True)
        wait_for_rag()
        # Privileged RDMA pilot permits raising the inherited containerd limit.
        resource.setrlimit(resource.RLIMIT_MEMLOCK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
        configure_fabric()
        speculative_config = json.dumps(
            {
                "method": "dflash",
                "model": os.environ["DRAFT_MODEL_PATH"],
                "num_speculative_tokens": 7,
                "kv_cache_dtype": "auto",
                "draft_sample_method": "probabilistic",
                "rejection_sample_method": "standard",
                "draft_tensor_parallel_size": 2,
            },
            separators=(",", ":"),
        )
        args += [
            "--served-model-name", "GLM-5.3-Flash",
            "--host", os.environ["API_BIND_IP"], "--port", "8000",
            "--tensor-parallel-size", "2", "--distributed-executor-backend", "mp",
            "--nnodes", "2", "--node-rank", os.environ["NODE_RANK"],
            "--master-addr", "192.168.100.10", "--master-port", "25053",
            "--gpu-memory-utilization", "0.82",
            "--max-num-seqs", "4",
            "--max-num-batched-tokens", "7168",
            "--quantization", "exl3", "--kv-cache-dtype", "fp8",
            "--enable-prefix-caching", "--no-enable-flashinfer-autotune",
            "--cudagraph-capture-sizes", "1", "2", "3", "4", "5", "6",
            "8", "9", "10", "12", "15", "16", "20", "24", "32",
            "--tool-call-parser", "glm47", "--enable-auto-tool-choice",
            "--reasoning-parser", "glm45",
            "--default-chat-template-kwargs", '{"enable_thinking":true,"reasoning_effort":"high"}',
            "--chat-template", "/opt/glm53/chat_template.jinja",
            "--speculative-config", speculative_config,
            # Keep vision available, but bound profiling and request memory.
            # The recipe requires skipping its max-size multimodal dummy profile
            # on unified GB10 memory; request-time validation remains bounded.
            "--skip-mm-profiling",
            "--limit-mm-per-prompt", '{"image":2,"video":0}',
        ]
        args += glm_memory_args()
        if os.environ["NODE_RANK"] == "1":
            args.append("--headless")
    else:
        args += [
            "--served-model-name", os.environ["SERVED_MODEL_NAME"],
            "--host", "0.0.0.0", "--port", "8000", "--runner", "pooling",
            "--dtype", "bfloat16", "--gpu-memory-utilization", "0.04",
            "--max-model-len", "4096", "--max-num-seqs", "8",
            "--max-num-batched-tokens", "4096", "--enforce-eager",
        ]
        if os.environ["SERVING_ROLE"] == "reranker":
            args += [
                "--hf-overrides",
                '{"architectures":["Qwen3ForSequenceClassification"],"classifier_from_token":["no","yes"],"is_original_qwen3_reranker":true}',
                "--chat-template", "/launcher/qwen3_reranker.jinja",
            ]
    if os.environ.get("SERVING_ROLE") == "glm":
        generation = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        generation += ":" + os.environ["PAIR_GENERATION"]
        generation += ":" + os.environ["MODEL_REVISION"] + ":" + os.environ["DRAFT_MODEL_REVISION"]
        print("Waiting for matching GLM peer on the private fabric", flush=True)
        synchronize(os.environ["NODE_RANK"], "192.168.100.10", "192.168.100.11", generation)
        print("Matching GLM peer ready; starting the coupled engine", flush=True)
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
