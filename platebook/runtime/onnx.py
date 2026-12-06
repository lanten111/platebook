"""ONNX Runtime session options tuned for memory-constrained CPU hosts.

The libraries accept session options for every model we load (plate detector,
OCR and vehicle detector). Limiting intra-op threads avoids oversubscribing the
CPU when several camera/detection threads are active, and disabling the CPU
memory arena stops ONNX Runtime from retaining large free blocks that never
make it back to the process.
"""


def build_sess_options(intra_op_threads: int = 1):
    """Return SessionOptions, or None when onnxruntime is unavailable."""
    try:
        import onnxruntime as ort
    except Exception:
        return None
    try:
        options = ort.SessionOptions()
        options.intra_op_num_threads = intra_op_threads
        # Older onnxruntime builds do not expose this toggle.
        options.enable_cpu_mem_arena = False
        return options
    except Exception:
        return None
