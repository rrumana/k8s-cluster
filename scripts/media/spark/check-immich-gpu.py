"""Run cached real ONNX graphs, requiring CUDA kernels (no CPU-only fallback).

Execute inside the ML container. Uses synthetic inputs, never private photos.
"""
import gc
import json
import tempfile
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort

assert "CUDAExecutionProvider" in ort.get_available_providers()
models = [
    ("clip/ViT-B-32__openai/textual", (1, 77), np.int32),
    ("clip/ViT-B-32__openai/visual", (1, 3, 224, 224), np.float32),
    ("facial-recognition/buffalo_l/detection", (1, 3, 640, 640), np.float32),
    ("facial-recognition/buffalo_l/recognition", (1, 3, 112, 112), np.float32),
    ("ocr/PP-OCRv5_mobile/detection", (1, 3, 640, 640), np.float32),
    ("ocr/EN__PP-OCRv5_mobile/recognition", (1, 3, 48, 320), np.float32),
]
for name, shape, dtype in models:
    with tempfile.TemporaryDirectory(prefix="immich-cuda-check-") as temp:
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.enable_profiling = True
        options.profile_file_prefix = str(Path(temp) / "profile")
        start = time.monotonic()
        session = ort.InferenceSession(
            f"/cache/{name}/model.onnx",
            sess_options=options,
            providers=[
                ("CUDAExecutionProvider", {"arena_extend_strategy": "kSameAsRequested", "device_id": 0}),
                "CPUExecutionProvider",
            ],
        )
        assert "CUDAExecutionProvider" in session.get_providers(), session.get_providers()
        outputs = session.run(None, {session.get_inputs()[0].name: np.zeros(shape, dtype=dtype)})
        assert all(np.isfinite(output).all() for output in outputs)
        profile = json.loads(Path(session.end_profiling()).read_text())
        kernels = sum(event.get("args", {}).get("provider") == "CUDAExecutionProvider" for event in profile)
        assert kernels > 0, f"No CUDA kernels executed for {name}"
        print(json.dumps({"model": name, "cuda_kernels": kernels,
                          "seconds_including_load": round(time.monotonic() - start, 3),
                          "output_shapes": [list(output.shape) for output in outputs]}), flush=True)
        del session, outputs
        gc.collect()
