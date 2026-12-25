"""Continuous RTSP detection mode for setups without Frigate.

A capped pool of camera workers watches each configured RTSP stream. The
cheap MotionGate spots movement, a COCO vehicle detector confirms it, and only
then does the existing ALPR pipeline run — publishing results over MQTT to
Home Assistant exactly like Frigate-driven events do.
"""
import json
import threading
import time
import types
from collections import deque
from datetime import datetime

import cv2
import numpy as np

from platebook.video.helpers import initialize_video
from platebook.logger import setup_logger
from modules.status.detection import set_detection_error, clear_detection_error

from modules.configuration.settings import Config
from modules.continuous.gates import MotionGate, VehicleGate
from modules.mqtt.receiver import create_publisher_client, get_publisher_connection
from modules.services.event_service import claim_event, create_event, update_event
from modules.detection.pipeline import (
    plate_event_groups,
    plate_identified_store,
    polygon_zone_sequence,
    process_stream,
)
from platebook.zones import filter_vehicle_detections, iou

logger = setup_logger(__name__)

CONFIRM_FRAMES = 3       # inspect the last few frames, not just the triggering one
CONFIRM_MIN_HITS = 2     # at least two of them must contain a vehicle
CONFIRM_RETRY_SEC = 0.5  # don't re-run the detector on every frame while waiting
CONFIRM_MAX_ATTEMPTS = 12  # a pending older than this is stale — ambient motion keeps it alive, the minted trigger is long gone
CONFIRM_MAX_AGE_SEC = 60  # pendings also expire by age: confirm attempts stop when motion quiets, but the pending must not outlive its trigger by minutes/hours
CAMERA_RECHECK_SEC = 5  # how often a standing-by watcher re-checks a disabled camera


def _banner(text):
    """Loud, easy-to-scan markers for the detection lifecycle in the logs."""
    dashes = "-" * 40
    return f"{dashes} {text} {dashes}"
CONFIRM_MAX_WIDTH = 960  # confirmation frames are downscaled before buffering
REC_SKIP = 25            # matches stream_process: first frames are RTSP artifacts


def _confirmation_frame(frame):
    """Small copy for the confirmation deque.

    At 4K, three buffered frames cost ~75 MB per camera. RF-DETR resizes to
    384 internally, so a ~960px copy is plenty for vehicle confirmation.
    """
    height, width = frame.shape[:2]
    if width <= CONFIRM_MAX_WIDTH:
        return frame
    scale = CONFIRM_MAX_WIDTH / width
    return cv2.resize(frame, (CONFIRM_MAX_WIDTH, int(height * scale)), interpolation=cv2.INTER_AREA)


