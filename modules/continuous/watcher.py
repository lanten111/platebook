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
import os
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
    process_stream,
)
from platebook.zones import filter_vehicle_detections, iou

logger = setup_logger(__name__)

CAMERA_RECHECK_SEC = 5  # how often a standing-by watcher re-checks a disabled camera


def _banner(text):
    """Loud, easy-to-scan markers for the detection lifecycle in the logs."""
    dashes = "-" * 40
    return f"{dashes} {text} {dashes}"
MQTT_RETRY_SEC = 30     # backoff between publisher connect attempts
REC_SKIP = 25            # matches stream_process: first frames are RTSP artifacts
PREROLL_FRAMES = 15      # pre-trigger frames primed into the episode (approach ALPR + clip)
DETECT_INTERVAL_SEC = 1.0  # Frigate-style cadence: one vehicle-model pass per second during motion
CONFIRM_INTERVAL_SEC = 0.3  # second-pass spacing while a candidate is pending — the hunt cadence
                            # would cost a fast car its confirmation (it can leave the zone in ~1s)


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
        # the vehicle model runs at a fixed cadence while motion is fresh
        # (Frigate-style); tests set this to 0 for an instant cadence
        self.detect_interval = DETECT_INTERVAL_SEC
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
            "event_window=%s, retrigger_sec=%s, detect_interval=%ss",
            getattr(cfg, "continuous_motion_threshold", 20),
            getattr(cfg, "continuous_vehicle_confidence", 0.5),
            getattr(cfg, "continuous_event_window_sec", 30),
            getattr(cfg, "continuous_retrigger_sec", 60),
            self.detect_interval,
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
        car_track = session.get("car_track") or {}
        stats = session.get("stats") or {}
        logger.info(
            f"[{camera_name}] event {event_id} closed — {duration}"
            f"{stats.get('frames', 0)} frames, {len(replay_track)} frames with detections, "
            f"plate_found={session.get('plate_found', 0)}"
        )
        update_event(self.config, event_id, event_processing=2,
                     finished_at=datetime.now(), plate_found=session.get("plate_found", 0))
        plate_event_groups.pop(event_id, None)
        for store_key in [k for k in plate_identified_store if k.startswith(f"{event_id}|")]:
            plate_identified_store.pop(store_key, None)
        if not (replay_track or car_track):
            return
        try:
            from modules.replay.overlay import burn_overlay_replay_local
            # the replay must play in real time: neither the source's fps
            # metadata nor the loop's own rate estimate is trustworthy (both
            # drift) — measure the rate from the ACTUAL clip: its frame count
            # over the event's wall duration
            real_rate = stats.get("real_fps") or 20.0
            try:
                clip_path = os.path.join(self.config.clips_path, f"{event_id}.mp4")
                cap = cv2.VideoCapture(clip_path)
                clip_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                cap.release()
                wall = time.monotonic() - session.get("started_at", time.monotonic())
                if clip_frames and wall > 1:
                    real_rate = clip_frames / wall
            except Exception:
                pass
            args = (self.config, event_id, replay_track,
                    real_rate,
                    stats.get("proc_res") or (960, 540))
            # the clip's first recorded frame is variable (the artifact skip is
            # time-bounded) — map the overlay track onto where the clip starts
            rec_first = stats.get("rec_first_frame")
            kwargs = {"frame_offset": (rec_first - 1) if rec_first else REC_SKIP,
                      "car_track": car_track, "camera_name": camera_name}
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
        from platebook.setup_check import setup_needed
        while not self._stop.is_set():
            if setup_needed(self.config):
                # Setup mode: don't spam connection attempts while the user is
                # still entering the broker/camera/plate settings.
                if self._stop.wait(MQTT_RETRY_SEC):
                    return
                continue
            connection = get_publisher_connection(self.config)
            server = connection["server"]
            port = int(connection["port"] or 1883)
            try:
                client = create_publisher_client(self.config)
            except Exception as e:
                logger.warning(f"Continuous mode MQTT client setup failed ({e}), retrying in {MQTT_RETRY_SEC} seconds")
                if self._stop.wait(MQTT_RETRY_SEC):
                    return
                continue
            try:
                client.connect(server, port)
                client.loop_start()
                self.mqtt_client = client
                logger.info(f"Continuous mode MQTT publisher connected to {server}:{port}")
                return
            except Exception as e:
                logger.warning(f"Continuous mode MQTT connect failed ({e}), retrying in {MQTT_RETRY_SEC} seconds")
                if self._stop.wait(MQTT_RETRY_SEC):
                    return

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
        gate = MotionGate(
            threshold=getattr(self.config, "continuous_motion_threshold", 20),
            session_window_sec=getattr(self.config, "continuous_event_window_sec", 30),
        )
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
                self._thread_progress[name] = time.monotonic()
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
                self._thread_progress[name] = time.monotonic()
                self._stop.wait(5)
                continue
            clear_detection_error()
            logger.info(_banner(f"[{camera.name}] detection START"))

            try:
                self._read_camera(camera, gate, capture)
            except Exception as e:
                # a dead watcher thread used to vanish silently — log it and recover
                logger.error(f"[{camera.name}] watch loop crashed: {e}", exc_info=True)
                set_detection_error(f"{camera.name}: watch loop crashed ({e})")
            finally:
                capture.release()
                gate.reset()

    def _read_camera(self, camera, gate, capture):
        """Inner loop for one connected stream; returns when the stream ends.

        Frigate-style chain: the cheap motion gate runs on every frame and the
        vehicle model only exists while motion is fresh (one pass per detect
        interval). Two consecutive in-zone detections start the episode — the
        pre-trigger frames ride along so the ALPR reads the approach."""
        preroll = deque(maxlen=PREROLL_FRAMES)
        last_detect = 0.0
        consec_hits = 0
        was_in_motion = False

        polygons = getattr(camera, "polygons", None) or []
        crop_dims = ["—"]  # last detection crop size, set by the closure
        last_box = None    # the confirmed/candidate vehicle box, for the same-car dedup
        dedup_logged = False
        prime_frames = None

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

        def _full_frame_validation(frame):
            """Second confirmation on the same 960px-wide frame the pipeline
            will see. Crop-zoomed detections can be marginal false positives
            (night reflections/foliage); reject triggers when the whole frame
            detector finds no in-zone vehicle at all.

            Returns None when the detector is unavailable (fail open) or the
            list of kept detections.
            """
            fh, fw = frame.shape[:2]
            vframe = frame
            vw, vh = fw, fh
            if fw > 960:
                scale = 960 / float(fw)
                vw, vh = 960, max(1, int(fh * scale))
                vframe = cv2.resize(frame, (vw, vh), interpolation=cv2.INTER_AREA)
            detections = self.vehicle_gate.detect(vframe)
            if getattr(self.vehicle_gate, "_failed", False):
                return None
            if polygons:
                detections = filter_vehicle_detections(
                    detections or [], polygons, vw, vh, camera)
            return list(detections or [])

        session = None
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
                # arm bar it is judged against
                logger.info(
                    f"[{camera.name}] motion {gate.moving_magnitude()}px detected "
                    f"(threshold {getattr(gate, 'threshold', '?')}px)"
                )
            was_in_motion = in_motion
            self._thread_progress[camera.name] = now

            # keep the last few frames so the episode can ALPR the approach —
            # RAW frames: the episode mixes these with the live capture frames,
            # and the recorder locks its resolution at the first frame, so a
            # size mismatch here would silently drop every live frame.
            # Only buffer while motion is active: keeping 15 full-res raw
            # frames during quiet periods wastes 150+ MB at 1440p, and the
            # pre-trigger approach starts moving at the first motion frame.
            quiet = (not in_motion and consec_hits == 0
                     and camera.name not in self.sessions)
            if quiet:
                preroll.clear()
            preroll.append(frame)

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

            # Frigate-style: the vehicle model exists only while motion is
            # fresh, at a fixed cadence — zero detector time on a quiet scene.
            # A PENDING candidate gets its second pass on the fast confirm
            # interval instead of the hunt cadence: the 2-hit rule still holds
            # for cars that cross the zone in under a second. min() keeps a
            # test instant-cadence (detect_interval 0) instant.
            if not in_motion:
                # a lone candidate must not survive the motion episode and
                # combine with a hit minutes later as "2 consecutive"
                consec_hits = 0
                continue
            pending = consec_hits > 0
            interval = min(CONFIRM_INTERVAL_SEC, self.detect_interval) if pending else self.detect_interval
            if now - last_detect < interval:
                continue
            last_detect = now
            attempt_start = time.perf_counter()
            found, boxes, raw_count, labels, raw_labels = _vehicle_boxes_in_zones(
                frame, gate.motion_bbox())
            attempt_ms = (time.perf_counter() - attempt_start) * 1000

            if found:
                if consec_hits == 0 and last_box is not None:
                    # a NEW candidate: when it is the same vehicle as the last
                    # episode (a car parked in view, slow street traffic), it
                    # must not start another one. The box clears when a pass
                    # sees the spot empty, so a car that leaves and returns
                    # starts fresh.
                    overlap = max((iou(b, last_box) for b in boxes), default=0.0)
                    if overlap > 0.5:
                        last_box = boxes[0]
                        if not dedup_logged:
                            logger.info(
                                f"[{camera.name}] same vehicle as the recent episode "
                                f"(IoU {overlap:.2f}) — no new episode")
                            dedup_logged = True
                        continue
                consec_hits += 1
                if boxes:
                    last_box = boxes[0]
            else:
                if consec_hits:
                    logger.info(
                        f"[{camera.name}] vehicle candidate lost — no labeled vehicle "
                        f"on the next pass ({raw_count} raw detections"
                        f"{': ' + ', '.join(raw_labels) if raw_labels else ''})")
                consec_hits = 0
                if raw_count == 0:
                    last_box = None  # the spot is seen empty — any next car is a new visit
                continue

            if consec_hits < 2:
                logger.info(
                    f"[{camera.name}] vehicle candidate {labels[0] if labels else '—'} "
                    f"box {tuple(round(v, 2) for v in boxes[0]) if boxes else '—'}, "
                    f"crop {crop_dims[0]} — waiting for a second confirmation")
                continue

            consec_hits = 0
            trigger = (f"2 consecutive vehicle detections, {labels[0] if labels else '—'}, "
                       f"box {tuple(round(v, 2) for v in boxes[0]) if boxes else '—'}, "
                       f"crop {crop_dims[0]}")
            logger.info(f"[{camera.name}] vehicle confirmed — {trigger}")

            # a recently identified plate blocks a NEW episode for a while (a
            # parked car)
            try:
                retrigger = max(0, int(float(getattr(self.config, "continuous_retrigger_sec", 60) or 0)))
            except (TypeError, ValueError):
                retrigger = 60
            if retrigger > 0 and now < self._retrigger_until.get(camera.name, 0):
                logger.info(f"[{camera.name}] re-trigger blocked for {retrigger}s after the last identification")
                continue

            validation = _full_frame_validation(frame)
            if validation is not None and not validation:
                logger.info(
                    f"[{camera.name}] vehicle confirmation rejected — full-frame "
                    f"check found no vehicle (crop {crop_dims[0]})")
                continue

            event_id = f"{camera.name}-{int(time.time() * 1000)}"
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
            # the validation frame's boxes are in downscaled coordinates; the
            # pipeline car gate will seed the overlay track on the next frame
            car_detections = None
            prime_frames = list(preroll)
            preroll.clear()
            if prime_frames:
                car_detections = None  # the primed frames predate this detection
            logger.info(f"[{camera.name}] processing episode {event_id} — priming {len(prime_frames)} pre-trigger frames")
            try:
                process_stream(
                    self.config, event_id, camera, camera.name,
                    datetime.now(), time.time(), self.mqtt_client,
                    capture=capture, episode_controller=gate,
                    initial_frame=None if prime_frames else frame,
                    finalize_event=False, replay_track=session["replay_track"],
                    car_track=session["car_track"], car_detections=car_detections,
                    stats=session["stats"], vehicle_gate=self.vehicle_gate,
                    prime_frames=prime_frames, async_car_gate=True,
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
                preroll.clear()
                if prime_frames:
                    prime_frames.clear()
                prime_frames = None
                consec_hits = 0
