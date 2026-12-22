import os
import sys
import threading

# go2rtc / some cameras reject UDP RTSP SETUP (461) — force TCP transport
# for every OpenCV RTSP capture before cv2 gets imported anywhere.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

from platebook.logger import setup_logger, set_global_level, configure_file_logging
from platebook.runtime.memory import start_memory_monitor
from platebook.metrics.store import init_metrics_db
from modules.version import __version__
from modules.api.server import start_flask_app
from modules.configuration.settings import get_yaml_config
from modules.mqtt.receiver import initiate_mqtt_receiver
from modules.bootstrap.app_setup import setup_dir, get_alpr, setup_db, add_scheduler
from modules.model_downloader import preload_models_on_start
from modules.continuous.watcher import ContinuousWatcher
from modules.status.detection import set_detection_status

logger = setup_logger(__name__)


def main():

    logger.debug(f"Python Version: {sys.version}")
    logger.info(f"------------------App Version: {__version__}------------------")

    config = get_yaml_config()
    set_global_level(config.logger_level)
    # the log file must exist before any module logs to it — history then
    # survives restarts (rotation keeps it bounded)
    configure_file_logging(config.log_file_path, config.log_max_mb, config.log_backups)
    start_memory_monitor()

    preload_models_on_start(config)
    config.alpr = get_alpr(config)
    setup_dir(config)
    setup_db(config)
    init_metrics_db(config)
    add_scheduler(config)
    config.executor.submit(start_flask_app, config)

    mode = getattr(config, "detection_mode", "frigate") or "frigate"
    if mode == "continuous":
        ContinuousWatcher(config).start()
        set_detection_status(mode, True, "car detection running")
        logger.info("Detection is ON — mode: continuous (car detection)")
        threading.Event().wait()
    else:
        set_detection_status(mode, False, "connecting to Frigate MQTT")
        logger.info("Detection is ON — mode: frigate (waiting for events)")
        initiate_mqtt_receiver(config)


if __name__ == "__main__":
    main()
