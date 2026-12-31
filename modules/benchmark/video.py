"""Benchmark / debug runs driven by the real detection pipeline.

process_uploaded_video orchestrates the SAME pipeline used for live Frigate
events (stream_process.process_stream) against an uploaded clip:

- the upload is placed in test_stream_dir and referenced by a synthetic
  camera (video_file_name), so initialize_video reads it like a live source
- a test event row backs the run (MQTT messages are skipped: mqtt_client=None)
- run statistics (timings, raw reads, overlay track) are collected through
  process_stream's optional stats dict
- the overlay replay is burned after the run by process_stream's own
  background job

No MQTT messages are ever sent for test runs.
"""
import json
import math
import os
import shutil
import time
from datetime import datetime

import cv2
import numpy as np

from platebook.video.helpers import resolve_resize_factor
from platebook.logger import setup_logger
from platebook.runtime import cancel
from platebook.runtime import progress

from modules.configuration.settings import Config, Camera
from modules.services.event_service import create_event, update_event
from modules.services.plate_event_service import get_plate_events_by_event
from modules.detection.pipeline import process_stream

logger = setup_logger(__name__)

ALLOWED_EXTENSIONS = {".mp4", ".avi", ".mkv", ".mov", ".webm"}


def is_allowed_file(filename):
    _, ext = os.path.splitext(filename or "")
    return ext.lower() in ALLOWED_EXTENSIONS


def _prepare_test_source(config: Config, video_path: str, event_id: str) -> Camera:
    """Place the upload where the real pipeline reads it and build the
    synthetic camera for the run."""
    test_stream_dir = getattr(config, "test_stream_dir", "") or "test_stream"
    os.makedirs(test_stream_dir, exist_ok=True)
    os.makedirs(config.clips_path, exist_ok=True)
    source_name = f"{event_id}.mp4"
    source_path = os.path.join(test_stream_dir, source_name)
    shutil.move(video_path, source_path)
    # the pipeline's recorder writes the serving copy (clips_path/<id>.mp4)
    return Camera(
        name="test-upload",
        rtsp_url=None,
        video_file_name=source_name,
        enabled=True,
        zones=[],
    )


# Kept as an alias: tests and callers import the summary helper from here.
from platebook.benchmark import benchmark_summary as _benchmark_summary


def _aggregate_reads(raw_reads, prediction_frames, frames_matched_registered):
    per_plate = {}
    by_frame = {}
    for read in raw_reads:
        entry = per_plate.setdefault(read["text"], {"text": read["text"], "count": 0, "matched": 0, "reads": []})
        entry["count"] += 1
        if read["matched"]:
            entry["matched"] += 1
        entry["reads"].append({"frame": read["frame"], "text": read["text"], "conf": read["conf"], "matched": read["matched"]})
        by_frame.setdefault(read["frame"], []).append(read)
    frames_with_read = len(by_frame)
    return {
        "prediction_frames": prediction_frames,
        "frames_with_read": frames_with_read,
        "frames_matched_registered": frames_matched_registered,
        "accuracy_pct": (round(frames_matched_registered / frames_with_read * 100) if frames_with_read else None),
        "distinct_texts": len(per_plate),
        "per_plate": sorted(per_plate.values(), key=lambda e: (-e["count"], e["text"])),
    }


def _mode_kind(mode):
    m = str(mode or "").strip().lower()
    if m in ("continuous", "car"):
        return "continuous"
    if m in ("frigate", "alpr"):
        return "frigate"
    return None


