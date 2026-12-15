"""Single configured destination for matched plate detections."""

from platebook.logger import setup_logger

logger = setup_logger(__name__)


def get_destination_type(config):
    value = str(getattr(config, "destination_type", "mqtt") or "mqtt").strip().lower()
    return value if value in ("mqtt", "webhook") else "mqtt"


def notification_allowed(config, zones):
    """Return False when the configured zone filter excludes this detection.

    An empty ``notification_zones`` list means every zone is allowed.
    """
    allowed = getattr(config, "notification_zones", None)
    if not isinstance(allowed, (list, tuple)):
        allowed = []
    if not allowed:
        return True
    allowed_names = {str(zone).strip().lower() for zone in allowed}
    seen = {str(zone).strip().lower() for zone in (zones or [])}
    return bool(allowed_names & seen)


def send_detection_notification(
    config,
    frigate_event_id,
    mqtt_client,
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
    """Dispatch a matched-plate notification to the one configured destination."""
    if frigate_event_id is not None and str(frigate_event_id).startswith("test-"):
        logger.info(f"[{frigate_event_id}] test run — notification skipped for plate {detected_plate}")
        return None

    destination = get_destination_type(config)
    kwargs = dict(
        camera_name=camera_name,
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
    )

    if destination == "webhook":
        from modules.webhook.sender import send_webhook_message
        return send_webhook_message(config, frigate_event_id, **kwargs)

    from modules.mqtt.sender import send_mqtt_message
    return send_mqtt_message(config, frigate_event_id, mqtt_client, **kwargs)
