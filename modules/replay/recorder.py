"""Passive full-rate clip recorder on its own RTSP connection.

The episode's inference loop reads frames from a shared capture and blocks on
ALPR / vehicle detection; recording from that loop drops the stream from ~15fps
to ~6fps, making replays choppy. DedicatedRecorder decodes every frame on a
separate connection at the source's full rate, without changing detection
cadence or sharing model objects. Primed approach frames are written first so
clip frame numbers stay aligned with the pipeline's overlay track.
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
