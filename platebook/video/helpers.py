import datetime
import difflib
import os

import cv2

from platebook.logger import setup_logger
from platebook.queries.queries import delete_from_table

logger = setup_logger(__name__)


def parse_timestamp(value):
    """Parse a DB timestamp with or without fractional seconds (or ISO 'T')."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("T", " ")
    if text.endswith("Z"):
        text = text[:-1]
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(text, fmt)
        except ValueError:
            pass
    try:
        return datetime.datetime.fromisoformat(text)
    except ValueError:
        return None


def similar_plate_text(a, b, threshold=0.75):
    """True when two OCR reads likely refer to the same physical plate."""
    if not a or not b:
        return False
    return difflib.SequenceMatcher(a=str(a).lower(), b=str(b).lower()).ratio() >= threshold


def ocr_confidence_value(confidence):
    """ALPR OCR confidence is a float or a per-character confidence list."""
    if isinstance(confidence, (list, tuple)):
        return float(sum(confidence) / len(confidence)) if confidence else 0.0
    try:
        return float(confidence)
    except (TypeError, ValueError):
        return 0.0


def find_similar_plate_group(groups, text, threshold=0.75):
    """Return the first group dict whose 'text' is similar to `text`, else None."""
    for group in groups:
        if similar_plate_text(text, group.get("text"), threshold):
            return group
    return None


def _retention_days(config, default=7):
    raw = getattr(config, "days_to_keep_media", default)
    try:
        days = int(float(raw))
    except (TypeError, ValueError):
        return default
    return days if days > 0 else 0


def _item_value(item, key, default=None):
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def newest_ids(items, id_column, count):
    """Ids of the newest ``count`` items by created_at (for retention floors)."""
    try:
        count = int(count or 0)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return set()
    def _key(item):
        stamp = parse_timestamp(_item_value(item, "created_at"))
        return stamp or datetime.datetime.min
    ordered = sorted(items or [], key=_key, reverse=True)
    return {
        str(_item_value(item, id_column))
        for item in ordered[:count]
        if _item_value(item, id_column) is not None
    }


def delete_old_entries(config, items, items_dir, item_extension, id_column_name, table_name,
                       protected_ids=None):
    days_to_keep = _retention_days(config)
    if days_to_keep <= 0:
        return
    cutoff = datetime.datetime.now() - datetime.timedelta(days=days_to_keep)
    protected_ids = {str(x) for x in (protected_ids or set())}

    existing_ids = set()
    for item in items:
        item_id = _item_value(item, id_column_name)
        if item_id is None:
            continue
        existing_ids.add(str(item_id))

        created_at = parse_timestamp(_item_value(item, "created_at"))
        if created_at is None:
            continue

        if created_at < cutoff and str(item_id) not in protected_ids:
            file_path = os.path.join(items_dir, f"{item_id}.{item_extension}")
            if os.path.isfile(file_path):
                try:
                    os.remove(file_path)
                except OSError:
                    logger.warning(f"Failed to remove {file_path}")
            delete_from_table(
                config,
                where=f"{id_column_name} = ?",
                params=(item_id,),
                table=table_name,
            )

    # Clean up orphan files in the directory not referenced by any item
    try:
        filenames = os.listdir(items_dir)
    except FileNotFoundError:
        filenames = []
    for filename in filenames:
        file_path = os.path.join(items_dir, filename)
        file_id = _media_id(filename)
        if file_id in existing_ids:
            continue
        if not os.path.isfile(file_path):
            continue
        try:
            os.remove(file_path)
        except OSError:
            logger.warning(f"Failed to remove orphan {file_path}")

    # overlay replay artifacts live in a sub-directory to survive the orphan
    # pass above; clean the ones whose event no longer exists
    overlays_dir = os.path.join(items_dir, "overlays")
    if os.path.isdir(overlays_dir):
        for filename in os.listdir(overlays_dir):
            file_path = os.path.join(overlays_dir, filename)
            file_id = _media_id(filename)
            if file_id in existing_ids:
                continue
            if not os.path.isfile(file_path):
                continue
            try:
                os.remove(file_path)
            except OSError:
                logger.warning(f"Failed to remove orphan overlay {file_path}")


MEDIA_EXTENSIONS = {".mp4", ".webm", ".json", ".jpg", ".tmp", ".temp"}


def _media_id(filename):
    """Recover the event/plate-event id from a media filename.

    Handles multi-extension names (``1a2b.mp4.temp``) and dotted Frigate ids
    (``1757970016.964859-1a2b.webm``) by stripping known extensions from the
    right until nothing known remains.
    """
    stem = filename
    while True:
        base, ext = os.path.splitext(stem)
        if ext.lower() not in MEDIA_EXTENSIONS:
            return stem
        stem = base


def clean_media_files(config, items, id_column_name, directories, protected_ids=None):
    """Remove every media file for aged or orphaned events.

    ``items`` are the live rows (each with id_column_name and created_at);
    ``directories`` are all folders holding related media. A file is removed
    when its id is older than ``days_to_keep_media`` or is not present in the
    live set at all. IDs in ``protected_ids`` are kept even when aged.
    """
    days_to_keep = _retention_days(config)
    if days_to_keep <= 0:
        return 0
    cutoff = datetime.datetime.now() - datetime.timedelta(days=days_to_keep)
    protected_ids = {str(x) for x in (protected_ids or set())}
    live_ids = set()
    aged_ids = set()
    for item in items:
        item_id = _item_value(item, id_column_name)
        if item_id is None:
            continue
        item_id = str(item_id)
        live_ids.add(item_id)
        created_at = parse_timestamp(_item_value(item, "created_at"))
        if created_at and created_at < cutoff and item_id not in protected_ids:
            aged_ids.add(item_id)

    removed = 0
    for directory in directories:
        if not directory or not os.path.isdir(directory):
            continue
        for filename in os.listdir(directory):
            file_id = _media_id(filename)
            if file_id in live_ids and file_id not in aged_ids:
                continue
            file_path = os.path.join(directory, filename)
            if not os.path.isfile(file_path):
                continue
            try:
                os.remove(file_path)
                removed += 1
            except OSError:
                logger.warning(f"Failed to remove media file {file_path}")
    return removed


def is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera):
    if current_camera is None:
        return True

    objects = getattr(config, "objects", None) or getattr(config, "default_objects", []) or []
    if label and label not in objects:
        return True

    camera_enabled = getattr(current_camera, "enabled", True)
    if not camera_enabled:
        return True

    camera_zones = getattr(current_camera, "zones", []) or []
    if camera_zones:
        if not entered_zones:
            return True
        if not set(entered_zones) & set(camera_zones):
            return True

    return False


def _resolve_source(current_camera, config):
    rtsp_url = getattr(current_camera, "rtsp_url", None)
    if rtsp_url:
        return rtsp_url

    video_file_name = getattr(current_camera, "video_file_name", None)
    if video_file_name:
        test_stream_dir = getattr(config, "test_stream_dir", "")
        return os.path.join(test_stream_dir, video_file_name)

    return None


def frame_dimensions(frame):
    """Return (width, height) from a decoded frame, not CAP_PROP metadata.

    Many RTSP streams report a stale or zero size via CAP_PROP_FRAME_WIDTH /
    CAP_PROP_FRAME_HEIGHT. The decoded frame itself is authoritative.
    """
    shape = getattr(frame, "shape", ())
    if len(shape) < 2:
        raise ValueError(f"Frame has no usable dimensions: {shape!r}")
    width, height = int(shape[1]), int(shape[0])
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid frame dimensions: {width}x{height}")
    return width, height


def resolve_resize_factor(config):
    """Detection resolution scale factor, clamped to [0.1, 1.0]."""
    try:
        factor = float(getattr(config, "detection_resize_factor", 1.0) or 1.0)
    except (TypeError, ValueError):
        factor = 1.0
    return min(max(factor, 0.1), 1.0)


def initialize_video(config, current_camera):
    """Open the configured video source and return the capture plus the
    processing resolution scaled by detection_resize_factor.
    """
    source = _resolve_source(current_camera, config)
    if source is None:
        raise ValueError("No video source configured for camera")

    # Open via FFMPEG with hard open/read timeouts: a stalled RTSP source then
    # fails cleanly (the caller retries) instead of blocking the thread forever.
    # Setting CAP_PROP_* on an unopened capture is NOT honored by the FFMPEG
    # backend — the timeouts must go through the constructor params.
    timeout_params = [
        int(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC), 10000,
        int(cv2.CAP_PROP_READ_TIMEOUT_MSEC), 10000,
    ]
    video_capture = cv2.VideoCapture(source, cv2.CAP_FFMPEG, timeout_params)
    video_capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not video_capture.isOpened():
        raise RuntimeError(f"Failed to open video source: {source}")

    width = int(video_capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(video_capture.get(cv2.CAP_PROP_FRAME_HEIGHT))

    # Prediction at full sensor resolution (e.g. 4K) wastes CPU; the models
    # resize to their input size internally anyway.
    resize_factor = resolve_resize_factor(config)
    if resize_factor < 1.0:
        processing_resolution = (int(width * resize_factor), int(height * resize_factor))
    else:
        processing_resolution = (width, height)

    return video_capture, width, height, processing_resolution


def draw_annotations(frame, top, right, bottom, left, label, processing_resolution, original_resolution,
                     font_scale=None, draw_background=False, color=(0, 255, 0)):
    proc_w, proc_h = processing_resolution
    orig_w, orig_h = original_resolution

    scale_x = orig_w / proc_w if proc_w else 1.0
    scale_y = orig_h / proc_h if proc_h else 1.0

    x1 = int(left * scale_x)
    y1 = int(top * scale_y)
    x2 = int(right * scale_x)
    y2 = int(bottom * scale_y)

    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)

    fs = font_scale if font_scale else 1.1
    thickness = max(2, int(round(fs * 2.2)))
    (text_w, text_h), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, fs, thickness)

    # place the label above the plate; below it when there is no room at the top
    ty = y1 - 8
    if ty - text_h < 0:
        ty = y2 + text_h + 8
    ty = max(text_h + baseline, min(ty, frame.shape[0] - 4))
    tx = max(2, min(x1, frame.shape[1] - text_w - 4))

    if draw_background:
        cv2.rectangle(
            frame,
            (tx - 3, ty - text_h - baseline - 2),
            (tx + text_w + 3, ty + baseline + 2),
            (0, 0, 0),
            -1,
        )
    cv2.putText(
        frame,
        label,
        (tx, ty),
        cv2.FONT_HERSHEY_SIMPLEX,
        fs,
        color,
        thickness,
        cv2.LINE_AA,
    )
