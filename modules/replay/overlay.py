"""Burn saved OCR overlay coordinates onto replay videos.

Real events: process_stream records each frame's plate-read coordinates;
after the event finishes, burn_overlay_replay fetches Frigate's clip and
burns the coordinates into a replay (time-mapped, approximate).

Debug runs: burn_track_on_clip burns the coordinates onto the uploaded clip
itself (frame-exact). Both write overlays/{event_id}.webm, which
get_event_clip serves in preference to the plain clip. Never runs in the
live path.
"""
import json
import os
import tempfile

import cv2
import numpy as np

from platebook.video.helpers import draw_annotations
from platebook.zones import zone_functions
from platebook.logger import setup_logger

logger = setup_logger(__name__)

_ZONE_COLORS = {  # BGR, by wired role — include is green, unwired polygons default white
    "include": (0, 255, 0),
}
_ZONE_DEFAULT_COLOR = (255, 255, 255)


def _camera_zones(config, camera_name):
    """The camera object whose replay this is (None when unknown)."""
    if not camera_name:
        return None
    for camera in (getattr(config, "cameras", None) or []):
        if str(getattr(camera, "name", "") or "") == camera_name:
            return camera
    return None


def _zone_color(name, camera):
    roles = zone_functions(camera).get(str(name).strip().lower(), set())
    if "include" in roles:
        return _ZONE_COLORS["include"]
    return _ZONE_DEFAULT_COLOR


def _draw_zones(frame, camera, res, font):
    """Draw the camera's saved polygons onto a replay frame. Zones are
    static, so this runs on every frame; normalized points scale directly
    to whatever resolution the clip is encoded at."""
    if camera is None:
        return
    height, width = res[1], res[0]
    for zone in (getattr(camera, "polygons", None) or []):
        points = zone.get("points") or []
        if len(points) < 3:
            continue
        name = str(zone.get("name") or "").strip()
        color = _zone_color(name, camera)
        pts = np.array([[int(float(x) * width), int(float(y) * height)]
                        for x, y in points], dtype=np.int32)
        cv2.polylines(frame, [pts], isClosed=True, color=color, thickness=2)
        if name:
            px, py = int(pts[:, 0].min()), int(pts[:, 1].min())
            py = max(int(font * 16) + 4, py)
            cv2.putText(frame, name, (px, py), cv2.FONT_HERSHEY_SIMPLEX,
                        font * 0.8, (0, 0, 0), max(1, int(font * 2.4)), cv2.LINE_AA)
            cv2.putText(frame, name, (px, py), cv2.FONT_HERSHEY_SIMPLEX,
                        font * 0.8, color, 1, cv2.LINE_AA)


def _overlays_dir(config):
    path = os.path.join(config.clips_path, "overlays")
    os.makedirs(path, exist_ok=True)
    return path


def save_overlay_track(config, event_id, overlay_track, app_fps, proc_res, car_track=None):
    """Persist the overlay track so a replay can be re-burned later."""
    path = os.path.join(_overlays_dir(config), f"{event_id}.json")
    with open(path, "w") as f:
        json.dump({
            "app_fps": app_fps,
            "proc_res": list(proc_res),
            "track": {str(k): v for k, v in overlay_track.items()},
            "car_track": {str(k): v for k, v in (car_track or {}).items()},
        }, f)
    return path


