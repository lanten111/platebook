import logging
import os
import threading

from platebook.video.helpers import delete_old_entries, clean_media_files, newest_ids
from platebook.logger import setup_logger
from platebook.migrations.runner import run_migrations
from platebook.queries.queries import select_from_table
from platebook.schemas.plate_schema import (
    setup_plate_events_db,
    setup_events_db,
    setup_plates_db,
)
from fast_alpr import ALPR

from modules.configuration.settings import Config
from modules.services.event_service import finish_stale_events
from modules.services.plates_service import expire_guest_plates


logger = setup_logger(__name__)


def add_scheduler(config):
    from platebook.metrics.store import prune_metrics

    def run_cleanup():
        try:
            keep_min = max(0, int(float(getattr(config, "keep_min_events", 0) or 0)))
        except (TypeError, ValueError):
            keep_min = 0
        events = select_from_table(config, table=config.events_table_name, return_list=True) or []
        protected_event_ids = newest_ids(events, "event_id", keep_min)
        prune_metrics(
            config, getattr(config, "days_to_keep_media", 7),
            keep_event_ids=protected_event_ids,
        )
        finish_stale_events(config)
        try:
            expire_guest_plates(config)
        except Exception as e:
            logger.error(f"Failed to expire guest plates: {e}")
        if events:
            delete_old_entries(
                config,
                events,
                config.clips_path,
                "mp4",
                "event_id",
                config.events_table_name,
                protected_ids=protected_event_ids,
            )
        plate_events = select_from_table(config, table=config.plate_events_table_name, return_list=True) or []
        protected_plate_ids = {
            str(pe.get("plate_event_id"))
            for pe in plate_events
            if pe.get("plate_event_id") is not None
            and str(pe.get("event_id")) in protected_event_ids
        }
        if plate_events:
            delete_old_entries(
                config,
                plate_events,
                config.snapshots_path,
                "jpg",
                "plate_event_id",
                config.plate_events_table_name,
                protected_ids=protected_plate_ids,
            )
        # sweep ALL media (raw clips, converted/pre-overlay clips, annotated
        # replays, overlay tracks, original uploads, snapshots) for aged and
        # orphaned rows
        overlays_dir = os.path.join(config.clips_path, "overlays")
        clean_media_files(
            config, events, "event_id",
            [config.clips_path, overlays_dir, getattr(config, "test_stream_dir", "")],
            protected_ids=protected_event_ids,
        )
        clean_media_files(
            config, plate_events, "plate_event_id",
            [config.snapshots_path],
            protected_ids=protected_plate_ids,
        )

    def schedule_next():
        try:
            interval = max(1, int(getattr(config, "schedular_interval_in_minutes", 60) or 60))
        except (TypeError, ValueError):
            interval = 60
        timer = threading.Timer(interval * 60, cleaner)
        timer.daemon = True
        timer.start()

    def cleaner():
        try:
            run_cleanup()
        except Exception as e:
            logger.error(f"Media cleanup failed: {e}")
        finally:
            if not getattr(config, "_shutting_down", False):
                schedule_next()

    try:
        run_cleanup()
    except Exception as e:
        logger.error(f"Initial media cleanup failed: {e}")
    schedule_next()
    logger.info("Scheduler started")


def get_alpr(config: Config):
    plate_detector_model = config.fast_alpr.plate_detector_model
    ocr_model = config.fast_alpr.ocr_model

    logging.getLogger("open_image_models.detection.core.yolo_v9.inference").setLevel(logging.CRITICAL)
    logging.getLogger("open_image_models.detection.pipeline.license_plate").setLevel(logging.CRITICAL)
    logging.getLogger("open_image_models").setLevel(logging.CRITICAL)

    from platebook.runtime.alpr_timing import instrument_alpr
    from platebook.runtime.onnx import build_sess_options

    alpr = ALPR(
        detector_model=plate_detector_model,
        ocr_model=ocr_model,
        ocr_device="cpu",
        detector_sess_options=build_sess_options(),
        ocr_sess_options=build_sess_options(),
    )
    return instrument_alpr(alpr)


def setup_db(config: Config):
    setup_events_db(config)
    setup_plate_events_db(config)
    setup_plates_db(config)
    run_migrations(config)


def setup_dir(config: Config):
    os.makedirs(config.snapshots_path, exist_ok=True)
    os.makedirs(config.clips_path, exist_ok=True)
    os.makedirs(config.test_stream_dir, exist_ok=True)
