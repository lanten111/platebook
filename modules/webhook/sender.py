import json
import time

import requests

from modules.mqtt.sender import build_vehicle_data
from platebook.logger import setup_logger
from platebook.timing_logger import append_timings

logger = setup_logger(__name__)

WEBHOOK_TIMEOUT_SEC = 5


def send_webhook_message(
    config,
    frigate_event_id,
    camera_name=None,
    matched_plate=None,
    detected_plate=None,
    fuzzy_score=None,
    direction=None,
    identified=None,
    confidence=None,
    is_trigger_zone_reached=None,
    trigger_zones=None,
    entered_zones=None,
    image_path=None,
    detected_at=None,
    identified_at=None,
):
    """POST the detection payload to the configured webhook URL."""
    if frigate_event_id is not None and str(frigate_event_id).startswith("test-"):
        logger.info(f"[{frigate_event_id}] test run — webhook message skipped for plate {detected_plate}")
        return False

    url = str(getattr(config, "webhook_url", "") or "").strip()
    if not url:
        logger.warning(f"[{frigate_event_id}] webhook destination selected but webhook_url is not configured")
        return False

    start_time = time.time()
    payload = build_vehicle_data(
        frigate_event_id,
        matched_plate=matched_plate,
        detected_plate=detected_plate,
        fuzzy_score=fuzzy_score,
        direction=direction,
        identified=identified,
        confidence=confidence,
        is_trigger_zone_reached=is_trigger_zone_reached,
        trigger_zones=trigger_zones,
        entered_zones=entered_zones,
        image_path=image_path,
        detected_at=detected_at,
        identified_at=identified_at,
        camera_name=camera_name,
    )
    # Coerce datetime/other values into JSON-safe primitives.
    payload = json.loads(json.dumps(payload, default=str))

    try:
        response = requests.post(url, json=payload, timeout=WEBHOOK_TIMEOUT_SEC)
        if 200 <= response.status_code < 300:
            logger.info(f"[{frigate_event_id}] webhook message sent successfully to {url} ({response.status_code})")
            append_timings("send_webhook_message", time.time() - start_time)
            return True
        logger.error(
            f"[{frigate_event_id}] webhook delivery failed to {url}: "
            f"HTTP {response.status_code} {getattr(response, 'text', '')[:200]}"
        )
    except Exception as e:
        logger.error(f"[{frigate_event_id}] webhook delivery failed to {url}: {e}")
    return False