def process_uploaded_video(config: Config, video_path: str, frame_skip_override=None,
                           resize_factor_override=None, debug_ocr=False,
                           detector_model_override=None, ocr_model_override=None,
                           debug_mode=None, vehicle_model_override=None,
                           fuzzy_override=None, timeout_override=None,
                           vehicle_confidence_override=None,
                           direction_growth_override=None,
                           event_id=None, event_precreated=False):
    """Run the real detection pipeline (stream_process.process_stream) on an
    uploaded video and return benchmark timings, OCR accuracy stats and the
    detected plates. No MQTT messages are sent, so test runs never trigger
    Home Assistant.
    """
    event_id = event_id or f"test-upload-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    mode_kind = _mode_kind(debug_mode)

    os.makedirs(config.clips_path, exist_ok=True)
    os.makedirs(config.snapshots_path, exist_ok=True)

    # remember/apply per-run overrides without persisting them
    saved_frame_skip = config.frame_skip
    saved_resize = config.detection_resize_factor
    saved_alpr = config.alpr
    saved_vehicle_model = getattr(config, "continuous_vehicle_model", None)
    saved_vehicle_conf = getattr(config, "continuous_vehicle_confidence", None)
    saved_direction_growth = getattr(config, "continuous_direction_growth", None)
    saved_fuzzy = getattr(config, "fuzzy_match", None)
    saved_timeout = getattr(config, "detection_timeout_in_sec", None)
    # Frigate bench mode runs plate detection only — no vehicle detector config
    # override or vehicle detector use.
    allow_vehicle = mode_kind != "frigate"
    try:
        if allow_vehicle and vehicle_model_override:
            config.continuous_vehicle_model = vehicle_model_override
        if allow_vehicle and vehicle_confidence_override is not None:
            try:
                config.continuous_vehicle_confidence = min(max(float(vehicle_confidence_override), 0.05), 1.0)
            except (TypeError, ValueError):
                pass
        if allow_vehicle and direction_growth_override is not None:
            try:
                config.continuous_direction_growth = min(max(int(round(float(direction_growth_override))), 1), 100)
            except (TypeError, ValueError):
                pass
        if frame_skip_override:
            config.frame_skip = max(int(frame_skip_override), 1)
        if resize_factor_override:
            try:
                config.detection_resize_factor = min(max(float(resize_factor_override), 0.1), 1.0)
            except (TypeError, ValueError):
                pass
        if fuzzy_override is not None:
            try:
                config.fuzzy_match = float(fuzzy_override)
            except (TypeError, ValueError):
                pass
        if timeout_override is not None:
            try:
                config.detection_timeout_in_sec = max(int(float(timeout_override)), 1)
            except (TypeError, ValueError):
                pass
        if detector_model_override or ocr_model_override:
            from types import SimpleNamespace
            from modules.bootstrap.app_setup import get_alpr
            from modules.configuration.settings import FastAlprConfig
            config.alpr = get_alpr(SimpleNamespace(
                fast_alpr=FastAlprConfig(
                    plate_detector_model=detector_model_override or (config.fast_alpr.plate_detector_model or "yolo-v9-t-640-license-plate-end2end"),
                    ocr_model=ocr_model_override or (config.fast_alpr.ocr_model or "cct-s-v2-global-model"),
                ),
            ))

        # Record the effective models so benchmark metrics show what this run
        # actually used, not just the configured defaults. The ALPR object
        # doesn't expose the model names, so read them from the overrides
        # (falling back to the configured values).
        saved_fast_alpr = config.fast_alpr
        config.metrics_models_override = {
            "plate_detector_model": detector_model_override
                                     or getattr(saved_fast_alpr, "plate_detector_model", None),
            "ocr_model": ocr_model_override
                         or getattr(saved_fast_alpr, "ocr_model", None),
            "vehicle_model": (vehicle_model_override or getattr(config, "continuous_vehicle_model", None))
                             if allow_vehicle else None,
        }

        camera = _prepare_test_source(config, video_path, event_id)
        detected_at = datetime.now()

        # warmup: the first model inference is much slower (graph init and
        # allocations); run it untimed so measurements reflect steady state
        warmup_ms = None
        if config.alpr is not None:
            blank = np.zeros((1080, 1920, 3), np.uint8)
            t0 = time.perf_counter()
            try:
                config.alpr.predict(blank)
            except Exception as e:
                logger.warning(f"[{event_id}] warmup predict failed: {e}")
            warmup_ms = round((time.perf_counter() - t0) * 1000, 1)

        if not event_precreated:
            create_event(config, event_id, 1, json.dumps({
                "type": "test", "camera": "test-upload", "id": event_id,
                "debug_ocr": bool(debug_ocr), "debug_mode": debug_mode,
            }))
            # Mark the backing event as in progress from the start so a reload
            # during a debug run can recover its state from the server.
            update_event(config, event_id, event_processing=1)

        stats = {}
        wall_start = time.time()
        perf_start = time.perf_counter()
        stream_kwargs = {"stats": stats}
        if debug_mode:
            stream_kwargs["debug_mode"] = debug_mode
        cancel.register(event_id)
        try:
            process_stream(config, event_id, camera, "test-upload", detected_at, wall_start, None, **stream_kwargs)
        finally:
            cancel.unregister(event_id)
            progress.unregister(event_id)
            update_event(config, event_id, event_processing=2, finished_at=datetime.now())
        if cancel.is_requested(event_id):
            stats["cancelled"] = True
            logger.info(f"[{event_id}] run cancelled by user — returning partial results")
        total_time = time.perf_counter() - perf_start
    finally:
        config.frame_skip = saved_frame_skip
        config.detection_resize_factor = saved_resize
        config.alpr = saved_alpr
        if saved_vehicle_model is not None:
            config.continuous_vehicle_model = saved_vehicle_model
        if saved_vehicle_conf is not None:
            config.continuous_vehicle_confidence = saved_vehicle_conf
        if saved_direction_growth is not None:
            config.continuous_direction_growth = saved_direction_growth
        if saved_fuzzy is not None:
            config.fuzzy_match = saved_fuzzy
        if saved_timeout is not None:
            config.detection_timeout_in_sec = saved_timeout
        if hasattr(config, "metrics_models_override"):
            delattr(config, "metrics_models_override")

    timings, assessment = _benchmark_summary(
        stats.get("app_fps"), stats.get("frames", 0), stats.get("prediction_frames", 0),
        stats.get("t_read", 0.0), stats.get("t_resize", 0.0), stats.get("t_predict", 0.0),
        total_time, stats.get("resize_factor", 1.0), stats.get("frame_skip", 1),
        stats.get("proc_res", (0, 0)), stats.get("source_res", (0, 0)),
        resized_frames=stats.get("resized_frames"),
        t_record_resize=stats.get("t_record_resize", 0.0),
        t_detector=stats.get("t_detector", 0.0),
        t_ocr=stats.get("t_ocr", 0.0),
        detector_calls=stats.get("detector_calls", 0),
        ocr_calls=stats.get("ocr_calls", 0),
    )
    timings["debug_ocr"] = bool(debug_ocr)
    timings["warmup_ms"] = warmup_ms
    if debug_ocr:
        assessment = {
            "status": "warn",
            "status_text": "OCR Debug Overlay run",
            "rows": [
                {"label": "Run mode",
                 "value": "overlay burned onto the replay after processing — timings still measured by the real pipeline",
                 "level": "warn"},
            ],
        }

    reads_stats = _aggregate_reads(
        stats.get("raw_reads", []), stats.get("prediction_frames", 0),
        stats.get("frames_matched_registered", 0),
    )
    car_detections = stats.get("car_reads", [])
    vehicle_stats = {
        "detections": len(car_detections),
        "frames_with_vehicle": len({d["frame"] for d in car_detections}),
        "distinct_labels": sorted({d["label"] for d in car_detections}),
        "avg_confidence": round(
            sum(d["confidence"] for d in car_detections) / len(car_detections), 3
        ) if car_detections else 0,
    }
    logger.info(
        f"[{event_id}] OCR reads: {reads_stats['frames_with_read']}/{reads_stats['prediction_frames']} "
        f"predicted frames had reads, {reads_stats['frames_matched_registered']} matched a registered plate"
    )

    detected_plates = get_plate_events_by_event(config, event_id) or []
    for pe in detected_plates:
        pe.pop("id", None)

    return {
        "event_id": event_id,
        "processed_frames": stats.get("frames", 0),
        "plates": detected_plates,
        "timings": timings,
        "assessment": assessment,
        "reads": reads_stats,
        "direction": stats.get("direction"),
        "debug_mode": debug_mode or "frigate",
        "car_detections": car_detections,
        "vehicle_stats": vehicle_stats,
    }
