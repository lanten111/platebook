import time

from platebook.runtime.alpr_timing import (
    alpr_timing_deltas,
    instrument_alpr,
    snapshot_alpr,
)


class FakeStage:
    def __init__(self, delay=0, results=None):
        self.delay = delay
        self.results = results

    def predict(self, frame):
        time.sleep(self.delay)
        return self.results


class FakeAlpr:
    def __init__(self, detector_delay=0, ocr_delay=0, detections=2):
        self.detector = FakeStage(detector_delay, ["plate"] * detections)
        self.ocr = FakeStage(ocr_delay, "TEXT")


def test_instrumentation_splits_detector_and_ocr():
    alpr = instrument_alpr(FakeAlpr(detections=3))

    start = snapshot_alpr(alpr)
    alpr.detector.predict("frame")
    for _ in range(3):
        alpr.ocr.predict("crop")
    end = snapshot_alpr(alpr)

    deltas = alpr_timing_deltas(start, end)
    assert deltas["detector_calls"] == 1
    assert deltas["ocr_calls"] == 3
    assert deltas["t_detector"] >= 0
    assert deltas["t_ocr"] >= 0


def test_missing_timings_are_safe():
    class Bare:
        pass

    alpr = instrument_alpr(Bare())
    assert snapshot_alpr(alpr) is None
    assert alpr_timing_deltas(None, None) == {}


def test_benchmark_reports_stage_breakdown():
    from modules.benchmark.video import _benchmark_summary

    timings, _ = _benchmark_summary(
        25, 100, 10, 0.4, 0.0, 0.6, 2.0, 1.0, 10,
        (1920, 1080), (3840, 2160),
        t_detector=0.4, t_ocr=0.2, detector_calls=10, ocr_calls=15,
    )

    assert timings["detector_ms_per_prediction"] == 40.0
    assert timings["ocr_ms_per_prediction"] == 20.0
    assert timings["ocr_ms_per_call"] == 13.3
    assert timings["detector_calls"] == 10
    assert timings["ocr_calls"] == 15
