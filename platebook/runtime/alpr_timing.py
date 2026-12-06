"""Per-stage timing for fast-alpr's detector and OCR.

``ALPR.predict()`` runs the plate detector once, then OCR on every detected
crop. The benchmark used to report those as one opaque "predict" number. We
wrap the two model calls at construction time so the debug screen can show
where the inference time actually goes.

Counters are cumulative and thread-safe because one ALPR instance can serve
several concurrent camera episodes; callers take a snapshot before and after
a run and work with the difference.
"""
import threading
import time


class AlprTimings:
    def __init__(self):
        self._lock = threading.Lock()
        self.detector_time = 0.0
        self.detector_calls = 0
        self.ocr_time = 0.0
        self.ocr_calls = 0

    def add_detector(self, elapsed):
        with self._lock:
            self.detector_time += elapsed
            self.detector_calls += 1

    def add_ocr(self, elapsed):
        with self._lock:
            self.ocr_time += elapsed
            self.ocr_calls += 1

    def snapshot(self):
        with self._lock:
            return {
                "detector_time": self.detector_time,
                "detector_calls": self.detector_calls,
                "ocr_time": self.ocr_time,
                "ocr_calls": self.ocr_calls,
            }


def instrument_alpr(alpr):
    """Wrap the detector and OCR predict methods; attach a timing snapshot."""
    timings = AlprTimings()
    detector = getattr(alpr, "detector", None)
    ocr = getattr(alpr, "ocr", None)
    if detector is None or ocr is None:
        return alpr

    detector_predict = detector.predict
    ocr_predict = ocr.predict

    def timed_detector(frame):
        started = time.perf_counter()
        try:
            return detector_predict(frame)
        finally:
            timings.add_detector(time.perf_counter() - started)

    def timed_ocr(crop):
        started = time.perf_counter()
        try:
            return ocr_predict(crop)
        finally:
            timings.add_ocr(time.perf_counter() - started)

    detector.predict = timed_detector
    ocr.predict = timed_ocr
    alpr._alpr_timings = timings
    return alpr


def snapshot_alpr(alpr):
    timings = getattr(alpr, "_alpr_timings", None)
    # Mock/stub ALPR objects in tests expose arbitrary attributes; only a real
    # AlprTimings instance produces a usable snapshot.
    return timings.snapshot() if isinstance(timings, AlprTimings) else None


def alpr_timing_deltas(start, end):
    """Difference between two snapshots, ready to merge into run stats."""
    keys = ("detector_time", "detector_calls", "ocr_time", "ocr_calls")
    if not isinstance(start, dict) or not isinstance(end, dict):
        return {}
    if any(key not in start or key not in end for key in keys):
        return {}
    return {
        "t_detector": max(0.0, end["detector_time"] - start["detector_time"]),
        "t_ocr": max(0.0, end["ocr_time"] - start["ocr_time"]),
        "detector_calls": max(0, end["detector_calls"] - start["detector_calls"]),
        "ocr_calls": max(0, end["ocr_calls"] - start["ocr_calls"]),
    }
