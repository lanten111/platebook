import difflib
import os
import re
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime

import cv2
import numpy as np

from platebook.video.helpers import (
    frame_dimensions,
    initialize_video,
    draw_annotations,
    resolve_resize_factor,
    ocr_confidence_value,
    find_similar_plate_group,
)
from platebook.logger import setup_logger
from platebook.runtime import cancel
from platebook.runtime import progress
from platebook.runtime.alpr_timing import alpr_timing_deltas, snapshot_alpr
from platebook.timing_logger import append_timings
from platebook.modes import normalize_debug_mode

from modules.configuration.settings import Config
from modules.notifications import send_detection_notification, notification_allowed
from platebook.zones import (
    filter_plate_results,
    vehicle_anchor,
    zones_at,
)
from modules.services.event_service import get_event, update_event

CAR_BOX_GROWTH_RATIO = 0.15  # box area must change ±15% across the tick window before the direction verdict is trusted
CAR_BOX_TREND_TICKS = 5      # ~2.5s of car-box areas — more data, more confidence
CAR_EDGE_TOL = 0.01          # a car box within 1% of a frame edge counts as partially visible


def car_box_direction(areas, growth_ratio=CAR_BOX_GROWTH_RATIO, invert=False):
    """Direction verdict from a window of car box areas (model output only).

    Compares the mean of the oldest two against the newest two to ride out
    single-tick jitter. Returns (verdict, ratio); verdict is 'entering' /
    'exiting' / None (None = not enough data or ambiguous — keep the last
    confident verdict). Set invert=True for street-side cameras where an
    approaching car gets smaller.
    """
    if len(areas) < CAR_BOX_TREND_TICKS:
        return None, None
    samples = list(areas)[-CAR_BOX_TREND_TICKS:]
    older = (samples[0] + samples[1]) / 2.0
    newer = (samples[-2] + samples[-1]) / 2.0
    if older <= 0:
        return None, None
    ratio = newer / older
    verdict = None
    if ratio >= 1 + growth_ratio:
        verdict = "entering"
    elif ratio <= 1 - growth_ratio:
        verdict = "exiting"
    if verdict and invert:
        verdict = "exiting" if verdict == "entering" else "entering"
    return verdict, ratio


def car_box_clipped(box, frame_resolution, edge_tol=CAR_EDGE_TOL):
    """True when a car box touches or overflows a frame edge (partial car).

    ``box`` is a ``_car_boxes`` tuple ``(top, right, bottom, left, label)``
    in ``frame_resolution`` pixels. A clipped car's *visible* box grows or
    shrinks from the crop alone as it slides in or out of frame, so those
    ticks must be excluded from the size-trend direction window.
    """
    top, right, bottom, left = box[:4]
    width, height = frame_resolution
    if width <= 0 or height <= 0:
        return False
    return (left <= edge_tol * width or right >= (1 - edge_tol) * width
            or top <= edge_tol * height or bottom >= (1 - edge_tol) * height)
def _fuzzy_threshold(config):
    """Fuzzy-match threshold in 0..1; missing/invalid falls back to 0.9."""
    raw = getattr(config, "fuzzy_match", None)
    if raw is None:
        return 0.9
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.9
    return min(max(value, 0.0), 1.0)


def _safe_stem(value):
    """Filename/id-safe stem (never allows path separators or control chars)."""
    cleaned = re.sub(r"[\\/\x00-\x1f]", "_", str(value or "")).strip(". ")
    return cleaned or "plate"


from modules.services.plate_event_service import (
    create_plate_event,
    get_plate_events_by_event,
    update_plate_event,
)
from modules.services.plates_service import get_plates, update_plate

logger = setup_logger(__name__)

# Each live stream keeps several full-size frame buffers plus capture/writer
# state. Without a cap, a burst of Frigate events (or several continuous
# cameras) can push RSS into the GB range. Three concurrent episodes are plenty
# for a typical CPU host.
MAX_CONCURRENT_STREAMS = 3
_stream_slots = threading.BoundedSemaphore(MAX_CONCURRENT_STREAMS)

plate_identified_store = {}
plate_event_groups = {}  # event_id -> [{"anchor_id","text","score","identified","identified_at","plate_id","fuzzy_score"}]


def _load_plate_event_groups(config, event_id):
    """Seed the in-memory per-event plate groups from the DB (best read first)."""
    def _score(pe):
        try:
            return float(str(pe.get("confidence") or "0").rstrip("%"))
        except (TypeError, ValueError):
            return 0.0

    groups = []
    for pe in sorted(get_plate_events_by_event(config, event_id) or [], key=_score, reverse=True):
        groups.append({
            "anchor_id": pe.get("plate_event_id"),
            "text": pe.get("detected_plate") or "",
            "score": _score(pe),
            "identified": pe.get("identified") == 1,
            "identified_at": None,
            "plate_id": None,
            "fuzzy_score": 0,
        })
    plate_event_groups[event_id] = groups
    return groups


def _scaled_resolution(width, height, factor):
    """Detection resolution for a source size and resize factor."""
    if factor < 1.0:
        return int(width * factor), int(height * factor)
    return width, height


def _processing_resolution(config, capture):
    """Derive detection resolution from CAP_PROP (used only for mismatch logging)."""
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    return width, height, _scaled_resolution(width, height, resolve_resize_factor(config))


