"""Cheap gating helpers for the no-Frigate continuous detection mode."""
import threading
import time
from collections import deque

import cv2
import numpy as np

from platebook.logger import setup_logger

logger = setup_logger(__name__)


class MotionGate:
    """Frame-difference motion detector with episode inactivity handling.

    ``observe`` is deliberately cheap: a 160x90 grayscale, blurred diff. The
    expensive YOLO / ALPR work is only started once this gate reports motion.
    """

    def __init__(self, threshold=150, inactivity_sec=3, session_window_sec=30, cooldown_sec=5, size=(160, 90),
                 strong_px=None):
        self.threshold = int(threshold)
        self.inactivity_sec = float(inactivity_sec)
        self.session_window_sec = float(session_window_sec)
        self.cooldown_sec = float(cooldown_sec)
        self.size = size
        self.strong_px = int(strong_px) if strong_px is not None else self.threshold
        self._previous = None
        self._last_motion = 0.0
        self._last_strong_motion = 0.0
        self._last_episode = 0.0
        self._armed = True
        self._cooldown_until = 0.0
        self._recent_magnitude = deque(maxlen=3)

    def observe(self, frame):
        # During an active episode the pipeline only needs the hard session
        # window; motion observation resumes when the watcher takes the stream
        # back. Skipping the per-frame resize/diff here removes a full-res
        # image pass from every inference loop iteration.
        if not self._armed and getattr(self, "_episode_started", None) is not None:
            return self.motion_detected
        # Motion only needs a coarse 160x90 view. Resize BEFORE converting to
        # gray: a full 2560x1440 BGR->gray conversion every frame was a large
        # share of the watcher/inference-loop CPU for zero added motion detail.
        if frame.ndim == 3:
            small = cv2.resize(frame, self.size, interpolation=cv2.INTER_LINEAR)
            small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        else:
            small = cv2.resize(frame, self.size, interpolation=cv2.INTER_LINEAR)
        small = cv2.GaussianBlur(small, (5, 5), 0)
        if self._previous is not None:
            diff = cv2.absdiff(small, self._previous)
            _, changed = cv2.threshold(diff, 18, 255, cv2.THRESH_BINARY)
            magnitude = int(cv2.countNonZero(changed))
            self._recent_magnitude.append(magnitude)
            if magnitude:
                ys, xs = np.nonzero(changed)
                # where the motion is, in small-frame coords — the confirm
                # detector crops to this region (Frigate-style motion crops)
                self._motion_bbox = (
                    int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
            else:
                self._motion_bbox = None
            if magnitude >= self.threshold:
                self._last_motion = time.monotonic()
            if magnitude >= self.strong_px:
                self._last_strong_motion = time.monotonic()
        self._previous = small
        return self.motion_detected

    def motion_bbox(self):
        """The changed-pixel bounding box of the last observed frame, in the
        small motion-view coordinate space — None when nothing changed."""
        return getattr(self, "_motion_bbox", None)

    def moving_magnitude(self):
        """Largest changed-pixel count over the recent frames — how much is
        actually moving. A parked car + sensor noise stays low; a driving
        car spikes into the thousands."""
        return max(self._recent_magnitude) if self._recent_magnitude else 0

    def sustained_magnitude(self):
        """Smallest of the recent magnitudes: strong motion must persist
        across the last frames. A single-frame IR exposure jump / decode
        glitch spikes once and is gone — a driving car stays strong for
        many consecutive frames."""
        return min(self._recent_magnitude) if self._recent_magnitude else 0

    def motion_recently_strong(self, bar, needed=2):
        """True when at least `needed` of the recent frames were above `bar`.

        The strict all-3-frames sustained check assumes the capture loop is
        fast enough to see a car on several consecutive frames — but when
        the loop is CPU-starved (multiple cameras), a fast car may exist in
        only 1-2 captured frames and would never mint. Requiring a majority
        of the recent frames still rejects single-frame flicker."""
        return sum(1 for m in self._recent_magnitude if m >= bar) >= needed

    @property
    def last_motion(self):
        """Monotonic timestamp of the last detected motion."""
        return self._last_motion

    @property
    def motion_detected(self):
        """Short window: was motion seen recently enough to trigger?"""
        return (time.monotonic() - self._last_motion) <= self.inactivity_sec

    def should_continue(self):
        """Hard stop: the episode runs at most Event Window seconds from its
        start, regardless of ongoing activity."""
        started = getattr(self, "_episode_started", None)
        if started is None:
            return True
        return (time.monotonic() - started) <= self.session_window_sec

    def can_trigger(self):
        return self._armed and self.motion_detected and self.cooldown_passed()

    def block_until(self, t):
        """Hold triggers off until a monotonic time (e.g. after a vehicle was
        identified, so a stationary car doesn't re-trigger immediately)."""
        self._cooldown_until = max(self._cooldown_until, t)

    def cooldown_passed(self):
        return (time.monotonic() - self._last_episode) >= self.cooldown_sec

    def start_episode(self):
        self._last_motion = time.monotonic()
        self._episode_started = time.monotonic()
        self._armed = False

    def finish(self):
        """Start the cooldown when the event session closes, not when it starts."""
        self._last_episode = time.monotonic()

    def rearm(self):
        """Re-arm once motion has gone quiet. Returns True when it re-armed."""
        if not self._armed and not self.motion_detected:
            self._armed = True
            return True
        return False

    def reset(self):
        self._previous = None
        self._last_motion = 0.0
        self._last_episode = 0.0
        self._motion_bbox = None
        self._armed = True


class VehicleGate:
    """Confirms that motion was caused by a vehicle, Frigate-style, using the
    COCO object detector already provided by open-image-models (onnxruntime).

    The model is loaded lazily, so only continuous mode pays for it.
    """

    def __init__(self, model_name="rf-detr-nano-384-coco", objects=None, conf_thresh=0.5):
        self.model_name = model_name
        self.objects = set(objects or ["car", "motorcycle", "bus", "truck"])
        self.conf_thresh = float(conf_thresh)
        self.last_best_conf = 0.0
        self._detector = None
        self._failed = False
        self._lock = threading.Lock()

    def _get_detector(self):
        if self._failed:
            return None
        if self._detector is None:
            try:
                from open_image_models.detection.factory import create_detector
                from platebook.runtime.onnx import build_sess_options

                self._detector = create_detector(
                    self.model_name,
                    conf_thresh=self.conf_thresh,
                    sess_options=build_sess_options(),
                )
                logger.info(f"Loaded vehicle detector {self.model_name}")
            except Exception as e:
                logger.warning(f"Vehicle detector unavailable ({e}); falling back to motion-only gating")
                self._failed = True
                return None
        return self._detector

    def detect(self, frame):
        """Return all COCO detections for a frame (empty list on failure).

        ``last_best_conf`` keeps the best vehicle-label confidence seen on the
        last call (before thresholding) so callers can explain a miss.
        """
        self.last_best_conf = 0.0
        try:
            with self._lock:
                detector = self._get_detector()
                if detector is None:
                    return []
                results = detector.predict(frame)
        except Exception as e:
            logger.warning(f"Vehicle detection failed: {e}")
            return []
        if not isinstance(results, (list, tuple)):
            return []
        kept = []
        for result in results:
            label = getattr(result, "label", None)
            confidence = getattr(result, "confidence", 0) or 0
            if label in self.objects:
                self.last_best_conf = max(self.last_best_conf, float(confidence))
                if confidence >= self.conf_thresh:
                    kept.append(result)
        return kept

    def vehicle_detected(self, frame):
        results = self.detect(frame)
        if self._failed:
            return True
        return bool(results)
