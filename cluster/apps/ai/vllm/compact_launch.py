"""Pinned compact FP8/DCP2 GLM pilot; reuse existing fabric/model safeguards.

No source patching or downloads at startup. EXL3 target, MXFP8 drafter.
"""
import hashlib
import json
import os
from pathlib import Path
import resource

from launch import configure_fabric, glm_memory_args, verify_model
from pair_barrier import synchronize

RECIPE = "ab1102a8fd2c8a7102bdbfcda0f1402e37504073"
DRAFT_REV = "610aa967a92bfeb97e3d848dcb8693553e8b6a55"


def serving_args():
    validate_transplant_mode()
    state_dtype = os.environ.get("GLM53_KDA_STATE_DTYPE", "float16")
    if os.environ.get("GLM_FP8_WRITER", "native") not in ("native", "legacy"):
        raise ValueError("Unqualified FP8 writer mode")
    if state_dtype not in ("float16", "float32"):
        raise ValueError("Unqualified recurrent state precision")
    # FP32 state otherwise selects a 6144-token target page: its 1584-token
    # TP2 draft view is not divisible by 32 and loses exact-fit allocation.
    # A 4096 CLI quantum rounds the target page to 8192 and draft to 2112.
    block_size = 4096 if state_dtype == "float32" else 2048
    sequences = int(os.environ.get("GLM_MAX_SEQS", "6"))
    batch = int(os.environ.get("GLM_BATCH_TOKENS", "7168"))
    if not 1 <= sequences <= 6 or not 256 <= batch <= 8192:
        raise ValueError("Unqualified concurrency or batch size")
    if os.environ.get("DRAFT_MODEL_REVISION") != DRAFT_REV:
        raise ValueError("Compact pilot requires pinned MXFP8 draft")
    target_graphs = os.environ.get("GLM_TARGET_GRAPHS", "off")
    if target_graphs not in ("off", "c1", "adaptive-small"):
        raise ValueError("Unqualified target graph scope")
    speculation_mode = os.environ.get("GLM_SPECULATION", "dflash")
    if speculation_mode not in ("dflash", "off"):
        raise ValueError("Unqualified speculation mode")
    if speculation_mode == "off" and (
        target_graphs != "off"
        or os.environ.get("VLLM_COMPACT_SPEC_REPLAY", "0") != "0"
        or os.environ.get("VLLM_DFLASH_ONLY_CUDAGRAPH", "0") != "0"
    ):
        raise ValueError("Target-only diagnostic requires eager execution and replay disabled")
    # The fixed-K recipe captures only 8 query tokens. Adaptive K=2/4 needs
    # 3/5-token shapes too. Rounding also captures a two-request K=2 shape
    # (6 tokens); larger concurrent batches remain eager.
    capture_sizes = [3, 5, 8] if target_graphs == "adaptive-small" else [8]
    graph_args = (["--enforce-eager"] if target_graphs == "off" else [
        "--compilation-config",
        json.dumps({"mode": "NONE", "cudagraph_mode": "FULL_DECODE_ONLY",
                    "cudagraph_capture_sizes": capture_sizes,
                    "max_cudagraph_capture_size": 8}),
    ])
    speculation = {
        "method": "dflash", "model": os.environ["DRAFT_MODEL_PATH"],
        "num_speculative_tokens": 7, "draft_tensor_parallel_size": 2,
        "quantization": "modelopt_mxfp8", "kv_cache_dtype": "auto",
        "draft_sample_method": "probabilistic", "rejection_sample_method": "standard",
    }
    args = [
        "vllm", "serve", os.environ["MODEL_PATH"],
        "--served-model-name", "GLM-5.3-Flash",
        "--host", os.environ["API_BIND_IP"], "--port", "8000",
        "--tensor-parallel-size", "2", "--decode-context-parallel-size", "2",
        "--distributed-executor-backend", "mp", "--nnodes", "2",
        "--node-rank", os.environ["NODE_RANK"],
        "--master-addr", "192.168.100.10", "--master-port", "25053",
        "--gpu-memory-utilization", "0.82",
        "--max-num-seqs", str(sequences), "--max-num-batched-tokens", str(batch),
        "--block-size", str(block_size), "--quantization", "exl3",
        "--kv-cache-dtype", "fp8_e4m3",
        "--attention-backend", "FLASHINFER_MLA_SPARSE_SM120",
        "--enable-prefix-caching", "--no-enable-flashinfer-autotune",
        *graph_args,
        *(["--speculative-config", json.dumps(speculation)] if speculation_mode == "dflash" else []),
        "--scheduler-cls", "glm_decode_first_scheduler.AdaptiveDecodeFirstScheduler",
        # Mixed long contexts must make progress alongside existing decoders.
        # The former 512-token / four-step policy starved new large agents.
        "--prefill-schedule-interval", "1", "--long-prefill-token-threshold", "7168",
        "--tool-call-parser", "glm47", "--enable-auto-tool-choice",
        "--reasoning-parser", "glm45",
        "--default-chat-template-kwargs", '{"enable_thinking":true,"reasoning_effort":"high"}',
        "--chat-template", "/opt/glm53/chat_template.jinja",
        "--skip-mm-profiling", "--limit-mm-per-prompt", '{"image":2,"video":0}',
        *glm_memory_args(),
    ]
    if os.environ["NODE_RANK"] == "1":
        args.append("--headless")
    return args


def validate_transplant_mode():
    enabled = os.environ.get("ABLIT", "0")
    if enabled not in ("0", "1"):
        raise ValueError("ABLIT must be explicitly 0 or 1")
    if enabled == "1" and (
        os.environ.get("ABLIT_METHOD") != "transplant"
        or os.environ.get("ABLIT_LAYERS") != "15-45"
        or os.environ.get("ABLIT_INCLUDE_MTP") != "1"
        or os.environ.get("ABLIT_DIR") != "/ablit"
    ):
        raise ValueError("Only the pinned, validated L15-45 transplant is supported")


def main():
    if not os.environ.get("VLLM_API_KEY"):
        raise ValueError("API credential required; refusing unauthenticated LAN serving")
    args = serving_args()
    if os.environ.get("ABLIT", "0") == "1":
        from verify_ablit import validate
        validate(Path(os.environ["ABLIT_DIR"]) / "transplant")
        print("Pinned GLM transplant payload hashes verified", flush=True)
    for path, revision in (("MODEL_PATH", "MODEL_REVISION"), ("DRAFT_MODEL_PATH", "DRAFT_MODEL_REVISION")):
        verify_model(os.environ[path], os.environ[revision])
    quant = json.loads((Path(os.environ["DRAFT_MODEL_PATH"]) / "hf_quant_config.json").read_text())
    if (quant.get("quantization") or quant).get("quant_algo") != "MXFP8":
        raise ValueError("Draft is not MXFP8")
    resource.setrlimit(resource.RLIMIT_MEMLOCK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    configure_fabric()
    generation = ":".join((RECIPE, hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                           os.environ["PAIR_GENERATION"], os.environ["MODEL_REVISION"], DRAFT_REV,
                           os.environ.get("GLM53_KDA_STATE_DTYPE", "float16"),
                           os.environ.get("ABLIT", "0"),
                           os.environ.get("GLM_FP8_WRITER", "native")))
    print("Waiting for matching compact GLM peer on private fabric", flush=True)
    synchronize(os.environ["NODE_RANK"], "192.168.100.10", "192.168.100.11", generation)
    print("Starting compact FP8/DCP2 engine; " +
          ("pinned transplant enabled" if os.environ.get("ABLIT", "0") == "1"
           else "stock target weights"), flush=True)
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
