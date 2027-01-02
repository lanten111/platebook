"""Generate a short looping test clip from the sample car image.

Usage:
    python tests/integration/make_test_video.py SAMPLE.png OUTPUT.mp4

The car image is scaled up and slowly panned inside a 1280x720 frame so the
motion gate sees continuous movement while the vehicle (and its readable plate
``5AU5341``) stays fully in view. The clip loops seamlessly, which lets go2rtc
serve it as an endless RTSP camera for continuous-mode tests.
"""
import sys
import math

import cv2
import numpy as np


WIDTH, HEIGHT = 1280, 720
FPS = 20
DURATION_SEC = 12
BASE_WIDTH = 1360


def generate(sample_path, output_path):
    image = cv2.imread(sample_path)
    if image is None:
        raise SystemExit(f"could not read sample image: {sample_path}")
    src_h, src_w = image.shape[:2]
    base_h = int(round(BASE_WIDTH * src_h / src_w))
    base = cv2.resize(image, (BASE_WIDTH, base_h), interpolation=cv2.INTER_LANCZOS4)
    if base_h < HEIGHT:
        raise SystemExit("sample image too short for the 1280x720 viewport")

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(output_path, fourcc, FPS, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise SystemExit(f"could not open video writer for {output_path}")

    max_x = BASE_WIDTH - WIDTH
    max_y = base_h - HEIGHT
    center_x = max_x / 2.0
    center_y = max_y / 2.0
    # periods divide DURATION_SEC so the last frame matches the first and the
    # video loops without a jump when go2rtc restarts the ffmpeg source.
    frames = FPS * DURATION_SEC
    for n in range(frames):
        t = n / float(FPS)
        x = int(round(center_x + min(35.0, center_x) * math.sin(2 * math.pi * t / 6.0)))
        y = int(round(center_y + min(20.0, center_y) * math.sin(2 * math.pi * t / 8.0)))
        x = max(0, min(max_x, x))
        y = max(0, min(max_y, y))
        frame = base[y:y + HEIGHT, x:x + WIDTH].copy()
        if frame.shape[1] != WIDTH or frame.shape[0] != HEIGHT:
            raise SystemExit(f"unexpected crop size {frame.shape}")
        writer.write(frame)
    writer.release()

    # self-check: the file must be readable and actually contain motion
    cap = cv2.VideoCapture(output_path)
    if not cap.isOpened():
        raise SystemExit(f"generated video is not readable: {output_path}")
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    ret_a, first = cap.read()
    for _ in range(5):
        ret_b, second = cap.read()
    cap.release()
    if not (ret_a and ret_b and first is not None and second is not None):
        raise SystemExit("generated video has too few readable frames")
    if count < frames * 0.8:
        raise SystemExit(f"generated video reports only {count} frames")
    diff = np.abs(first.astype(np.int16) - second.astype(np.int16))
    changed = int(np.count_nonzero(diff.max(axis=2) > 18))
    if changed < 200:
        raise SystemExit(f"generated video has too little motion ({changed} px)")
    print(f"wrote {output_path}: {frames} frames, {WIDTH}x{HEIGHT}@{FPS}, first-motion={changed}px")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: make_test_video.py SAMPLE.png OUTPUT.mp4")
    generate(sys.argv[1], sys.argv[2])