def _car_boxes(detections, source_resolution, processing_resolution):
    """Convert DetectionResult objects into draw_annotation tuples."""
    boxes = []
    if not detections:
        return boxes
    sx = processing_resolution[0] / source_resolution[0] if source_resolution[0] else 1.0
    sy = processing_resolution[1] / source_resolution[1] if source_resolution[1] else 1.0
    for detection in detections:
        box = getattr(detection, "bounding_box", None)
        if box is None:
            continue
        boxes.append((
            int(getattr(box, "y1", 0) * sy),
            int(getattr(box, "x2", 0) * sx),
            int(getattr(box, "y2", 0) * sy),
            int(getattr(box, "x1", 0) * sx),
            f"{getattr(detection, 'label', 'car')} {(getattr(detection, 'confidence', 0) or 0):.0%}",
        ))
    return boxes


def _process_stream(config: Config, event_id,  current_camera, camera_name, detected_at, detection_start_time, mqtt_client, stats=None,
                   capture=None, episode_controller=None, initial_frame=None,
                   finalize_event=True, replay_track=None, car_track=None,
                   car_detections=None, debug_mode=None, vehicle_gate=None, entered_zones=None,
                   prime_frames=None, async_car_gate=False):
    """Run one plate-detection episode.

    ``capture`` reuses a caller-owned VideoCapture (continuous mode); otherwise
    the source is opened here and released in ``finally``. ``episode_controller``
    (a MotionGate) replaces the Frigate zone flag as the loop keep-alive and is
    fed every decoded frame via ``observe``. ``initial_frame`` is the frame that
    triggered the episode (e.g. the one where a vehicle was confirmed) so it is
    not discarded before ALPR runs.

    Continuous sessions pass ``finalize_event=False`` and external track dicts:
    the event stays open (and its dedupe state survives) until the sliding
    window expires, at which point the watcher finalizes and burns the replay.
    ``debug_mode='car'`` runs the vehicle detector on prediction frames and
    adds its boxes to the car overlay track. ``vehicle_gate`` lets continuous
    mode hand in its already-loaded detector instead of loading a second copy
    of the same model. ``prime_frames`` are pre-trigger frames (the approach
    the watcher held) — they are ALPR'd and recorded before the live loop so
    plates visible during the approach are still read.
    """
    prime_frames = list(prime_frames or [])
    append_timings("event_setup", time.time() - detection_start_time)

    camera_polygons = getattr(current_camera, "polygons", None) or []

    alpr = config.alpr
    alpr_timing_start = snapshot_alpr(alpr)
    plates = get_plates(config)

    logger.debug(f"processing event: {event_id} ***********************")

    last_event_check = time.time()

    frame_skip = config.frame_skip
    owns_capture = capture is None
    if capture is None:
        video_capture, cap_w, cap_h, _ = initialize_video(config, current_camera)
    else:
        video_capture = capture
        cap_w, cap_h, _ = _processing_resolution(config, capture)
    app_fps = video_capture.get(cv2.CAP_PROP_FPS) or 20.0

    resize_factor = resolve_resize_factor(config)

    # CAP_PROP_* dimensions are unreliable on many RTSP streams, so the real
    # size and detection resolution are derived from the first decoded frame.
    # The reported values are kept only to log a mismatch.
    width = height = 0
    processing_resolution = None
    rec_res = None
    rec_scratch = None
    rec_path = os.path.join(config.clips_path, f"{event_id}.mp4")
    recorder = None
    recording = False
    rec_skip = 25  # skip the first ~1s: RTSP frames decoded mid-GOP are artifacts
    rec_skip_deadline = 1.5  # ...but never skip more than this many seconds of footage

    frame_count = 0
    predictions = 0
    plate_found = 0
    cancelled = False
    # after a registered-plate match, real events keep plate detection (and the
    # replay overlay) running for a short tail, then finish; debug/benchmark
    # runs process the entire clip so the accuracy stats cover every frame
    tail_on_identify = not event_id.startswith("test-")
    identified_flag = False
    tail_frames = 0
    tail_limit = max(1, int((app_fps or 20.0) * 5))  # ~5s of video after the match
    overlay_track = replay_track if replay_track is not None else {}  # frame -> plate boxes
    car_overlay_track = car_track if car_track is not None else {}      # frame -> car boxes
    current_car_boxes = []
    frigate_mode = str(getattr(config, "detection_mode", "") or "").strip().lower() == "frigate"
    bench_kind = normalize_debug_mode(debug_mode)
    # Bench for Frigate mode = plate detection only: never load/run the vehicle
    # detector, even when the live detection mode is Frigate. Continuous bench
    # runs the vehicle gate + direction detection just like live continuous mode.
    use_car_gate = (
        (episode_controller is not None and vehicle_gate is not None)
        or bench_kind == "continuous"
        or (bench_kind is None and frigate_mode)
        or car_detections is not None
    )
    if bench_kind == "frigate":
        use_car_gate = False
    car_gate = vehicle_gate if use_car_gate else None
    CAR_MISS_LIMIT = 6  # consecutive vehicle-detection passes without a car → episode ends early
    if car_gate is None and use_car_gate:
        from modules.continuous.gates import VehicleGate
        vmodel = getattr(config, "continuous_vehicle_model", "rf-detr-nano-384-coco")
        vmodel = vmodel if isinstance(vmodel, str) and vmodel else "rf-detr-nano-384-coco"
        vobjects = getattr(config, "objects", None)
        if not isinstance(vobjects, (list, tuple, set)) or not vobjects:
            vobjects = None
        try:
            vconf = float(getattr(config, "continuous_vehicle_confidence", 0.5) or 0.5)
        except (TypeError, ValueError):
            vconf = 0.5
        car_gate = VehicleGate(
            model_name=vmodel,
            objects=vobjects,
            conf_thresh=vconf,
        )
    if car_gate is not None:
        car_interval = max(frame_skip, int((app_fps or 20.0) * 0.5))
    collect_reads = isinstance(stats, dict)
    stats = stats if collect_reads else {}
    raw_reads = []  # per-read tracking for the benchmark (only when stats requested)
    t_read = t_resize = t_predict = t_record_resize = t_car_gate = 0.0
    car_pending = None
    async_vehicle_gate = bool(async_car_gate and car_gate is not None and not event_id.startswith("test-"))
    resized_frames = 0
    t_first_read = None  # wall time of the first decoded frame
    t_first_record = None  # wall time when the clip recorder started writing
    rec_first_frame = None  # pipeline frame number of the first recorded frame
    rec_skip_deadline = 1.5  # never skip more than this many seconds of footage
    car_miss_streak = 0  # consecutive car-detection passes with no vehicle (continuous episodes)
    size_direction = None    # "entering"/"exiting" from the box size trend — keeps updating
    car_area_history = deque(maxlen=CAR_BOX_TREND_TICKS)  # ~2.5s of car box areas
    plate_area_history = deque(maxlen=CAR_BOX_TREND_TICKS)  # Frigate-bench fallback: plate box areas
    try:
        growth_ratio = float(getattr(config, "continuous_direction_growth", 15.0) or 15.0) / 100.0
    except (TypeError, ValueError):
        growth_ratio = CAR_BOX_GROWTH_RATIO
    direction_invert = bool(getattr(current_camera, "direction_invert", False))

    def _detection_frame(source):
        """Downscale to the detection resolution, but only for frames that need it."""
        nonlocal t_resize, resized_frames
        if resize_factor >= 1.0:
            return source
        t0 = time.perf_counter()
        scaled = cv2.resize(source, processing_resolution, interpolation=cv2.INTER_AREA)
        t_resize += time.perf_counter() - t0
        resized_frames += 1
        return scaled

    def _rec_resolution():
        rec_w = min(processing_resolution[0], 960)
        return (rec_w, int(processing_resolution[1] * rec_w / processing_resolution[0])) \
            if processing_resolution[0] > rec_w else processing_resolution

    def _ensure_recorder():
        """Create the clip writer on the first frame worth recording."""
        nonlocal recorder, recording, rec_res
        if recorder is not None:
            return
        rec_res = _rec_resolution()
        recorder = cv2.VideoWriter(rec_path, cv2.VideoWriter_fourcc(*"mp4v"), app_fps, rec_res)
        recording = recorder.isOpened()

    def _prepare_vehicle_frame(source):
        """Downscale the car-detector input to ~960px (the COCO model resizes
        to its own 384-512 input anyway) and detach it from the pipeline frame
        when it will be processed on a background thread."""
        vehicle_res = processing_resolution
        vehicle_frame = source
        if processing_resolution and processing_resolution[0] > 960:
            scale_v = 960 / processing_resolution[0]
            vehicle_res = (960, max(1, int(processing_resolution[1] * scale_v)))
            if (source.shape[1], source.shape[0]) != vehicle_res:
                vehicle_frame = cv2.resize(source, vehicle_res, interpolation=cv2.INTER_AREA)
        if async_vehicle_gate and vehicle_frame is source:
            vehicle_frame = source.copy()
        return vehicle_frame, vehicle_res

    def _apply_vehicle_result(detected, vehicle_res, launch_frame, priming_frame,
                              update_miss=True):
        """Apply one vehicle-detector result (sync or completed background)."""
        nonlocal current_car_boxes, car_miss_streak, size_direction
        boxes = _car_boxes(detected, vehicle_res, processing_resolution)
        current_car_boxes = boxes
        car_overlay_track[launch_frame] = boxes
        if boxes:
            # Direction from the box-size trend — works with no zones and no
            # plate reads. Only full-car ticks feed the trend; a clipped box at
            # the frame edge would fake entering/exiting as it slides in.
            if not car_box_clipped(boxes[0], processing_resolution):
                top, right, bottom, left, _ = boxes[0]
                car_area_history.append(max(1, (right - left) * (bottom - top)))
                verdict, ratio = car_box_direction(car_area_history, growth_ratio, direction_invert)
                if verdict and verdict != size_direction:
                    size_direction = verdict
                    update_event(config, event_id, direction=verdict)
                    logger.info(
                        f"[{event_id}] frame {launch_frame}: car box "
                        f"{ratio:.0%} over {CAR_BOX_TREND_TICKS} ticks — direction: {size_direction}"
                        f"{' (inverted)' if direction_invert else ''}")
        if update_miss and episode_controller is not None:
            # Primed approach frames predate the trigger: empty detections there
            # must not count toward the miss streak that ends the episode.
            if priming_frame or boxes:
                car_miss_streak = 0
            else:
                car_miss_streak += 1
                if car_miss_streak >= CAR_MISS_LIMIT:
                    logger.info(
                        f"[{event_id}] vehicle no longer detected for "
                        f"{CAR_MISS_LIMIT} passes — ending episode early "
                        f"(window cap not reached)")
                    return True
        if collect_reads:
            stats.setdefault("car_reads", []).extend([
                {
                    "frame": launch_frame,
                    "label": getattr(d, "label", "vehicle"),
                    "confidence": round(float(getattr(d, "confidence", 0) or 0), 3),
                    "box": [
                        getattr(getattr(d, "bounding_box", None), "x1", 0),
                        getattr(getattr(d, "bounding_box", None), "y1", 0),
                        getattr(getattr(d, "bounding_box", None), "x2", 0),
                        getattr(getattr(d, "bounding_box", None), "y2", 0),
                    ],
                }
                for d in (detected or [])
            ])
        return False

    def _drain_vehicle_result():
        """Wait for and apply a background vehicle-gate pass."""
        nonlocal car_pending, t_car_gate
        if car_pending is None:
            return False
        pending = car_pending
        thread = pending["thread"]
        thread.join(timeout=10)
        if thread.is_alive():
            return False
        car_pending = None
        holder = pending["result"]
        t_car_gate += holder.get("elapsed", 0.0)
        if holder.get("error") is not None:
            logger.warning(f"[{event_id}] vehicle detection failed: {holder['error']}")
        return _apply_vehicle_result(
            holder.get("detected") or [], pending["vehicle_res"],
            pending["frame"], pending["priming"],
            update_miss=pending.get("update_miss", True))
    try:
        event = get_event(config, event_id)
        vehicle_in_detection_zone = event.vehicle_in_detection_zone
        _load_plate_event_groups(config, event_id)

        frame_process_time = time.time()
        if prime_frames and initial_frame is not None and initial_frame is prime_frames[-1]:
            # some callers pass the trigger frame twice (last prime + initial)
            initial_frame = None
        pending_frame = initial_frame
        priming = False
        # the Event Window is a hard stop for controller-driven episodes: the
        # episode ends when the window expires, even mid-activity
        while (episode_controller.should_continue() if episode_controller
               else ((identified_flag and tail_on_identify) or vehicle_in_detection_zone == 1)):
            if cancel.is_requested(event_id):
                logger.info(f"[{event_id}] cancel requested — stopping early")
                cancelled = True
                break
            if time.time() - frame_process_time > config.detection_timeout_in_sec:
                logger.warning(f"Detection timeout {config.detection_timeout_in_sec} reached for event {event_id}, with frame skipping {frame_skip}, stopping processing")
                break

            if not episode_controller and time.time() - last_event_check > 10:
                last_event_check = time.time()
                event = get_event(config, event_id)
                vehicle_in_detection_zone = event.vehicle_in_detection_zone

            # collect a completed background vehicle-gate pass so the loop
            # never blocks on the slow COCO model
            if car_pending is not None and _drain_vehicle_result():
                break

            priming = False
            if prime_frames:
                # the pre-trigger approach frames come first, chronologically
                priming = True
                frame = prime_frames.pop(0)
                if t_first_read is None:
                    t_first_read = time.time()
            elif pending_frame is not None:
                frame = pending_frame
                pending_frame = None
            else:
                t0 = time.perf_counter()
                ret, frame = video_capture.read()
                t_read += time.perf_counter() - t0
                if not ret:
                    logger.info(f" [{event_id}] End of video stream reached.")
                    break
            if t_first_read is None:
                t_first_read = time.time()
            if episode_controller is not None:
                episode_controller.observe(frame)

            if event_id.startswith("test-upload"):
                progress.update(event_id, frame_count)

            frame_count += 1
            if frame_count == 1:
                width, height = frame_dimensions(frame)
                processing_resolution = _scaled_resolution(width, height, resize_factor)
                if event_id.startswith("test-upload"):
                    # debug upload: expose live progress (total frames are only
                    # known for file sources; live streams report 0)
                    progress.register(event_id, int(video_capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
                if (cap_w, cap_h) != (width, height):
                    logger.warning(
                        f"[{event_id}] CAP_PROP reported {cap_w}x{cap_h} but frames are "
                        f"{width}x{height} — using the decoded frame size"
                    )
            # Detection-sized copy is created only for frames that need it.
            detect_frame = None

            if car_detections is not None and frame_count == 1:
                current_car_boxes = _car_boxes(car_detections, (width, height), processing_resolution)
                car_overlay_track[frame_count] = current_car_boxes
            if car_gate is not None and frame_count > 1 and frame_count % car_interval == 0:
                if detect_frame is None:
                    detect_frame = _detection_frame(frame)
                if async_vehicle_gate:
                    # Run the vehicle detector off the inference loop; the next
                    # loop iteration collects the result and updates direction,
                    # overlay boxes and the car-miss streak in launch order.
                    if car_pending is None:
                        vehicle_frame, vehicle_res = _prepare_vehicle_frame(detect_frame)
                        holder = {}
                        def _run_vehicle_detect(vf=vehicle_frame, out=holder):
                            t0 = time.perf_counter()
                            try:
                                out["detected"] = car_gate.detect(vf)
                            except Exception as exc:
                                out["error"] = exc
                            out["elapsed"] = time.perf_counter() - t0
                        thread = threading.Thread(
                            target=_run_vehicle_detect, daemon=True,
                            name=f"vehicle-gate-{event_id}")
                        thread.start()
                        car_pending = {
                            "thread": thread, "result": holder, "frame": frame_count,
                            "vehicle_res": vehicle_res, "priming": priming,
                            "update_miss": True,
                        }
                else:
                    vehicle_frame, vehicle_res = _prepare_vehicle_frame(detect_frame)
                    car_detect_started = time.perf_counter()
                    detected = car_gate.detect(vehicle_frame)
                    t_car_gate += time.perf_counter() - car_detect_started
                    if _apply_vehicle_result(detected, vehicle_res, frame_count, priming):
                        break
                    if bench_kind == "continuous" and current_car_boxes:
                        snapshot = os.path.join(config.snapshots_path, f"{event_id}-car-{frame_count}.jpg")
                        cv2.imwrite(snapshot, detect_frame)

            rec_go = (
                frame_count > rec_skip
                or priming
                or (t_first_read is not None
                    and time.time() - t_first_read > rec_skip_deadline)
            )
            if rec_go:
                # skip the RTSP startup artifacts, but bound the skip by TIME:
                # 25 frames at a starved capture rate (3-5fps) is 5-8 SECONDS
                # of real footage dropped at the start of every clip
                if t_first_record is None:
                    t_first_record = time.time()
                _ensure_recorder()
                if rec_first_frame is None:
                    rec_first_frame = frame_count
            if recording and rec_go:
                source = detect_frame if detect_frame is not None else frame
                source_res = processing_resolution if detect_frame is not None else (width, height)
                if source_res != rec_res:
                    if rec_scratch is None or rec_scratch.shape[:2] != (rec_res[1], rec_res[0]):
                        rec_scratch = np.empty((rec_res[1], rec_res[0], 3), dtype=np.uint8)
                    t0 = time.perf_counter()
                    cv2.resize(source, rec_res, dst=rec_scratch, interpolation=cv2.INTER_AREA)
                    t_record_resize += time.perf_counter() - t0
                    rec_frame = rec_scratch
                else:
                    rec_frame = source
                recorder.write(rec_frame)
            if identified_flag and tail_on_identify:
                tail_frames += 1
                if tail_frames >= tail_limit:
                    logger.info(f"[{event_id}] post-identify tail complete — finishing event")
                    break
            if frame_count % frame_skip == 0:
                predictions += 1
                plate_detection_start = time.time()
                if detect_frame is None:
                    detect_frame = _detection_frame(frame)
                t0 = time.perf_counter()
                raw_alpr_results = alpr.predict(detect_frame)
                # log EVERY detection the model made, in or out of the zones —
                # full visibility for debugging zone-filter misses
                for result in raw_alpr_results or []:
                    score = ocr_confidence_value(result.ocr.confidence)
                    label = f"{result.ocr.text} ({score * 100:.0f}%)"
                    if camera_polygons:
                        anchor = vehicle_anchor(
                            getattr(result, "detection", result),
                            processing_resolution[0], processing_resolution[1],
                        )
                        zones = zones_at(anchor[0], anchor[1], camera_polygons) if anchor else []
                        where = (f"anchor ({anchor[0]:.2f}, {anchor[1]:.2f}) in zone {'/'.join(zones)}"
                                 if zones else
                                 (f"anchor ({anchor[0]:.2f}, {anchor[1]:.2f}) OUTSIDE all zones" if anchor
                                  else "anchor unavailable"))
                        logger.info(f"[{event_id}] frame {frame_count}: detection {label} — {where}")
                    else:
                        logger.info(f"[{event_id}] frame {frame_count}: detection {label}")
                alpr_results = raw_alpr_results
                if camera_polygons:
                    alpr_results = filter_plate_results(
                        alpr_results, camera_polygons,
                        processing_resolution[0], processing_resolution[1],
                        current_camera,
                    )
                predict_elapsed = time.perf_counter() - t0
                t_predict += predict_elapsed
                append_timings("alpr_process", predict_elapsed)
                # Frigate bench has no vehicle detector; infer direction from the
                # plate box size trend (growing = approaching, shrinking = leaving).
                if bench_kind == "frigate" and raw_alpr_results:
                    for result in raw_alpr_results:
                        bb = getattr(getattr(result, "detection", result), "bounding_box", None)
                        if bb is None:
                            continue
                        bx1 = int(getattr(bb, "x1", 0) or 0)
                        by1 = int(getattr(bb, "y1", 0) or 0)
                        bx2 = int(getattr(bb, "x2", 0) or 0)
                        by2 = int(getattr(bb, "y2", 0) or 0)
                        plate_box = (by1, bx2, by2, bx1, "plate")
                        if car_box_clipped(plate_box, processing_resolution):
                            continue
                        plate_area_history.append(max(1, (bx2 - bx1) * (by2 - by1)))
                        verdict, ratio = car_box_direction(plate_area_history, growth_ratio, direction_invert)
                        if verdict and verdict != size_direction:
                            size_direction = verdict
                            update_event(config, event_id, direction=verdict)
                            logger.info(
                                f"[{event_id}] frame {frame_count}: plate box "
                                f"{ratio:.0%} over {CAR_BOX_TREND_TICKS} ticks — direction: {size_direction}"
                                f"{' (inverted)' if direction_invert else ''}")
                        break
                results_process_start = time.time()
                if alpr_results and camera_polygons:
                    # the plate box anchor: fast-alpr nests the box under
                    # .detection.bounding_box, which is what vehicle_anchor reads
                    anchor = vehicle_anchor(
                        getattr(alpr_results[0], "detection", alpr_results[0]),
                        processing_resolution[0], processing_resolution[1],
                    )
                    if anchor:
                        entered_zones = list(dict.fromkeys(
                            list(entered_zones or [])
                            + zones_at(anchor[0], anchor[1], camera_polygons)
                        ))
                if alpr_results:
                    plate_found = 1
                    payloads = []
                    frame_matched = False
                    for result in alpr_results:
                        score = ocr_confidence_value(result.ocr.confidence)
                        label = f"{result.ocr.text} ({score * 100:.0f}%)"
                        payloads.append((
                            result.detection.bounding_box.y1,
                            result.detection.bounding_box.x2,
                            result.detection.bounding_box.y2,
                            result.detection.bounding_box.x1,
                            label,
                        ))
                        if collect_reads:
                            matched_plate, fuzzy_score = match_detected_plates(config, event_id, result.ocr.text, plates)
                            matched_number = None
                            if matched_plate and fuzzy_score and fuzzy_score >= (config.fuzzy_match or 0):
                                matched_number = matched_plate["number"]
                                frame_matched = True
                            raw_reads.append({
                                "frame": frame_count, "text": result.ocr.text,
                                "conf": f"{score * 100:.0f}%", "matched": matched_number,
                            })
                    overlay_track[frame_count] = payloads
                    if collect_reads and frame_matched:
                        stats["frames_matched_registered"] = stats.get("frames_matched_registered", 0) + 1
                    identified = process_results(config, event_id, alpr_results, plates, detect_frame, mqtt_client, camera_name,
                                                 event,  processing_resolution, processing_resolution, detected_at,
                                                 direction=size_direction, entered_zones=entered_zones)
                    if identified and tail_on_identify:
                        # detection stays on so the replay overlay keeps
                        # tracking the plate during the tail
                        identified_flag = True
                        if collect_reads:
                            stats["identified"] = 1
                        logger.info(f"[{event_id}] Registered plate identified — detection stays on for a {tail_limit}-frame tail")
                append_timings("process_results", time.time() - results_process_start)
    except Exception as e:
        logger.error(f"Something went wrong processing stream: {e}")
        raise RuntimeError(e)
    finally:
        if car_pending is not None:
            pending = car_pending
            car_pending = pending if pending.get("update_miss") else None
            # final pending pass: apply direction/overlay but do not extend the
            # miss streak after the loop has already stopped
            pending["update_miss"] = False
            if car_pending is not None:
                _drain_vehicle_result()
            car_pending = None
        if recorder is not None:
            recorder.release()
        if owns_capture and video_capture:
            video_capture.release()

        if event_id.startswith("test-upload"):
            try:
                progress.unregister(event_id)
            except Exception:
                pass
        if finalize_event:
            plate_event_groups.pop(event_id, None)
            for store_key in [k for k in plate_identified_store if k.startswith(f"{event_id}|")]:
                plate_identified_store.pop(store_key, None)
            # terminal state 2 = processed; never reset to 0, otherwise a later
            # Frigate update/end message for the same id would re-trigger this event
            update_event(config, event_id, event_processing=2, finished_at=datetime.now(),
                         plate_found=plate_found, direction=size_direction)

        # RTSP sources often misreport CAP_PROP_FPS (the recorded clip's
        # duration then lies); measure the real rate from the RECORDED span —
        # frame_count includes the rec_skip frames the recorder never wrote,
        # which would inflate the rate and time-compress the replay
        real_fps = app_fps
        try:
            rec_frames = max(0, frame_count - rec_skip)
            if t_first_record and rec_frames:
                elapsed = time.time() - t_first_record
                if elapsed > 0.5:
                    real_fps = rec_frames / elapsed
        except Exception:
            pass
        playback_fps = app_fps

        if stats is not None:
            stats.update({
                "frames": frame_count,
                "prediction_frames": predictions,
                "cancelled": cancelled,
                "t_read": t_read,
                "t_resize": t_resize,
                "resized_frames": resized_frames,
                "t_record_resize": t_record_resize,
                "t_predict": t_predict,
                "t_car_gate": t_car_gate,
                "raw_reads": raw_reads,
                "plate_found": plate_found,
                "overlay_track": overlay_track,
                "car_track": car_overlay_track,
                "real_fps": real_fps,
                "app_fps": app_fps,
                "rec_first_frame": rec_first_frame,
                "proc_res": processing_resolution or (0, 0),
                "source_res": (width, height),
                "resize_factor": resize_factor,
                "frame_skip": frame_skip,
                "direction": size_direction,
            })
            stats.update(alpr_timing_deltas(alpr_timing_start, snapshot_alpr(alpr)))

            try:
                from platebook.benchmark import benchmark_summary
                from platebook.metrics.store import save_event_metrics

                bench_timings, bench_assessment = benchmark_summary(
                    stats["app_fps"], stats["frames"], stats["prediction_frames"],
                    stats["t_read"], stats["t_resize"], stats["t_predict"],
                    time.time() - detection_start_time,
                    stats["resize_factor"], stats["frame_skip"],
                    stats["proc_res"], stats["source_res"],
                    resized_frames=stats["resized_frames"],
                    t_record_resize=stats["t_record_resize"],
                    t_detector=stats.get("t_detector", 0.0),
                    t_ocr=stats.get("t_ocr", 0.0),
                    detector_calls=stats.get("detector_calls", 0),
                    ocr_calls=stats.get("ocr_calls", 0),
                )
                fast_alpr = getattr(config, "fast_alpr", None)
                if event_id.startswith("test-upload-"):
                    event_type = "debug"
                elif episode_controller is not None:
                    # controller-driven episodes are continuous regardless of
                    # the event id (ids no longer carry a type prefix)
                    event_type = "continuous"
                elif event_id.startswith("continuous-"):
                    event_type = "continuous"
                else:
                    event_type = "frigate"
                save_event_metrics(
                    config, event_id,
                    getattr(config, "detection_mode", "continuous") or "continuous",
                    camera_name, detected_at, bench_timings, bench_assessment,
                    event_type=event_type,
                    models=getattr(config, "metrics_models_override", None) or {
                        "plate_detector_model": getattr(fast_alpr, "plate_detector_model", None),
                        "ocr_model": getattr(fast_alpr, "ocr_model", None),
                        "vehicle_model": getattr(config, "continuous_vehicle_model", None),
                    },
                    settings={
                        "debug_mode": debug_mode,
                        "detection_mode": getattr(config, "detection_mode", None),
                        "frame_skip": stats["frame_skip"],
                        "resize_factor": stats["resize_factor"],
                        "fuzzy_match": getattr(config, "fuzzy_match", None),
                        "detection_timeout_in_sec": getattr(config, "detection_timeout_in_sec", None),
                        "binary_sensor_reset_in_sec": getattr(config, "binary_sensor_reset_in_sec", None),
                        "schedular_interval_in_minutes": getattr(config, "schedular_interval_in_minutes", None),
                        "days_to_keep_media": getattr(config, "days_to_keep_media", None),
                        "continuous_motion_threshold": getattr(config, "continuous_motion_threshold", None),
                        "continuous_event_window_sec": getattr(config, "continuous_event_window_sec", None),
                        "continuous_retrigger_sec": getattr(config, "continuous_retrigger_sec", None),
                        "continuous_vehicle_confidence": getattr(config, "continuous_vehicle_confidence", None),
                        "continuous_direction_growth": getattr(config, "continuous_direction_growth", None),
                    },
                    extra={
                        "car_detections": stats.get("car_reads", []) if event_type == "debug" else [],
                        "raw_reads": stats.get("raw_reads", []) if event_type == "debug" else [],
                        "direction": stats.get("direction"),
                    },
                )
            except Exception as exc:
                logger.warning(f"[{event_id}] could not store event benchmark: {exc}")
        if finalize_event:
            # offline job — never in the live path. With read/car overlays: burn
            # the saved coordinates onto the LOCAL clip (frame-exact).
            if overlay_track or car_overlay_track:
                from modules.replay.overlay import burn_overlay_replay_local
                # the clip's first frame is the first frame written by the
                # recorder — variable now that the artifact skip is time-bounded
                burn_offset = (rec_first_frame - 1) if rec_first_frame is not None else rec_skip
                if event_id.startswith("test-"):
                    # synchronous: the debug result screen needs the replay ready
                    burn_overlay_replay_local(
                        config, event_id, overlay_track, playback_fps, processing_resolution,
                        frame_offset=burn_offset, car_track=car_overlay_track,
                        camera_name=camera_name,
                    )
                else:
                    pool = getattr(config, "replay_executor", None) or config.executor
                    pool.submit(
                        burn_overlay_replay_local, config, event_id, overlay_track,
                        playback_fps, processing_resolution, frame_offset=burn_offset,
                        car_track=car_overlay_track, camera_name=camera_name,
                    )
            elif recording:
                from modules.replay.overlay import convert_clip_to_webm
                if event_id.startswith("test-"):
                    convert_clip_to_webm(rec_path, out_fps=playback_fps)
                else:
                    pool = getattr(config, "replay_executor", None) or config.executor
                    pool.submit(convert_clip_to_webm, rec_path, playback_fps)


def process_stream(*args, **kwargs):
    """Bounded entry point: only a few episodes may hold frame buffers at once."""
    with _stream_slots:
        return _process_stream(*args, **kwargs)


def process_results(config: Config, event_id, results, plates, frame, mqtt_client, camera_name, event,
                    processing_resolution, original_resolution, detected_at, direction=None, entered_zones=None) -> bool:
    """Store one plate_event per physical plate, keeping the best OCR read.

    Similar reads (difflib >= 0.75) are treated as the same plate: the stored
    row is updated whenever a higher-confidence read arrives. Whether a read
    counts as a match against a registered plate is decided by config.fuzzy_match.
    Returns True when a read matched a registered plate above the threshold —
    the caller stops the stream loop at that point.
    """
    global plate_identified_store, plate_event_groups

    identified_any = False
    groups = plate_event_groups.get(event_id)
    if groups is None:
        groups = _load_plate_event_groups(config, event_id)
    entered_zones_list = list(entered_zones or [])
    zone_names = list(dict.fromkeys(
        [str(zone).strip() for zone in entered_zones_list if str(zone).strip()]
    ))

    for result in results:
        detected_plate = (result.ocr.text or "").strip()
        if not detected_plate:
            # A plate box without OCR text is not a readable plate — storing it
            # pollutes the list with empty "—" rows.
            continue
        score = ocr_confidence_value(result.ocr.confidence)
        confidence = f"{score * 100:.0f}%"
        label = f"{detected_plate} ({confidence})"

        left = result.detection.bounding_box.x1
        top = result.detection.bounding_box.y1
        right = result.detection.bounding_box.x2
        bottom = result.detection.bounding_box.y2

        matched_plate, fuzzy_score = match_detected_plates(config, event_id, detected_plate, plates)
        fuzzy_threshold = _fuzzy_threshold(config)
        eligible = (matched_plate is not None and fuzzy_score is not None
                    and fuzzy_threshold > 0 and fuzzy_score >= fuzzy_threshold)

        group = find_similar_plate_group(groups, detected_plate)
        is_new = group is None
        if is_new:
            anchor_id = _safe_stem(f"{event_id}-{detected_plate}")
            group = {"anchor_id": anchor_id, "text": detected_plate, "score": score,
                     "identified": False, "identified_at": None, "plate_id": None,
                     "fuzzy_score": 0, "status": "unmatched"}
            groups.append(group)
        else:
            anchor_id = group["anchor_id"]
        was_identified = group["identified"]
        better = score > group["score"]

        plate_snapshot_path = os.path.join(
            config.snapshots_path, f"{_safe_stem(anchor_id)}.jpg")
        mqtt_message_sent = 0
        status = group.get("status") or "unmatched"
        changed = False

        # Once a plate is identified, freeze its canonical text/match so later
        # OCR variants cannot mix fields from two different reads into one row.
        if was_identified:
            better = False

        if eligible and not was_identified:
            # This read becomes canonical: text, confidence, fuzzy_score and
            # plate_id all come from the SAME read.
            group["text"] = detected_plate
            group["score"] = score
            group["fuzzy_score"] = fuzzy_score
            group["plate_id"] = matched_plate["plate_id"]
            draw_annotations(frame, top, right, bottom, left, label, processing_resolution, original_resolution)
            cv2.imwrite(plate_snapshot_path, frame)
            changed = True
            better = False

            if matched_plate["enabled"] != 1:
                # A disabled plate never identifies or publishes, but we record
                # why so the UI can distinguish it from an unknown plate.
                status = "disabled"
                logger.info(
                    f"[{event_id}] Plate {detected_plate} matched disabled registered plate "
                    f"{matched_plate['number']} (score {fuzzy_score}) — not published"
                )
            else:
                status = "published" if notification_allowed(config, zone_names) else "zone_filtered"
                group["identified"] = True
                group["identified_at"] = datetime.now()
                identified_any = True
                logger.info(f"[{event_id}] Plate {detected_plate} matched registered plate {matched_plate['number']} (score {fuzzy_score})")
                matched_number = matched_plate["number"]
                # dedupe within THIS event only — every new event publishes again
                store_key = f"{event_id}|{matched_number}"
                if store_key not in plate_identified_store:
                    plate_identified_store[store_key] = True
                    if notification_allowed(config, zone_names):
                        mqtt_message_sent = 1
                        logger.debug(f"[{event_id}] Sending detection notification for matched plate {matched_number} with score {fuzzy_score}")
                        config.executor.submit(
                            send_detection_notification, config, event_id, mqtt_client, camera_name=camera_name,
                            detected_plate=detected_plate, matched_plate=matched_plate,
                            fuzzy_score=fuzzy_score, identified=True,
                            direction=direction,
                            entered_zones=zone_names, detected_at=detected_at,
                            identified_at=group["identified_at"], image_path=plate_snapshot_path)
                    else:
                        logger.debug(
                            f"[{event_id}] Notification for {matched_number} skipped by zone filter "
                            f"(zones: {zone_names})"
                        )
                else:
                    logger.debug(f"[{event_id}] Notification already sent for plate {matched_number}, skipping...")
            group["status"] = status
            config.executor.submit(update_plate, config, plate_id=group["plate_id"], last_seen_at=detected_at)
        elif (is_new or better) and not was_identified:
            # Canonical read changed — use this read's own fuzzy match so the
            # stored fuzzy_score/plate_id/status describe the stored text.
            group["score"] = score
            group["text"] = detected_plate
            group["fuzzy_score"] = fuzzy_score or 0
            group["plate_id"] = None
            status = "unmatched"
            group["status"] = status
            draw_annotations(frame, top, right, bottom, left, label, processing_resolution, original_resolution)
            cv2.imwrite(plate_snapshot_path, frame)
            changed = True
            logger.info(f"[{event_id}] Unknown plate {detected_plate} (confidence: {confidence})")

        if is_new:
            try:
                create_plate_event(
                    config, anchor_id, event_id=event_id, plate_id=group["plate_id"],
                    detected_plate=group["text"], fuzzy_score=group["fuzzy_score"],
                    confidence=f"{group['score'] * 100:.0f}%",
                    identified=1 if group["identified"] else 0,
                    identified_at=group["identified_at"], detected_at=detected_at,
                    mqtt_message_sent=mqtt_message_sent, status=status,
                    direction=direction,
                )
            except sqlite3.IntegrityError:
                # a converged variant chain still collided on the anchor id
                logger.warning(f"[{event_id}] plate_event {anchor_id} already exists, updating instead")
                update_plate_event(
                    config, anchor_id, plate_id=group["plate_id"], detected_plate=group["text"],
                    fuzzy_score=group["fuzzy_score"], confidence=f"{group['score'] * 100:.0f}%",
                    identified=1 if group["identified"] else 0, identified_at=group["identified_at"],
                    mqtt_message_sent=mqtt_message_sent or None, status=status,
                    direction=direction,
                )
        elif changed:
            update_plate_event(
                config, anchor_id, plate_id=group["plate_id"], detected_plate=group["text"],
                fuzzy_score=group["fuzzy_score"], confidence=f"{group['score'] * 100:.0f}%",
                identified=1 if group["identified"] else 0, identified_at=group["identified_at"],
                mqtt_message_sent=mqtt_message_sent or None, status=status,
                direction=direction,
            )

    return identified_any

def match_detected_plates(config:Config, event_id, ocr_plate, plates):
    match_detected_plate_start = time.time()
    if not plates:
        logger.info(f"[{event_id}] Skipping matching plates for {ocr_plate} because no saved Plates found")
        return None, None

    if not ocr_plate:
        logger.info(f"[{event_id}] Skipping matching Plates because no plate detected")
        return None, None

    if _fuzzy_threshold(config) <= 0:
        logger.info(f"[{event_id}] Skipping fuzzy matching because fuzzy_match value is 0")
        return None, None

    matched_plate, fuzzy_score = None, 0
    for plate in plates:
        seq = difflib.SequenceMatcher(a=str(ocr_plate).lower(), b=str(plate['number']).lower())
        if seq.ratio() > fuzzy_score:
            fuzzy_score = round(seq.ratio(), 2)
            matched_plate = plate
    logger.debug(f"[{event_id}] Best matched plate for detected plate {ocr_plate} is {matched_plate['number'] if matched_plate else None} with fuzzy score {fuzzy_score}")
    append_timings("match_detected_plates", time.time() - match_detected_plate_start)
    return matched_plate, fuzzy_score
