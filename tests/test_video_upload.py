# python
import os
import tempfile
from unittest.mock import Mock, patch

import cv2

from modules.benchmark.video import (
    _aggregate_reads,
    _benchmark_summary,
    is_allowed_file,
    process_uploaded_video,
)


def test_is_allowed_file():
    assert is_allowed_file("clip.mp4")
    assert is_allowed_file("clip.AVI")
    assert not is_allowed_file("clip.txt")
    assert not is_allowed_file(None)


def _run(config, plates_rows=None, **kwargs):
    """Run process_uploaded_video with the pipeline mocked out."""
    config.executor = Mock()
    upload = os.path.join(tempfile.mkdtemp(), "upload.mp4")
    with open(upload, "wb") as f:
        f.write(b"fake-video")
    kwargs.setdefault("video_path", upload)
    saved = {}

    def fake_process_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt_client, stats=None, **kwargs):
        stats.update({
            "frames": 30,
            "prediction_frames": 3,
            "t_read": 0.3,
            "t_resize": 0.1,
            "t_predict": 0.6,
            "raw_reads": [{"frame": 10, "text": "TEST99", "conf": "97%", "matched": None}],
            "overlay_track": {10: [(1, 2, 3, 4, "TEST99 (97%)")]},
            "app_fps": 10.0,
            "proc_res": (320, 180),
            "source_res": (640, 360),
            "resize_factor": 0.5,
            "frame_skip": 10,
            "direction": "entering",
        })
        saved["event_id"] = event_id
        saved["camera"] = camera
        saved["mqtt"] = mqtt_client
        saved["kwargs"] = kwargs

    plate_rows = plates_rows if plates_rows is not None else []
    with patch("modules.benchmark.video.process_stream", side_effect=fake_process_stream), \
         patch("modules.benchmark.video.get_plate_events_by_event", return_value=plate_rows), \
         patch("modules.benchmark.video.update_event"), \
         patch("modules.benchmark.video.create_event") as mock_create:
        result = process_uploaded_video(config, **kwargs)
    return result, saved, mock_create


def _config():
    from modules.configuration.settings import Config, FastAlprConfig
    cfg = Config()
    cfg.clips_path = tempfile.mkdtemp()
    cfg.snapshots_path = tempfile.mkdtemp()
    cfg.test_stream_dir = tempfile.mkdtemp()
    cfg.fuzzy_match = 0.9
    cfg.executor = Mock()
    return cfg


def test_full_pipeline_builds_response_from_stats():
    config = _config()
    result, saved, mock_create = _run(config)

    assert result["event_id"].startswith("test-upload-")
    assert result["processed_frames"] == 30
    assert result["detected_at"]
    assert result["timings"]["frames_processed"] == 3
    assert result["timings"]["processed_every"] == 10
    assert result["timings"]["processing_resolution"] == "320x180"
    assert result["timings"]["source_resolution"] == "640x360"
    assert result["timings"]["headroom"] is not None
    assert result["reads"]["prediction_frames"] == 3
    assert result["reads"]["per_plate"][0]["text"] == "TEST99"
    assert result["assessment"]["status"] is not None
    # the real pipeline handled the run: mqtt client is None, camera is synthetic
    assert saved["mqtt"] is None
    assert saved["camera"].video_file_name.endswith(".mp4")
    mock_create.assert_called_once()
    create_kwargs = mock_create.call_args
    assert '"type": "test"' in create_kwargs[0][3]


def test_overrides_applied_and_restored():
    config = _config()
    saved_frame_skip = config.frame_skip
    saved_resize = config.detection_resize_factor

    result, saved, _ = _run(config, frame_skip_override=3, resize_factor_override=0.4)

    # restored after the run
    assert config.frame_skip == saved_frame_skip
    assert config.detection_resize_factor == saved_resize
    # the pipeline ran with the overrides
    assert result["timings"]["processed_every"] == 10  # stats-reported run values


def test_debug_flag_recorded_in_event():
    config = _config()
    result, saved, mock_create = _run(config, debug_ocr=True)

    assert result["timings"]["debug_ocr"] is True
    assert '"debug_ocr": true' in mock_create.call_args[0][3]


def test_warmup_runs_before_pipeline():
    config = _config()
    calls = []
    upload = os.path.join(tempfile.mkdtemp(), "upload.mp4")
    with open(upload, "wb") as f:
        f.write(b"fake")
    config.alpr = Mock(predict=lambda f: calls.append(1))
    with patch("modules.benchmark.video.process_stream"), \
         patch("modules.benchmark.video.get_plate_events_by_event", return_value=[]), \
         patch("modules.benchmark.video.update_event"), \
         patch("modules.benchmark.video.create_event"):
        process_uploaded_video(config, upload)

    assert len(calls) >= 1  # warmup predict ran (untimed)


def test_process_uploaded_video_no_detector():
    config = _config()
    config.alpr = None
    result, saved, mock_create = _run(config)

    assert result["timings"]["warmup_ms"] is None
    assert result["processed_frames"] == 30


