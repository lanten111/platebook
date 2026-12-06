# python
import os
import sqlite3
import tempfile
from unittest.mock import Mock, patch

import cv2
import numpy as np

from modules.replay.overlay import burn_overlay_replay, save_overlay_track

OVERLAY = [(30, 200, 80, 120, "TEST99 (100%)")]


def _make_clip(path, frames=10, fps=10):
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 180))
    for i in range(frames):
        frame = np.zeros((180, 320, 3), np.uint8)
        cv2.rectangle(frame, (100, 60), (220, 100), (255, 255, 255), -1)
        writer.write(frame)
    writer.release()


def _fake_response(byte_path):
    with open(byte_path, "rb") as f:
        data = f.read()
    resp = Mock()
    resp.ok = True
    resp.status_code = 200
    resp.iter_content = lambda chunk_size: iter([data])
    return resp


def _config(tmpdir):
    config = Mock()
    config.clips_path = tmpdir
    config.frigate_url = "http://frigate:5000"
    return config


def test_save_overlay_track_persists_json():
    tmpdir = tempfile.mkdtemp()
    config = _config(tmpdir)
    path = save_overlay_track(config, "e1", {2: OVERLAY}, 10.0, (320, 180))
    import json
    data = json.load(open(path))
    assert data["app_fps"] == 10.0
    assert data["proc_res"] == [320, 180]
    assert data["track"]["2"] == [list(b) for b in OVERLAY]  # tuples serialize as lists


def test_burn_overlay_replay_creates_annotated_replay():
    tmpdir = tempfile.mkdtemp()
    config = _config(tmpdir)
    frigate_clip = os.path.join(tmpdir, "frigate_clip.mp4")
    _make_clip(frigate_clip, frames=10, fps=10)

    with patch("modules.services.event_service._frigate_request",
               return_value=_fake_response(frigate_clip)):
        burn_overlay_replay(config, "e1", {2: OVERLAY}, 10.0, (320, 180))

    overlays = os.path.join(tmpdir, "overlays")
    assert os.path.exists(os.path.join(overlays, "e1.json"))
    replay = os.path.join(overlays, "e1.webm")
    assert os.path.exists(replay)
    # replay has the same frame count as the frigate clip
    cap = cv2.VideoCapture(replay)
    n = 0
    while cap.read()[0]:
        n += 1
    cap.release()
    assert n == 10


def test_burn_overlay_replay_skips_when_frigate_unavailable():
    tmpdir = tempfile.mkdtemp()
    config = _config(tmpdir)
    resp = Mock()
    resp.ok = False
    resp.status_code = 404
    with patch("modules.services.event_service._frigate_request", return_value=resp):
        burn_overlay_replay(config, "e1", {2: OVERLAY}, 10.0, (320, 180))
    overlays = os.path.join(tmpdir, "overlays")
    # frigate unavailable and no local clip → nothing written at all
    assert not os.path.exists(overlays)


def test_save_overlay_track_includes_car_track(tmp_path):
    car = [(10, 50, 40, 5, "car 87%")]
    path = save_overlay_track(_config(str(tmp_path)), "e1", {2: OVERLAY}, 20.0, (320, 180), car_track={1: car})
    import json
    with open(path) as f:
        data = json.load(f)
    assert data["car_track"] == {"1": [list(b) for b in car]}
