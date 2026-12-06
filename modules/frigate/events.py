import atexit
import json
import time
from datetime import datetime

from platebook.video.helpers import is_invalid_event
from platebook.logger import setup_logger
from platebook.timing_logger import append_timings, print_averages

from modules.configuration.settings import Config
from modules.services.event_service import get_event, create_event, update_event, claim_event
from modules.services.plate_event_service import update_plate_event, get_plate_event
from modules.detection.pipeline import process_stream

logger = setup_logger(__name__)


def process_message(config: Config, message, mqtt_client):

    detection_start_time = time.time()
    detected_at = datetime.now()

    payload_dict = json.loads(message.payload)

    before_data = payload_dict.get("before", {})
    after_data = payload_dict.get("after", {})
    event_type = payload_dict.get("type", "")
    event_id = after_data["id"]
    event_camera = after_data["camera"]
    entered_zones = after_data["entered_zones"]
    current_zones = after_data["current_zones"]
    label = after_data.get("label", "")

    current_camera = None
    for camera in config.cameras:
        if camera.name == event_camera:
            current_camera = camera
            break

    # config.executor.submit(check_zone_triggers, config, event_id, camera_name, entered_zones, mqtt_client)
    # config.executor.submit(set_vehicle_direction, config, event_id, camera_name, current_zones, entered_zones)

    if is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera):
        return

    if current_camera.enabled:
        logger.info(f"[{event_id}] Processing event from camera {event_camera}, entered zones: {entered_zones}")
        if event_type == "end":
            vehicle_in_detection_zone = 0
        else:
            vehicle_in_detection_zone = 1
        event = get_event(config, event_id)
        if not event:
            logger.debug(f"[{event_id}] Creating new event {event_id}")
            event = create_event(config, event_id, vehicle_in_detection_zone, json.dumps(payload_dict))
        else:
            update_event(config, event_id, vehicle_in_detection_zone=vehicle_in_detection_zone)

        # an already finished event must never be reprocessed by a later
        # Frigate 'update'/'end' message for the same id
        if event and event.get("finished_at"):
            logger.debug(f"[{event_id}] event already finished — skipping")
            return

        if claim_event(config, event_id):
            config.executor.submit(
                process_plate_recognition,
                config,
                event_id,
                event_camera,
                entered_zones,
                current_zones,
                current_camera,
                detected_at,
                mqtt_client,
                detection_start_time,
            )
            comma_separated_zones = ", ".join(entered_zones) if entered_zones else None
            update_event(
                config,
                event_id,
                zone=comma_separated_zones,
                camera_name=current_camera.name,
            )
        else:
            logger.debug(f"skipping event {event_id}, event already in processing")
    else:
        logger.warning(f"Camera {event_camera} disabled skipping...")


def process_plate_recognition(
    config: Config,
    event_id,
    camera_name,
    entered_zones,
    current_zones,
    current_camera,
    detected_at,
    mqtt_client,
    detection_start_time,
):
    try:
        logger.info(
            f"[{event_id}]==============================================================START=============================================================================="
        )
        logger.info(
            f"[{event_id}] Start processing event {event_id}, camera {camera_name}, entered zones {entered_zones}, current zones {current_zones}"
        )
        process_stream(
            config,
            event_id,
            current_camera,
            camera_name,
            detected_at,
            detection_start_time,
            mqtt_client,
        )
        append_timings("whole_process", time.time() - detection_start_time)
        print_averages(event_id)
        logger.info(f"[{event_id}] Finished processing event {event_id}, camera {camera_name}")
        logger.info(
            f"[{event_id}]================================================================END============================================================================"
        )
    except Exception as e:
        logger.error(f"[{event_id}] Something went wrong processing event: {e}")


# def check_zone_triggers(config, event_id, camera_name,  entered_zones, mqtt_client):
#     if trigger_zone_reached_for_event.get(event_id , False) is False and  plate_found_for_event.get(event_id, False):
#         logger.info(f"checking trigger zones in  {entered_zones} for event {event_id}")
#         for camera in config.camera:
#             trigger_zones = config.camera.get(camera).trigger_zones
#             if len(config.camera.get(camera).trigger_zones) > 0:
#                 if camera.lower() == camera_name.lower():
#                     if set(trigger_zones) & set(entered_zones):
#                         logger.info(f"trigger zone ({config.camera.get(camera).trigger_zones}) reached, current zones {entered_zones}")
#                         trigger_zone_reached_for_event[event_id
#                         ] = True
#                         send_mqtt_message(config , event_id
#                                           , mqtt_client, is_trigger_zone_reached=True, entered_zones=set(trigger_zones) & set(entered_zones), trigger_zones=trigger_zones)
#                         update_table(set_clause="trigger_zone_reached = ?, entered_zones = ?",where="event_id = ?",params=(True, str(entered_zones), event_id
#                                                                                                                            ))
#                     else:
#                         logger.debug(f"trigger zone {trigger_zones} not reached, current reached {entered_zones}")
#                 else:
#                     logger.debug(f"current camera {camera} does not match, current reached {camera_name}")
#             else:
#                 logger.debug("trigger zones empty, skipping trigger zone detection")
#     else:
#         logger.debug(f"trigger zone status already {config.is_trigger_zone_reached} for event {event_id
#         }")
#
#
def set_vehicle_direction(config: Config, event_id, plate_event_id, camera, current_zone, entered_zones):
    plate_event = get_plate_event(config, plate_event_id)
    if plate_event["direction"] == "unknown" and event_id == plate_event["event_id"]:
        logger.info(f"[{event_id}] checking vehicle direction for plate event  {plate_event_id}")
        if len(current_zone) > 0:
            vehicle_direction = "unknown"
            entered_zones = [item.lower() for item in entered_zones]
            if camera.first_zone and camera.direction.last_zone:
                if camera.direction.first_zone.lower() in entered_zones:
                    vehicle_direction = "entering"
                    logger.info(f"[{event_id}] setting  vehicle_direction to {vehicle_direction}")
                elif camera.direction.last_zone.lower() in entered_zones:
                    vehicle_direction = "exiting"
                    logger.debug(f"[{event_id}] setting  vehicle_direction to {vehicle_direction}")
                else:
                    logger.debug(
                        f"[{event_id}] Camera zones misconfigured for direction detection, entered zones: {entered_zones}, configured first zone: {camera.direction.first_zone}, configured last zone: {camera.direction.last_zone}"
                    )
            else:
                logger.debug(f"[{event_id}] Camera zones properly configured for direction detection")
            update_plate_event(config, plate_event_id, direction=vehicle_direction)