class ContinuousWatcher:
    def __init__(self, config: Config):
        self.config = config
        self._stop = threading.Event()
        self._threads = []
        self.mqtt_client = None
        self.sessions = {}  # camera name -> sliding event session
        self._retrigger_until = {}  # camera name -> monotonic time new episodes are blocked until
        self._watched = set()  # camera names that already have a watcher thread
        self._thread_progress = {}  # camera name -> last monotonic time the loop advanced
        self._stall_reported = {}  # camera name -> monotonic time of the last stall warning
        self.vehicle_gate = VehicleGate(
            model_name=getattr(config, "continuous_vehicle_model", "rf-detr-nano-384-coco"),
            objects=getattr(config, "objects", None),
            conf_thresh=getattr(config, "continuous_vehicle_confidence", 0.5),
        )
        # two detector hits in the buffered frames confirm an episode (fixed):
        # one marginal detection — a corner sliver, a single-frame flash — can
        # no longer start an event; real cars are detected on most attempts
        self.confirm_hits = 2
        # warm the vehicle detector at startup so the first episode doesn't
        # pay the ~2.7s onnxruntime model load
        if not self.vehicle_gate._failed:
            threading.Thread(target=self.vehicle_gate.detect,
                             args=(np.zeros((720, 1280, 3), np.uint8),),
                             daemon=True, name="vehicle-gate-warmup").start()

    def start(self):
        destination = str(getattr(self.config, "destination_type", "mqtt") or "mqtt").strip().lower()
        if destination != "webhook":
            threading.Thread(target=self._connect_mqtt, daemon=True, name="mqtt-publisher").start()
        cfg = self.config
        logger.info(
            "[continuous] tuning: motion_threshold=%s, vehicle_conf=%s, "
            "moving_px=%s, event_window=%s, retrigger_sec=%s",
            getattr(cfg, "continuous_motion_threshold", 150),
            getattr(cfg, "continuous_vehicle_confidence", 0.5),
            getattr(cfg, "continuous_moving_px", 600),
            getattr(cfg, "continuous_event_window_sec", 30),
            getattr(cfg, "continuous_retrigger_sec", 60),
        )
        cameras = [
            cam for cam in (self.config.cameras or [])
            if cam.rtsp_url
        ]
        if not cameras:
            logger.warning("Continuous mode enabled but no camera has an rtsp_url")
            return
        for camera in cameras:
            self._watched.add(camera.name)
            thread = threading.Thread(target=self._watch_camera, args=(camera,), daemon=True,
                                      name=f"watch-{camera.name}")
            self._threads.append(thread)
        active = [c for c in cameras if c.enabled]
        standby = [c for c in cameras if not c.enabled]
        streams = ", ".join(
            f"{c.name} -> {c.rtsp_url}" + ("" if c.enabled else " (disabled — standing by)")
            for c in cameras
        )
        logger.info(_banner("continuous detection starting"))
        logger.info(
            f"Continuous detection started: {len(active)} active camera(s), "
            f"{len(standby)} standing by: {streams}"
        )
        for thread in self._threads:
            thread.start()
        # cameras added while running (Settings UI) get a thread within seconds
        threading.Thread(target=self._supervise_cameras, daemon=True,
                         name="camera-supervisor").start()
        threading.Thread(target=self._watch_stalls, daemon=True,
                         name="watcher-watchdog").start()

    def stop(self):
        logger.info(_banner("continuous detection stopped"))
        self._finalize_sessions()
        self._stop.set()
        if self.mqtt_client is not None:
            try:
                self.mqtt_client.loop_stop()
                self.mqtt_client.disconnect()
            except Exception:
                pass

    def _finalize_sessions(self):
        for camera_name in list(self.sessions):
            self._finalize_session(camera_name)

    def _finish_session(self, camera_name, session):
        """Close the event row once. The session object stays in the map so a
        later trigger inside the window reuses the ID without reprocessing."""
        if session.get("finalized"):
            return
        session["finalized"] = True
        event_id = session["event_id"]
        stats = session.get("stats") or {}
        duration = ""
        started = session.get("started_at")
        if started:
            duration = f"{time.monotonic() - started:.1f}s, "
        replay_track = session.get("replay_track") or {}
        logger.info(
            f"[{camera_name}] event {event_id} closed — {duration}"
            f"{stats.get('frames', 0)} frames, {len(replay_track)} frames with detections, "
            f"plate_found={session.get('plate_found', 0)}"
        )
        update_event(self.config, event_id, event_processing=2,
                     finished_at=datetime.now(), plate_found=session.get("plate_found", 0))
        plate_event_groups.pop(event_id, None)
        polygon_zone_sequence.pop(event_id, None)
        for store_key in [k for k in plate_identified_store if k.startswith(f"{event_id}|")]:
            plate_identified_store.pop(store_key, None)

        replay_track = session.get("replay_track") or {}
        car_track = session.get("car_track") or {}
        stats = session.get("stats") or {}
        if not (replay_track or car_track):
            return
        try:
            from modules.replay.overlay import burn_overlay_replay_local
            args = (self.config, event_id, replay_track,
                    stats.get("real_fps") or 20.0,
                    stats.get("proc_res") or (960, 540))
            # the clip's first recorded frame is variable (the artifact skip is
            # time-bounded) — map the overlay track onto where the clip starts
            rec_first = stats.get("rec_first_frame")
            kwargs = {"frame_offset": (rec_first - 1) if rec_first else REC_SKIP,
                      "car_track": car_track}
            executor = getattr(self.config, "replay_executor", None) or getattr(self.config, "executor", None)
            if executor is not None:
                executor.submit(burn_overlay_replay_local, *args, **kwargs)
            else:
                burn_overlay_replay_local(*args, **kwargs)
        except Exception as e:
            logger.error(f"[{camera_name}] overlay replay failed for {event_id}: {e}")

    def _finalize_session(self, camera_name):
        session = self.sessions.pop(camera_name, None)
        if session:
            self._finish_session(camera_name, session)

    def _connect_mqtt(self):
        connection = get_publisher_connection(self.config)
        server = connection["server"]
        port = int(connection["port"] or 1883)
        while not self._stop.is_set():
            try:
                client = create_publisher_client(self.config)
            except Exception as e:
                logger.warning(f"Continuous mode MQTT client setup failed ({e}), retrying in 10 seconds")
                self._stop.wait(10)
                continue
            try:
                client.connect(server, port)
                client.loop_start()
                self.mqtt_client = client
                logger.info(f"Continuous mode MQTT publisher connected to {server}:{port}")
                return
            except Exception as e:
                logger.warning(f"Continuous mode MQTT connect failed ({e}), retrying in 10 seconds")
                self._stop.wait(10)

    def _current_camera(self, name):
        """The camera's live config state (edits replace the Camera objects,
        so the reference a thread started with goes stale)."""
        for cam in (self.config.cameras or []):
            if cam.name == name:
                return cam
        return None

    def _supervise_cameras(self):
        """Spawn watcher threads for cameras added while running — the
        Settings UI can add cameras live, no restart needed. Removed or
        renamed cameras stand down inside their own loop."""
        while not self._stop.is_set():
            for cam in (self.config.cameras or []):
                if cam.rtsp_url and cam.name and cam.name not in self._watched:
                    self._watched.add(cam.name)
                    thread = threading.Thread(target=self._watch_camera, args=(cam,),
                                              daemon=True, name=f"watch-{cam.name}")
                    thread.start()
                    self._threads.append(thread)
                    logger.info(_banner(f"[{cam.name}] camera added — detection starting"))
            self._stop.wait(CAMERA_RECHECK_SEC)

    def _watch_stalls(self):
        """Watchdog: when a watcher thread stops advancing, log it WITH its
        current stack — a silent freeze used to eat whole log windows (the
        29-minute hole during the 18:01 car) and nobody could tell where it
        blocked."""
        import sys
        import traceback
        while not self._stop.is_set():
            self._stop.wait(30)
            if self._stop.is_set():
                return
            now = time.monotonic()
            frames_map = sys._current_frames()
            for name, last in list(self._thread_progress.items()):
                if now - last < 60:
                    self._stall_reported.pop(name, None)
                    continue
                if now - self._stall_reported.get(name, 0) < 300:
                    continue  # already warning — re-report every 5 minutes
                self._stall_reported[name] = now
                stuck = None
                for thread in threading.enumerate():
                    if thread.name == f"watch-{name}":
                        stuck = frames_map.get(thread.ident)
                stack = "".join(traceback.format_stack(stuck)[-8:]) if stuck else "(thread not found)"
                logger.error(
                    f"[{name}] WATCHDOG: watcher thread has not advanced for "
                    f"{now - last:.0f}s — current stack:\n{stack}"
                )

    def _watch_camera(self, camera):
        """Resilient outer loop: open the stream, run the read loop, and
        recover from crashes instead of letting the thread die silently."""
        try:
            strong_px = int(float(getattr(self.config, "continuous_moving_px", 600) or 600))
        except (TypeError, ValueError):
            strong_px = None
        gate = MotionGate(
            threshold=getattr(self.config, "continuous_motion_threshold", 150),
            session_window_sec=getattr(self.config, "continuous_event_window_sec", 30),
            strong_px=strong_px,
        )
        session_window = float(getattr(self.config, "continuous_event_window_sec", 30) or 30)
        detection_timeout = float(getattr(self.config, "detection_timeout_in_sec", 120) or 120)

        name = camera.name
        standing_by = False
        while not self._stop.is_set():
            # camera settings are edited live: re-read the camera state every
            # iteration so a disabled camera stands down and a re-enabled one
            # starts again without an app restart
            current = self._current_camera(name)
            if current is None or not current.enabled:
                if not standing_by:
                    logger.info(_banner(f"[{name}] detection STOP (camera disabled)"))
                    standing_by = True
                self._stop.wait(CAMERA_RECHECK_SEC)
                continue
            camera = current
            if standing_by:
                logger.info(_banner(f"[{name}] detection START"))
                standing_by = False
            try:
                capture = initialize_video(self.config, camera)[0]
            except Exception as e:
                logger.error(f"[{camera.name}] continuous mode cannot open stream: {e}")
                set_detection_error(f"{camera.name}: cannot open camera stream ({e})")
                self._stop.wait(5)
                continue
            clear_detection_error()
            logger.info(_banner(f"[{camera.name}] detection START"))

            try:
                self._read_camera(camera, gate, session_window, detection_timeout, capture)
            except Exception as e:
                # a dead watcher thread used to vanish silently — log it and recover
                logger.error(f"[{camera.name}] watch loop crashed: {e}", exc_info=True)
                set_detection_error(f"{camera.name}: watch loop crashed ({e})")
            finally:
                capture.release()
                gate.reset()

    def _read_camera(self, camera, gate, session_window, detection_timeout, capture):
        """Inner loop for one connected stream; returns when the stream ends."""
        recent_frames = deque(maxlen=CONFIRM_FRAMES)
        last_confirm_attempt = 0.0
        first_motion_time = None
        confirm_attempts = 0
        pending_event_id = None
        was_in_motion = False

        try:
            moving_px = max(0, int(float(getattr(self.config, "continuous_moving_px", 600) or 0)))
        except (TypeError, ValueError):
            moving_px = 600

        polygons = getattr(camera, "polygons", None) or []
        crop_dims = ["—"]  # last confirm-attempt crop size, set by the closure

        def _vehicle_boxes_in_zones(frame, bbox_small=None):
            """Confirm a vehicle is present (inside the zone polygons) and
            return its normalized box(es) with labels;
            (found, boxes, raw_count, labels, raw_labels) where raw_count
            counts detections before the zone filter (the polygons can eat
            reads when the car's anchor leaves the zone) and raw_labels are
            the labels of ALL detections, in-zone or not.

            Frigate-style motion crops: when the motion gate supplies the
            changed-pixel region, the detector runs on a padded crop of it
            (fewer pixels, objects effectively zoomed) and the coordinates
            are remapped back to the full frame."""
            fh, fw = frame.shape[:2]
            crop, origin = frame, (0, 0)
            if bbox_small:
                x0, y0, x1, y1 = bbox_small
                sx, sy = fw / 160.0, fh / 90.0
                pw, ph = (x1 - x0) * sx, (y1 - y0) * sy
                # pad generously: objects straddle the motion edge, and a
                # minimum size keeps tiny blobs from over-zooming the model
                px = max(pw * 0.4, fw * 0.2)
                py = max(ph * 0.4, fh * 0.2)
                cx0 = max(0, int(x0 * sx - px))
                cy0 = max(0, int(y0 * sy - py))
                cx1 = min(fw, int(x1 * sx + px))
                cy1 = min(fh, int(y1 * sy + py))
                if cx1 - cx0 > 8 and cy1 - cy0 > 8:
                    crop = frame[cy0:cy1, cx0:cx1]
                    origin = (cx0, cy0)
                    crop_dims[0] = f"{cx1 - cx0}x{cy1 - cy0}"
                else:
                    crop_dims[0] = "full"
            ch, cw = crop.shape[:2]

            def remap(detection):
                """Detection coords are in crop pixels — build a copy in
                full-frame pixels so the zone filter sees the right space."""
                box = getattr(detection, "bounding_box", None)
                if box is None:
                    return detection
                return types.SimpleNamespace(
                    label=getattr(detection, "label", None),
                    confidence=getattr(detection, "confidence", None),
                    bounding_box=types.SimpleNamespace(
                        x1=origin[0] + float(getattr(box, "x1", 0) or 0),
                        y1=origin[1] + float(getattr(box, "y1", 0) or 0),
                        x2=origin[0] + float(getattr(box, "x2", 0) or 0),
                        y2=origin[1] + float(getattr(box, "y2", 0) or 0),
                    ),
                )

            detections = self.vehicle_gate.detect(crop)
            raw_labels = [
                f"{str(getattr(d, 'label', '?') or '?')}@"
                f"({(origin[0] + float(getattr(getattr(d, 'bounding_box', None), 'x1', 0) or 0) + float(getattr(getattr(d, 'bounding_box', None), 'x2', 0) or 0)) / 2 / fw:.2f},"
                f"{(origin[1] + float(getattr(getattr(d, 'bounding_box', None), 'y1', 0) or 0) + float(getattr(getattr(d, 'bounding_box', None), 'y2', 0) or 0)) / 2 / fh:.2f})"
                for d in (detections or [])
            ]
            raw_count = len(detections or [])
            if getattr(self.vehicle_gate, "_failed", False):
                return True, [], raw_count, [], raw_labels
            remapped = [remap(d) for d in (detections or [])]
            kept = filter_vehicle_detections(remapped, polygons, fw, fh, camera)
            boxes, labels = [], []
            for d in kept:
                box = getattr(d, "bounding_box", None)
                if box is None:
                    continue
                boxes.append((
                    float(getattr(box, "x1", 0)) / fw,
                    float(getattr(box, "y1", 0)) / fh,
                    float(getattr(box, "x2", 0)) / fw,
                    float(getattr(box, "y2", 0)) / fh,
                ))
                labels.append(
                    f"{getattr(d, 'label', '?')} {float(getattr(d, 'confidence', 0) or 0):.2f}")
            return bool(boxes), boxes, raw_count, labels, raw_labels

        session = None
        parked_box = None  # a car that was already identified and may still be parked
        while not self._stop.is_set():
            ret, frame = capture.read()
            if not ret:
                logger.warning(_banner(f"[{camera.name}] stream ended — reconnecting"))
                self._stop.wait(2)
                return

            gate.observe(frame)
            now = time.monotonic()
            in_motion = gate.motion_detected
            if in_motion and not was_in_motion:
                # one line per motion episode: the observed magnitude and the
                # bars it is judged against (for threshold calibration)
                logger.info(
                    f"[{camera.name}] motion {gate.moving_magnitude()}px detected "
                    f"(arm threshold {getattr(gate, 'threshold', '?')}px, moving bar {moving_px}px)"
                )
            was_in_motion = in_motion
            if in_motion and first_motion_time is None:
                # mint the pending episode when the motion is strong AND
                # recent: a majority of the last frames must be above the
                # moving bar. A single-frame flicker / IR exposure jump never
                # mints; a fast car seen on 2 of the last 3 frames does — the
                # all-3-frames rule missed cars on a CPU-starved capture loop.
                if not gate.motion_recently_strong(moving_px):
                    continue
                first_motion_time = now
                # the episode id is minted at first motion so every log line in
                # the trigger chain is tagged with it
                pending_event_id = f"{camera.name}-{int(time.time() * 1000)}"
                logger.info(f"[{pending_event_id}] motion detected ({gate.moving_magnitude()}px) — waiting for vehicle confirmation")

            # a pending trigger expires by AGE, not just by failed attempts:
            # confirm attempts stop when the motion goes quiet but the pending
            # would otherwise sit stale for hours and fire on unrelated motion
            if pending_event_id and first_motion_time and now - first_motion_time > CONFIRM_MAX_AGE_SEC:
                pending_event_id = None
                first_motion_time = None
                confirm_attempts = 0
                logger.info(f"[{camera.name}] pending trigger expired ({CONFIRM_MAX_AGE_SEC}s old) — dropped")

            session = self.sessions.get(camera.name)
            if session:
                if session.get("finalized"):
                    # the event was already closed (the Event Window hard stop
                    # or the identify path) — release the session so the next
                    # confirmed trigger starts a fresh event
                    self.sessions.pop(camera.name, None)
                    session = None
                else:
                    # One event at a time. While a session exists, keep
                    # observing, but do not evaluate triggers or re-arm —
                    # the running episode ends at the Event Window hard stop.
                    continue

            if gate.rearm():
                logger.info(f"[{camera.name}] motion gate re-armed — detection ready")
                pending_event_id = None
                confirm_attempts = 0
            recent_frames.append((_confirmation_frame(frame), gate.motion_bbox()))
            self._thread_progress[camera.name] = time.monotonic()

            if not (gate.can_trigger() and pending_event_id):
                # the expensive vehicle detector only runs once sustained
                # motion minted a pending trigger — noise that merely crosses
                # the arm threshold never reaches it (this is what makes a
                # low arm threshold affordable)
                continue

            if (len(recent_frames) < self.confirm_hits
                    or now - last_confirm_attempt < CONFIRM_RETRY_SEC):
                continue
            last_confirm_attempt = now
            confirm_attempts += 1
            attempt_start = time.perf_counter()
            hits = 0
            boxes_now = []
            raw_seen = 0
            raw_labels = []
            labels_now = []
            for recent, bbox_small in reversed(recent_frames):
                # newest frame first: the car is most likely still there, so
                # the 2-hit confirm completes after fewer detector passes
                found, boxes, raw, labels, rlabels = _vehicle_boxes_in_zones(recent, bbox_small)
                raw_seen += raw
                raw_labels.extend(rlabels)
                if found:
                    hits += 1
                    boxes_now.extend(boxes)
                    labels_now.extend(labels)
                    if hits >= self.confirm_hits:
                        # enough confirmation — don't spend detector passes on
                        # the remaining buffered frames (confirm_hits is fixed
                        # at 1, so this usually saves 2 of 3 passes)
                        break
            attempt_ms = (time.perf_counter() - attempt_start) * 1000
            best = getattr(self.vehicle_gate, "last_best_conf", 0.0) or 0.0
            tag = pending_event_id or camera.name
            moving = gate.moving_magnitude()
            if boxes_now:
                # a vehicle is present inside the zone polygons right now —
                # tracked so the parked-car/re-trigger logic can see occupancy
                gate.last_vehicle_in_zone = now

            try:
                moving_px = max(0, int(float(getattr(self.config, "continuous_moving_px", 600) or 0)))
            except (TypeError, ValueError):
                moving_px = 600

            confirmed = hits >= self.confirm_hits
            if not confirmed:
                # visible at INFO so every failed confirmation is explainable
                try:
                    thresh = f"{float(self.vehicle_gate.conf_thresh):.2f}"
                except (TypeError, ValueError):
                    thresh = "?"
                if not boxes_now and raw_seen == 0:
                    parked_box = None  # the zone is clear — any next car is a new visit
                if confirm_attempts >= CONFIRM_MAX_ATTEMPTS:
                    # stale pending: the motion that minted it is long gone and
                    # ambient motion (wind, rain) keeps the gate armed — a
                    # marginal detection 80s later must not confirm it
                    pending_age = now - first_motion_time if first_motion_time else 0
                    pending_event_id = None
                    first_motion_time = None
                    confirm_attempts = 0
                    logger.info(
                        f"[{camera.name}] confirm gave up after {CONFIRM_MAX_ATTEMPTS} attempts "
                        f"({pending_age:.0f}s) — trigger dropped"
                    )
                elif moving < moving_px:
                    # the scene went static while a trigger was pending: the
                    # "motion" was noise — cancel the pending trigger
                    pending_event_id = None
                    first_motion_time = None
                    confirm_attempts = 0
                    logger.info(f"[{camera.name}] scene went static ({moving}px < {moving_px}px) — trigger cancelled")
                else:
                    logger.info(
                        f"[{tag}] confirm attempt {confirm_attempts}: no vehicle "
                        f"({hits}/{self.confirm_hits} in zone, {raw_seen} raw detections"
                        f"{': ' + ', '.join(raw_labels) if raw_labels else ''}, "
                        f"moving {moving}px, best confidence {float(best):.2f} < {thresh}, "
                        f"crop {crop_dims[0]}, took {attempt_ms:.0f} ms)"
                    )
                continue

            # the same car that just parked in front of the camera must not
            # spawn another episode; a new position (car left/returned) may
            if parked_box is not None and boxes_now:
                overlap = max((iou(b, parked_box) for b in boxes_now), default=0.0)
                if overlap > 0.5:
                    logger.info(
                        f"[{tag}] vehicle box overlaps the parked car (IoU {overlap:.2f}) — no new episode"
                    )
                    continue

            # instrument the trigger chain: how long from first motion to a
            # confirmed vehicle, and how many detector attempts it took
            confirm_span = now - first_motion_time if first_motion_time else 0.0
            if boxes_now:
                parked_box = boxes_now[0]
            how = (f"{confirm_attempts} confirm attempt(s), last attempt {attempt_ms:.0f} ms, "
                   f"box {tuple(round(v, 2) for v in boxes_now[0]) if boxes_now else '—'}, "
                   f"{labels_now[0] if labels_now else '—'}, "
                   f"sustained {gate.sustained_magnitude()}px, crop {crop_dims[0]}")
            trigger = f"{how} — {confirm_span:.1f}s after motion"
            logger.info(
                f"[{tag}] vehicle confirmed — {trigger}"
            )

            # a recently identified plate blocks a NEW episode for a while (a
            # parked car). The check must run before the event/session is
            # created — a blocked trigger that already created its event would
            # leave an orphan session wedging this camera's loop
            try:
                retrigger = max(0, int(float(getattr(self.config, "continuous_retrigger_sec", 60) or 0)))
            except (TypeError, ValueError):
                retrigger = 60
            if retrigger > 0 and now < self._retrigger_until.get(camera.name, 0):
                logger.info(f"[{tag}] re-trigger blocked for {retrigger}s after the last identification")
                continue

            event_id = pending_event_id or f"{camera.name}-{int(time.time() * 1000)}"
            create_event(self.config, event_id, 1, json.dumps({
                "type": "continuous", "camera": camera.name, "trigger": trigger,
            }))
            update_event(self.config, event_id, camera_name=camera.name)
            claim_event(self.config, event_id)
            session = {
                "event_id": event_id,
                "started_at": now, "finalized": False,
                "identified": False, "plate_found": 0,
                "replay_track": {}, "car_track": {}, "stats": {},
            }
            self.sessions[camera.name] = session

            gate.start_episode()
            car_detections = self.vehicle_gate.detect(frame)
            if polygons:
                height, width = frame.shape[:2]
                car_detections = filter_vehicle_detections(car_detections, polygons, width, height, camera)
            logger.info(f"[{camera.name}] vehicle confirmed — processing episode {event_id}")
            try:
                process_stream(
                    self.config, event_id, camera, camera.name,
                    datetime.now(), time.time(), self.mqtt_client,
                    capture=capture, episode_controller=gate, initial_frame=frame,
                    finalize_event=False, replay_track=session["replay_track"],
                    car_track=session["car_track"], car_detections=car_detections,
                    stats=session["stats"], vehicle_gate=self.vehicle_gate,
                )
                stats = session["stats"]
                if stats.get("identified"):
                    session["identified"] = True
                session["plate_found"] = max(
                    session["plate_found"], 1 if stats.get("plate_found") else 0,
                )
                # the episode ended (the Event Window hard stop, the tail, or
                # the clip ending) — finalize the event unconditionally
                self._finish_session(camera.name, session)
                self.sessions.pop(camera.name, None)
                # a car that stays parked must not re-trigger a stream of
                # new episodes: block new EPISODES for a while after an
                # identified one (the vehicle tracking keeps running)
                if session["identified"] and retrigger > 0:
                    gate.finish()
                    self._retrigger_until[camera.name] = now + retrigger
            except Exception as e:
                logger.error(f"[{event_id}] episode failed: {e}")
                # a lingering unfinalized session wedges the camera loop
                # (one event at a time) — always close it
                self._finish_session(camera.name, session)
                self.sessions.pop(camera.name, None)
            finally:
                recent_frames.clear()
                first_motion_time = None
                confirm_attempts = 0
                pending_event_id = None