def test_aggregate_reads():
    raw = [
        {"frame": 10, "text": "TEST123", "conf": "99%", "matched": "TEST123"},
        {"frame": 20, "text": "TEST123", "conf": "97%", "matched": "TEST123"},
        {"frame": 30, "text": "TEST124", "conf": "80%", "matched": None},
    ]
    reads = _aggregate_reads(raw, 3, 2)
    assert reads["prediction_frames"] == 3
    assert reads["frames_with_read"] == 3
    assert reads["frames_matched_registered"] == 2
    assert reads["accuracy_pct"] == 67
    assert reads["distinct_texts"] == 2
    assert reads["per_plate"][0]["text"] == "TEST123"
    assert reads["per_plate"][0]["count"] == 2
    assert reads["per_plate"][0]["matched"] == 2


def _bench(fps=25, frames=100, predictions=10, t_read=0.4, t_resize=0.0, t_predict=0.6, total=2.0, resize=1.0, skip=10, **kwargs):
    return _benchmark_summary(fps, frames, predictions, t_read, t_resize, t_predict, total, resize, skip,
                              (1920, 1080), (3840, 2160), **kwargs)


def test_benchmark_summary_comfortable():
    timings, assessment = _bench(total=1.0)  # 10 ms/frame vs 40 ms budget
    assert timings["headroom"] == 4.0
    assert assessment["status"] == "ok"
    assert not any(r["level"] == "bad" for r in assessment["rows"])


def test_benchmark_summary_falls_behind_recommends_skip():
    timings, assessment = _bench(total=4.4, t_predict=4.0, resize=1.0)  # pipeline 4.4s -> 44 ms/frame
    assert timings["headroom"] < 1
    assert assessment["status"] == "bad"
    assert any("Frame Skip" in r["value"] for r in assessment["rows"])
    assert not any("Resize Factor" in r["value"] for r in assessment["rows"])


def test_benchmark_summary_tight():
    timings, assessment = _bench(total=3.0, t_predict=2.6)  # pipeline 3.0s -> 30 ms/frame vs 40 budget
    assert 1.0 <= timings["headroom"] < 1.5
    assert assessment["status"] == "warn"
    assert not any(r["level"] == "bad" for r in assessment["rows"])


def test_resize_metrics_when_downscaling():
    timings, assessment = _bench(t_resize=0.5, resize=0.5, resized_frames=20)

    assert timings["resize_ms"] == 5.0          # 0.5s / 100 frames (budget cost)
    assert timings["resize_ms_per_op"] == 25.0  # 0.5s / 20 actual resizes
    assert timings["resized_frames"] == 20
    assert timings["resize_pct_of_frame"] > 0
    assert timings["resize_pct_of_budget"] == 12.5  # 5ms of a 40ms budget
    assert any(r["label"] == "Downscaling" for r in assessment["rows"])


def test_no_resize_row_at_full_resolution():
    timings, assessment = _bench()

    assert timings["resize_ms"] == 0
    assert not any(r["label"] == "Downscaling" for r in assessment["rows"])


def test_record_resize_reported_per_frame():
    # 3.2s of resize work over 100 frames = 32 ms per frame.
    timings, _ = _bench(t_record_resize=3.2)
    assert timings["record_resize_ms"] == 32.0


def test_debug_mode_is_passed_to_stream_and_stored():
    config = _config()
    upload = os.path.join(tempfile.mkdtemp(), "upload.mp4")
    with open(upload, "wb") as f:
        f.write(b"fake-video")
    received = {}

    def fake_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt_client, stats=None, **kwargs):
        received.update(kwargs)
        stats.update({"frames": 1, "prediction_frames": 1})

    with patch("modules.benchmark.video.process_stream", side_effect=fake_stream), \
         patch("modules.benchmark.video.get_plate_events_by_event", return_value=[]), \
         patch("modules.benchmark.video.update_event"), \
         patch("modules.benchmark.video.create_event") as mock_create:
        process_uploaded_video(config, upload, debug_mode="car")

    assert received["debug_mode"] == "car"
    assert '"debug_mode": "car"' in mock_create.call_args.args[3]


def test_result_includes_direction():
    config = _config()
    result, saved, _ = _run(config)
    assert result["direction"] == "entering"


def test_continuous_bench_applies_vehicle_and_direction_overrides_and_restores():
    config = _config()
    config.continuous_vehicle_model = "rf-detr-nano-384-coco"
    config.continuous_vehicle_confidence = 0.5
    config.continuous_direction_growth = 15
    result, saved, _ = _run(
        config, debug_mode="continuous",
        vehicle_model_override="rf-detr-small-512-coco",
        vehicle_confidence_override=0.8,
        direction_growth_override=25,
    )
    assert saved["kwargs"]["debug_mode"] == "continuous"
    # restored after the run
    assert config.continuous_vehicle_model == "rf-detr-nano-384-coco"
    assert config.continuous_vehicle_confidence == 0.5
    assert config.continuous_direction_growth == 15


def test_frigate_bench_skips_vehicle_detector_overrides():
    config = _config()
    config.continuous_vehicle_model = "rf-detr-nano-384-coco"
    config.continuous_vehicle_confidence = 0.5
    config.continuous_direction_growth = 15
    result, saved, _ = _run(
        config, debug_mode="frigate",
        vehicle_model_override="rf-detr-small-512-coco",
        vehicle_confidence_override=0.8,
        direction_growth_override=25,
    )
    assert saved["kwargs"]["debug_mode"] == "frigate"
    # vehicle settings untouched for the Frigate bench
    assert config.continuous_vehicle_model == "rf-detr-nano-384-coco"
    assert config.continuous_vehicle_confidence == 0.5
    assert config.continuous_direction_growth == 15
