"""Continuous RTSP detection mode for setups without Frigate.

A capped pool of camera workers watches each configured RTSP stream. The
cheap MotionGate spots movement, a COCO vehicle detector confirms it, and only
then does the existing ALPR pipeline run — publishing results over MQTT to
Home Assistant exactly like Frigate-driven events do.
"""
import json
import threading
import time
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
        self.vehicle_gate = VehicleGate(
            model_name=getattr(config, "continuous_vehicle_model", "rf-detr-nano-384-coco"),
            objects=getattr(config, "objects", None),
            conf_thresh=getattr(config, "continuous_vehicle_confidence", 0.5),
        )
        # how many of the buffered confirmation frames must contain a vehicle
        # (1 = fastest confirmation, higher = fewer false episodes)
        try:
            self.confirm_hits = max(1, min(int(getattr(config, "continuous_confirm_hits", 1) or 1), CONFIRM_FRAMES))
        except (TypeError, ValueError):
            self.confirm_hits = 1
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
            "[continuous] tuning: motion_threshold=%s, confirm_hits=%s, vehicle_conf=%s, "
            "moving_px=%s, retrigger_sec=%s, inactivity=%s, event_window=%s, cooldown=%s, "
            "sweep=%s, max_cameras=%s",
            getattr(cfg, "continuous_motion_threshold", 500),
            self.confirm_hits,
            getattr(cfg, "continuous_vehicle_confidence", 0.5),
            getattr(cfg, "continuous_moving_px", 600),
            getattr(cfg, "continuous_retrigger_sec", 60),
            getattr(cfg, "continuous_inactivity_sec", 3),
            getattr(cfg, "continuous_event_window_sec", 30),
            getattr(cfg, "continuous_cooldown_sec", 5),
            getattr(cfg, "continuous_sweep_interval_sec", 0),
            getattr(cfg, "continuous_max_cameras", 3),
        )
        cameras = [
            cam for cam in (self.config.cameras or [])
            if cam.enabled and cam.rtsp_url
        ][:max(1, int(getattr(self.config, "continuous_max_cameras", 3) or 3))]
        if not cameras:
            logger.warning("Continuous mode enabled but no enabled camera has an rtsp_url")
            return
        for camera in cameras:
            thread = threading.Thread(target=self._watch_camera, args=(camera,), daemon=True,
                                      name=f"watch-{camera.name}")
            thread.start()
            self._threads.append(thread)
        streams = ", ".join(f"{c.name} -> {c.rtsp_url}" for c in cameras)
        logger.info(f"Continuous detection started for {len(cameras)} camera(s): {streams}")

    def stop(self):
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
        logger.info(f"[{camera_name}] event {event_id} closed — ignoring further motion for this visit")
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
            kwargs = {"frame_offset": REC_SKIP, "car_track": car_track}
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

    def _watch_camera(self, camera):
        """Resilient outer loop: open the stream, run the read loop, and
        recover from crashes instead of letting the thread die silently."""
        gate = MotionGate(
            threshold=getattr(self.config, "continuous_motion_threshold", 500),
            inactivity_sec=getattr(self.config, "continuous_inactivity_sec", 3),
            session_window_sec=getattr(self.config, "continuous_event_window_sec", 30),
            cooldown_sec=getattr(self.config, "continuous_cooldown_sec", 5),
            strong_px=getattr(self.config, "continuous_moving_px", 600),
        )
        session_window = float(getattr(self.config, "continuous_event_window_sec", 30) or 30)
        detection_timeout = float(getattr(self.config, "detection_timeout_in_sec", 120) or 120)
        sweep_interval = int(getattr(self.config, "continuous_sweep_interval_sec", 0) or 0)

        while not self._stop.is_set():
            try:
                capture = initialize_video(self.config, camera)[0]
            except Exception as e:
                logger.error(f"[{camera.name}] continuous mode cannot open stream: {e}")
                set_detection_error(f"{camera.name}: cannot open camera stream ({e})")
                self._stop.wait(5)
                continue
            clear_detection_error()

            try:
                self._read_camera(camera, gate, session_window, detection_timeout, sweep_interval, capture)
            except Exception as e:
                # a dead watcher thread used to vanish silently — log it and recover
                logger.error(f"[{camera.name}] watch loop crashed: {e}", exc_info=True)
                set_detection_error(f"{camera.name}: watch loop crashed ({e})")
            finally:
                capture.release()
                gate.reset()

    def _read_camera(self, camera, gate, session_window, detection_timeout, sweep_interval, capture):
        """Inner loop for one connected stream; returns when the stream ends."""
        recent_frames = deque(maxlen=CONFIRM_FRAMES)
        last_confirm_attempt = 0.0
        last_sweep = time.monotonic()
        first_motion_time = None
        confirm_attempts = 0
        pending_event_id = None

        try:
            moving_px = max(0, int(float(getattr(self.config, "continuous_moving_px", 600) or 0)))
        except (TypeError, ValueError):
            moving_px = 600

        polygons = getattr(camera, "polygons", None) or []

        def _vehicle_boxes_in_zones(frame):
            """Confirm a vehicle is present (inside the zone polygons) and
            return its normalized box(es); (found, boxes, raw_count) where
            raw_count counts detections before the zone filter (the polygons
            can eat reads when the car's anchor leaves the zone)."""
            if not polygons:
                detections = self.vehicle_gate.detect(frame)
                if getattr(self.vehicle_gate, "_failed", False):
                    return True, [], len(detections or [])
                boxes = []
                for d in (detections or []):
                    box = getattr(d, "bounding_box", None)
                    if box is None:
                        continue
                    height, width = frame.shape[:2]
                    boxes.append((
                        float(getattr(box, "x1", 0)) / width,
                        float(getattr(box, "y1", 0)) / height,
                        float(getattr(box, "x2", 0)) / width,
                        float(getattr(box, "y2", 0)) / height,
                    ))
                return bool(boxes), boxes, len(boxes)
            detections = self.vehicle_gate.detect(frame)
            raw_count = len(detections or [])
            if getattr(self.vehicle_gate, "_failed", False):
                return True, [], raw_count
            height, width = frame.shape[:2]
            kept = filter_vehicle_detections(detections, polygons, width, height, camera)
            boxes = []
            for d in kept:
                box = getattr(d, "bounding_box", None)
                if box is None:
                    continue
                boxes.append((
                    float(getattr(box, "x1", 0)) / width,
                    float(getattr(box, "y1", 0)) / height,
                    float(getattr(box, "x2", 0)) / width,
                    float(getattr(box, "y2", 0)) / height,
                ))
            return bool(boxes), boxes, raw_count

        session = None
        parked_box = None  # a car that was already identified and may still be parked
        while not self._stop.is_set():
            ret, frame = capture.read()
            if not ret:
                logger.warning(f"[{camera.name}] stream ended; reopening in 2 seconds")
                self._stop.wait(2)
                return

            gate.observe(frame)
            now = time.monotonic()
            if gate.motion_detected and first_motion_time is None:
                # mint the pending episode only when the motion is strong
                # enough to be a moving object: sensor noise on a parked car
                # fires the threshold too, but never the moving bar
                if gate.moving_magnitude() < moving_px:
                    continue
                first_motion_time = now
                # the episode id is minted at first motion so every log line in
                # the trigger chain is tagged with it
                pending_event_id = f"continuous-{camera.name}-{int(time.time() * 1000)}"
                logger.info(f"[{pending_event_id}] motion detected ({gate.moving_magnitude()}px) — waiting for vehicle confirmation")

            session = self.sessions.get(camera.name)
            if session:
                last_activity = gate.last_strong_motion
                vehicle_seen = getattr(gate, "last_vehicle_in_zone", None)
                if vehicle_seen and vehicle_seen > last_activity:
                    last_activity = vehicle_seen
                if now - last_activity > session_window:
                    logger.info(f"[{session['event_id']}] event window expired — finalizing")
                    self._finalize_session(camera.name)
                    session = None
                    recent_frames.clear()
                    gate.finish()
                    first_motion_time = None
                    confirm_attempts = 0
                    pending_event_id = None
                else:
                    # One event at a time. Any motion inside the sliding
                    # window belongs to this session: keep observing, but
                    # do not evaluate triggers, vehicles, or re-arm.
                    continue

            if gate.rearm():
                logger.info(f"[{camera.name}] motion gate re-armed — detection ready")
                pending_event_id = None
                confirm_attempts = 0
            recent_frames.append(_confirmation_frame(frame))

            sweep_due = (
                sweep_interval > 0
                and now - last_sweep >= sweep_interval
                and gate.cooldown_passed()
            )
            if sweep_due:
                last_sweep = now

            if not (gate.can_trigger() or sweep_due):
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
            for recent in recent_frames:
                found, boxes, raw = _vehicle_boxes_in_zones(recent)
                raw_seen += raw
                if found:
                    hits += 1
                    boxes_now.extend(boxes)
            attempt_ms = (time.perf_counter() - attempt_start) * 1000
            best = getattr(self.vehicle_gate, "last_best_conf", 0.0) or 0.0
            tag = pending_event_id or camera.name
            moving = gate.moving_magnitude()
            if boxes_now:
                # a vehicle is present inside the zone polygons right now —
                # this keeps the event session alive (see the expiry checks)
                gate.last_vehicle_in_zone = now

            try:
                moving_px = max(0, int(float(getattr(self.config, "continuous_moving_px", 600) or 0)))
            except (TypeError, ValueError):
                moving_px = 600

            confirmed = hits >= self.confirm_hits
            # night/day equalizer: when the vehicle detector can't see anything
            # (IR footage), strong motion counts as the confirmation instead
            motion_confirmed = not confirmed and hits == 0 and moving >= moving_px
            if not confirmed and not motion_confirmed:
                # visible at INFO so every failed confirmation is explainable
                try:
                    thresh = f"{float(self.vehicle_gate.conf_thresh):.2f}"
                except (TypeError, ValueError):
                    thresh = "?"
                if not boxes_now and raw_seen == 0:
                    parked_box = None  # the zone is clear — any next car is a new visit
                if moving < moving_px:
                    # the scene went static while a trigger was pending: the
                    # "motion" was noise — cancel the pending trigger
                    pending_event_id = None
                    first_motion_time = None
                    confirm_attempts = 0
                    logger.info(f"[{camera.name}] scene went static ({moving}px < {moving_px}px) — trigger cancelled")
                else:
                    logger.info(
                        f"[{tag}] confirm attempt {confirm_attempts}: no vehicle "
                        f"({hits}/{self.confirm_hits} in zone, {raw_seen} raw detections, "
                        f"moving {moving}px, best confidence {float(best):.2f} < {thresh}, "
                        f"took {attempt_ms:.0f} ms)"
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
            how = (f"motion {moving}px (vehicle detector saw nothing)"
                   if motion_confirmed else
                   f"{confirm_attempts} confirm attempt(s), last attempt {attempt_ms:.0f} ms, "
                   f"box {tuple(round(v, 2) for v in boxes_now[0]) if boxes_now else '—'}")
            logger.info(
                f"[{tag}] vehicle confirmed — {how}, "
                f"{confirm_span:.1f}s after first motion"
            )

            if session:
                event_id = session["event_id"]
            else:
                event_id = pending_event_id or f"continuous-{camera.name}-{int(time.time() * 1000)}"
                create_event(self.config, event_id, 1, json.dumps({
                    "type": "continuous", "camera": camera.name,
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
            # a recently identified plate blocks a NEW episode for a while (a
            # parked car), but the tracking above keeps running so the session
            # stays alive while the car is still in the zone
            try:
                retrigger = max(0, int(float(getattr(self.config, "continuous_retrigger_sec", 60) or 0)))
            except (TypeError, ValueError):
                retrigger = 60
            if retrigger > 0 and now < self._retrigger_until.get(camera.name, 0):
                logger.info(f"[{tag}] re-trigger blocked for {retrigger}s after the last identification — tracking continues")
                continue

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
                # Close the event as soon as detection is done (or the hard
                # timeout is reached). The session stays for ID reuse only.
                if session["identified"] or (now - session["started_at"]) >= detection_timeout:
                    self._finish_session(camera.name, session)
                    # a car that stays parked must not re-trigger a stream of
                    # new episodes: block new EPISODES for a while after an
                    # identified one (the vehicle tracking keeps running)
                    if session["identified"] and retrigger > 0:
                        gate.finish()
                        self._retrigger_until[camera.name] = now + retrigger
            except Exception as e:
                logger.error(f"[{event_id}] episode failed: {e}")
            finally:
                recent_frames.clear()
                first_motion_time = None
                confirm_attempts = 0
                pending_event_id = None
