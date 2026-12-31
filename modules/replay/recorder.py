"""Full-rate clip recorders for live episodes.

The episode's inference loop blocks on ALPR / vehicle detection; recording
inline from that loop drops the stream from ~15fps to ~6fps, making replays
choppy. SharedCaptureRecorder keeps reading the episode's already-open capture
on a background thread, writes every frame at full rate and hands the newest
frame to inference together with its exact clip frame index. Primed approach
frames are written first, so the clip continues seamlessly into live footage
and overlay coordinates land on the recorded frame. DedicatedRecorder (its own
RTSP connection) is kept for standalone use/tests.
"""
import threading
import time

import cv2

from platebook.logger import setup_logger

logger = setup_logger(__name__)


class DedicatedRecorder:
    def __init__(self, rtsp_url, path, resolution, prime_frames, fps_hint=15.0):
        self.rtsp_url = rtsp_url
        self.path = path
        self.resolution = resolution
        self.prime_frames = list(prime_frames)
        self.fps_hint = fps_hint
        self.fps = fps_hint
        self.stop_event = threading.Event()
        self.frames_written = 0
        self.started_at = None
        self.thread = threading.Thread(
            target=self._run, daemon=True, name="episode-recorder")

    def _write(self, writer, frame):
        if (frame.shape[1], frame.shape[0]) != self.resolution:
            frame = cv2.resize(frame, self.resolution, interpolation=cv2.INTER_AREA)
        writer.write(frame)
        self.frames_written += 1

    def _run(self):
        cap = cv2.VideoCapture(self.rtsp_url)
        try:
            if not cap.isOpened():
                logger.warning(f"dedicated recorder could not open {self.rtsp_url}")
                return
            self.fps = cap.get(cv2.CAP_PROP_FPS) or self.fps_hint
            writer = cv2.VideoWriter(
                self.path, cv2.VideoWriter_fourcc(*"mp4v"), self.fps, self.resolution)
            if not writer.isOpened():
                logger.warning(f"dedicated recorder could not open writer {self.path}")
                return
            try:
                self.started_at = time.time()
                for prime in self.prime_frames:
                    self._write(writer, prime)
                while not self.stop_event.is_set():
                    ret, frame = cap.read()
                    if not ret:
                        break
                    self._write(writer, frame)
            finally:
                writer.release()
        finally:
            cap.release()

    def start(self):
        self.started_at = time.time()
        self.thread.start()

    def stop(self, timeout=5.0):
        self.stop_event.set()
        self.thread.join(timeout)
        logger.info(f"dedicated recorder wrote {self.frames_written} frames at {self.fps:.1f}fps")


class SharedCaptureRecorder:
    """Full-rate clip recorder sharing an already-open capture.

    Continuous episodes hand the watcher's live capture to the pipeline at
    trigger time. A background thread keeps reading that capture at full rate
    (writing every frame to the clip) while inference blocks on ALPR / vehicle
    detection, and publishes the newest frame to the inference loop together
    with its clip frame index. The clip therefore starts with the primed
    approach frames and continues without a connection gap, and overlay
    coordinates keyed by that clip index land on the exact recorded frame.
    """

    def __init__(self, capture, path, resolution, prime_frames, fps_hint=15.0):
        self.capture = capture
        self.path = path
        self.resolution = resolution
        self.prime_frames = list(prime_frames)
        self.fps = fps_hint or 15.0
        self.stop_event = threading.Event()
        self.frames_written = 0
        self.live_frames = 0
        self.started_at = None
        self._first_live_at = None
        self._last_live_at = None
        self._cond = threading.Condition()
        self._latest_frame = None
        self._latest_idx = 0
        self._done = False
        self.thread = threading.Thread(
            target=self._run, daemon=True, name="episode-recorder")

    def _write(self, writer, frame):
        if (frame.shape[1], frame.shape[0]) != self.resolution:
            frame = cv2.resize(frame, self.resolution, interpolation=cv2.INTER_AREA)
        writer.write(frame)
        self.frames_written += 1

    def _run(self):
        writer = None
        try:
            writer = cv2.VideoWriter(
                self.path, cv2.VideoWriter_fourcc(*"mp4v"), self.fps, self.resolution)
            if writer.isOpened():
                self.started_at = time.time()
                for prime in self.prime_frames:
                    self._write(writer, prime)
            else:
                logger.warning(f"shared recorder could not open writer {self.path}")
                writer = None
            idx = len(self.prime_frames)
            while not self.stop_event.is_set():
                ret, frame = self.capture.read()
                if not ret:
                    break
                if self.stop_event.is_set():
                    break
                idx += 1
                now = time.time()
                with self._cond:
                    self._latest_frame = frame
                    self._latest_idx = idx
                    self.live_frames += 1
                    if self._first_live_at is None:
                        self._first_live_at = now
                    self._last_live_at = now
                    self._cond.notify_all()
                if writer is not None:
                    self._write(writer, frame)
        finally:
            if writer is not None:
                writer.release()
            with self._cond:
                self._done = True
                self._cond.notify_all()

    def start(self):
        self.thread.start()

    def read_next(self, after_idx, timeout=2.0):
        """Return (True, frame, clip_frame_index) for the newest frame after
        ``after_idx``, or (False, None, 0) when the capture/recording ends."""
        with self._cond:
            while True:
                if self._latest_frame is not None and self._latest_idx > after_idx:
                    return True, self._latest_frame, self._latest_idx
                if self._done or self.stop_event.is_set():
                    return False, None, 0
                self._cond.wait(timeout if timeout else 0.2)

    def measured_fps(self):
        span = (self._last_live_at or 0) - (self._first_live_at or 0)
        if self.live_frames >= 2 and span > 0.5:
            return (self.live_frames - 1) / span
        return self.fps

    def stop(self, timeout=5.0):
        self.stop_event.set()
        with self._cond:
            self._cond.notify_all()
        self.thread.join(timeout)
        logger.info(
            f"shared recorder wrote {self.frames_written} frames at {self.fps:.1f}fps")