def burn_track_on_clip(config, event_id, overlay_track, proc_res, source_path,
                       app_fps=None, same_clip=True, frame_offset=0, out_fps=None, car_track=None,
                       camera_name=None):
    """Burn the overlay track onto a clip, writing overlays/{event_id}.webm.

    same_clip=True maps track frames 1:1 onto the clip frames (debug runs,
    where the track was recorded from this exact video). same_clip=False
    maps through time (real events, where the track came from the RTSP
    reading and the clip is Frigate's own recording).
    """
    try:
        save_overlay_track(config, event_id, overlay_track, app_fps, proc_res, car_track=car_track)
        capture = cv2.VideoCapture(source_path)
        if not capture.isOpened():
            logger.warning(f"[{event_id}] could not open the source clip for overlay burn: {source_path}")
            return
        clip_fps = capture.get(cv2.CAP_PROP_FPS) or app_fps or 20.0
        # Output rate: use the clip's recorded fps (the source's nominal fps,
        # passed as app_fps/out_fps). A CPU-starved capture loop can take
        # longer in wall time than the footage it consumed — encoding at the
        # loop's measured rate would stretch the camera's own clock into slow
        # motion. Keeping the recorded rate makes playback match the footage.
        writer_fps = out_fps or app_fps or clip_fps
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        enc_w = min(width, 960)
        encode_res = (enc_w, int(height * enc_w / width)) if width > enc_w else (width, height)

        out_dir = _overlays_dir(config)
        out_path = os.path.join(out_dir, f"{event_id}.webm")
        writer = cv2.VideoWriter(out_path, cv2.VideoWriter_fourcc(*"VP80"), writer_fps, encode_res)
        if not writer.isOpened():
            out_path = os.path.join(out_dir, f"{event_id}.mp4")
            writer = cv2.VideoWriter(out_path, cv2.VideoWriter_fourcc(*"mp4v"), writer_fps, encode_res)
            if not writer.isOpened():
                logger.warning(f"[{event_id}] overlay replay writer failed")
                capture.release()
                return
        clip_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        zone_camera = _camera_zones(config, camera_name)

        app_frames = sorted(int(k) for k in overlay_track.keys())
        car_frames = sorted(int(k) for k in (car_track or {}).keys())
        last_boxes = []
        last_car_boxes = []
        box_pos = car_pos = 0
        frame_idx = 0
        try:
            while True:
                ret, frame = capture.read()
                if not ret:
                    break
                frame_idx += 1
                if same_clip:
                    app_frame = frame_idx + frame_offset
                else:
                    app_frame = int((frame_idx / clip_fps) * app_fps) if (app_fps and clip_fps) else 0
                while box_pos < len(app_frames) and app_frames[box_pos] <= app_frame:
                    last_boxes = overlay_track[app_frames[box_pos]]
                    box_pos += 1
                while car_pos < len(car_frames) and car_frames[car_pos] <= app_frame:
                    last_car_boxes = car_track[car_frames[car_pos]]
                    car_pos += 1
                if encode_res != (width, height):
                    frame = cv2.resize(frame, encode_res, interpolation=cv2.INTER_AREA)
                font = max(1.1, encode_res[1] / 540 * 1.1)
                for top, right, bottom, left, label in last_boxes:
                    draw_annotations(frame, top, right, bottom, left, label,
                                     proc_res, encode_res, font_scale=font, draw_background=True)
                for top, right, bottom, left, label in last_car_boxes:
                    draw_annotations(frame, top, right, bottom, left, label,
                                     proc_res, encode_res, font_scale=font, draw_background=True,
                                     color=(0, 255, 255))
                _draw_zones(frame, zone_camera, encode_res, font)
                writer.write(frame)
        finally:
            capture.release()
            writer.release()
        logger.info(f"[{event_id}] overlay replay written: {out_path} ({frame_idx} frames; clip had {clip_frames})")
    except Exception as e:
        logger.error(f"[{event_id}] overlay replay failed: {e}")


def burn_overlay_replay(config, event_id, overlay_track, app_fps, proc_res, car_track=None):
    """Fetch the event's Frigate clip and burn the saved overlay coordinates
    into a replay video served by get_event_clip."""
    try:
        from modules.services.event_service import _frigate_request
        url = f"{config.frigate_url.rstrip('/')}/api/events/{event_id}/clip"
        resp = _frigate_request(config, url, stream=True, timeout=120)
        if not getattr(resp, "ok", False):
            logger.warning(f"[{event_id}] Frigate clip unavailable (HTTP {getattr(resp, 'status_code', '?')}) — no overlay replay")
            return

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
        tmp_path = tmp.name
        try:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                tmp.write(chunk)
            tmp.close()
            burn_track_on_clip(config, event_id, overlay_track, proc_res, tmp_path,
                               app_fps=app_fps, same_clip=False, car_track=car_track)
        finally:
            try:
                tmp.close()
            except Exception:
                pass
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    except Exception as e:
        logger.error(f"[{event_id}] overlay replay failed: {e}")


def burn_overlay_replay_local(config, event_id, overlay_track, app_fps, proc_res, frame_offset=0, out_fps=None, car_track=None, camera_name=None):
    """Burn the overlay track onto the locally stored clip for this event
    (debug/test uploads keep their original in clips_path / test_stream_dir)."""
    candidates = [
        os.path.join(config.clips_path, f"{event_id}.mp4"),
        os.path.join(config.clips_path, f"{event_id}.webm"),
        os.path.join(getattr(config, "test_stream_dir", "") or "", f"{event_id}.mp4"),
        os.path.join(getattr(config, "test_stream_dir", "") or "", f"{event_id}.webm"),
    ]
    for candidate in candidates:
        if candidate and os.path.dirname(candidate) and os.path.isfile(candidate):
            burn_track_on_clip(config, event_id, overlay_track, proc_res, candidate,
                               app_fps=app_fps, same_clip=True, frame_offset=frame_offset,
                               out_fps=out_fps, car_track=car_track, camera_name=camera_name)
            return
    logger.warning(f"[{event_id}] no local clip found for overlay replay")


def convert_clip_to_webm(source_path, out_fps=None):
    """Re-encode an mp4v clip to VP8/WebM so browsers can play it (no
    overlay track — used for events without plate reads)."""
    try:
        if not os.path.isfile(source_path):
            return
        out_path = source_path.rsplit(".", 1)[0] + ".webm"
        if os.path.exists(out_path):
            return
        import shutil
        import subprocess
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            try:
                import imageio_ffmpeg
                ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            except Exception:
                logger.warning("no ffmpeg binary available for clip conversion")
                return
        out_opts = ["-r", str(out_fps)] if out_fps else []
        result = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", source_path,
             "-c:v", "libvpx", "-b:v", "1M", "-deadline", "realtime", "-cpu-used", "5",
             *out_opts, out_path],
            capture_output=True, text=True, timeout=600,
        )
        if result.returncode != 0:
            logger.warning(f"clip conversion failed: {result.stderr[-300:]}")
        else:
            logger.info(f"converted {source_path} -> {out_path}")
    except Exception as e:
        logger.error(f"clip conversion failed: {e}")
