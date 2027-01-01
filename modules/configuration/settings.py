import os
from concurrent.futures import ThreadPoolExecutor

import yaml
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any


@dataclass
class Camera:
    name: str = None
    rtsp_url: str = None
    video_file_name: str = None
    enabled: bool = None
    zones: List[str] = field(default_factory=list)
    polygons: List[Dict[str, Any]] = field(default_factory=list)
    direction_invert: bool = False  # street-side camera: approaching cars get smaller


@dataclass
class FastAlprConfig:
    plate_detector_model: Optional[str] = "yolo-v9-t-640-license-plate-end2end"
    ocr_model: Optional[str] = "cct-s-v2-global-model"


@dataclass
class Config:
    fuzzy_match: Optional[float] = 0.9
    frigate_url: Optional[str] = "http://localhost:5000"
    frigate_host: Optional[str] = "localhost"
    frigate_port: Optional[int] = 5000
    mqtt_server: Optional[str] = None
    mqtt_port: Optional[int] = 1883
    mqtt_username: Optional[str] = None
    mqtt_password: Optional[str] = None
    mqtt_auth_enabled: bool = False
    frigate_username: Optional[str] = None
    frigate_password: Optional[str] = None
    frigate_auth_enabled: bool = False
    server_host: Optional[str] = "localhost"
    server_port: Optional[int] = 5556
    db_path: Optional[str] = None
    log_file_path: Optional[str] = None
    log_max_mb: int = 10
    log_backups: int = 3
    snapshots_path: Optional[str] = None
    clips_path: Optional[str] = None
    test_stream_dir: Optional[str] = None
    config_dir: Optional[str] = None
    manufacturer: Optional[str] = "PlateBook"
    executor: Optional[any] = None
    replay_executor: Optional[any] = None
    default_objects: List = None
    frigate_mqtt_topic: Optional[str] = "frigate"
    discovery_topic: Optional[str] = "homeassistant"
    destination_type: str = "mqtt"
    webhook_url: str = ""
    mqtt_use_frigate: bool = True
    mqtt_destination_server: str = "localhost"
    mqtt_destination_port: int = 1883
    mqtt_destination_username: str = ""
    mqtt_destination_password: str = ""
    mqtt_destination_auth_enabled: bool = False
    notification_zones: List[str] = field(default_factory=list)
    days_to_keep_media: Optional[int] = 7
    keep_min_events: Optional[int] = 50
    binary_sensor_reset_in_sec: Optional[int] = 30
    cameras: List[Camera] = field(default_factory=list)
    objects: List[str] = field(default_factory=list)
    fast_alpr: FastAlprConfig = field(default_factory=FastAlprConfig)
    logger_level: Optional[str] = "INFO"
    detection_timeout_in_sec: Optional[int] = 120
    schedular_interval_in_minutes: int = 60
    detection_resize_factor: Optional[float] = 1.0
    frame_skip: Optional[int] = 5
    detection_mode: str = "continuous"
    continuous_motion_threshold: int = 20
    continuous_event_window_sec: int = 30
    continuous_vehicle_model: str = "rf-detr-nano-384-coco"
    continuous_vehicle_confidence: float = 0.5
    continuous_retrigger_sec: int = 60
    continuous_direction_growth: float = 15.0  # % box-area change needed for a direction verdict
    events_table_name: str = "events"
    plate_events_table_name: str = "plate_events"
    plates_table_name: Optional[str] = "plates"
    guest_plate_expiry_hours: int = 24
    guest_plate_expiry_action: str = "disable"
    alpr: Optional[any] = None


DEFAULT_CONFIG = {
    "plate_recogniser": {
        "frigate_url": "http://localhost:5000",
        "frigate_host": "localhost",
        "frigate_port": 5000,
        "mqtt_server": "localhost",
        "mqtt_port": 1883,
        "mqtt_username": "",
        "mqtt_password": "",
        "mqtt_auth_enabled": False,
        "frigate_username": "",
        "frigate_password": "",
        "frigate_auth_enabled": False,
        "server_host": "localhost",
        "server_port": 5556,
        "frigate_mqtt_topic": "frigate",
        "discovery_topic": "homeassistant",
        "destination_type": "mqtt",
        "webhook_url": "",
        "mqtt_use_frigate": True,
        "mqtt_destination_server": "localhost",
        "mqtt_destination_port": 1883,
        "mqtt_destination_username": "",
        "mqtt_destination_password": "",
        "mqtt_destination_auth_enabled": False,
        "notification_zones": [],
        "fuzzy_match": 0.9,
        "objects": ["car", "motorcycle", "bus"],
        "fast_alpr": {
            "plate_detector_model": "yolo-v9-t-640-license-plate-end2end",
            "ocr_model": "cct-s-v2-global-model",
        },
        "detection_resize_factor": 1.0,
        "detection_timeout_in_sec": 120,
        "frame_skip": 5,
        "detection_mode": "continuous",
        "continuous_motion_threshold": 20,
        "continuous_event_window_sec": 30,
        "continuous_vehicle_model": "rf-detr-nano-384-coco",
        "continuous_retrigger_sec": 60,
        "continuous_vehicle_confidence": 0.5,
        "continuous_direction_growth": 15.0,
        "db_path": "platebook.db",
        "log_file_path": "plate_recogniser.log",
        "log_max_mb": 10,
        "log_backups": 3,
        "snapshots_path": "snapshots",
        "clips_path": "clips",
        "test_stream_dir": "test_stream",
        "days_to_keep_media": 7,
        "keep_min_events": 50,
        "binary_sensor_reset_in_sec": 30,
        "schedular_interval_in_minutes": 60,
        "logger_level": "INFO",
        "manufacturer": "PlateBook",
        "events_table_name": "events",
        "plate_events_table_name": "plate_events",
        "plates_table_name": "plates",
        "guest_plate_expiry_hours": 24,
        "guest_plate_expiry_action": "disable",
        "cameras": [],
    }
}


def _as_bool(value, default=True) -> bool:
    """Parse YAML booleans, including quoted string values."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


def _as_int(value, default, minimum=None, maximum=None) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _as_float(value, default, minimum=None, maximum=None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _normalize_config(config):
    """Coerce persisted/loaded scalar settings into valid runtime types."""
    pr = config
    pr.fuzzy_match = _as_float(getattr(pr, "fuzzy_match", None), 0.9, 0.0, 1.0)
    pr.frigate_port = _normalize_port(getattr(pr, "frigate_port", 5000), 5000)
    pr.mqtt_port = _normalize_port(getattr(pr, "mqtt_port", 1883), 1883)
    pr.server_port = _normalize_port(getattr(pr, "server_port", 5556), 5556)
    pr.mqtt_auth_enabled = _as_bool(getattr(pr, "mqtt_auth_enabled", False), False)
    pr.frigate_auth_enabled = _as_bool(getattr(pr, "frigate_auth_enabled", False), False)
    pr.days_to_keep_media = _as_int(getattr(pr, "days_to_keep_media", 7), 7, 0)
    pr.keep_min_events = _as_int(getattr(pr, "keep_min_events", 50), 50, 0)
    pr.binary_sensor_reset_in_sec = _as_int(
        getattr(pr, "binary_sensor_reset_in_sec", 30), 30, 0)
    pr.schedular_interval_in_minutes = _as_int(
        getattr(pr, "schedular_interval_in_minutes", 60), 60, 1)
    pr.detection_timeout_in_sec = _as_int(
        getattr(pr, "detection_timeout_in_sec", 120), 120, 1)
    pr.frame_skip = _as_int(getattr(pr, "frame_skip", 5), 5, 1)
    pr.detection_resize_factor = _as_float(
        getattr(pr, "detection_resize_factor", 1.0), 1.0, 0.1, 1.0)
    pr.continuous_motion_threshold = _as_int(
        getattr(pr, "continuous_motion_threshold", 20), 20, 0)
    pr.continuous_event_window_sec = _as_int(
        getattr(pr, "continuous_event_window_sec", 30), 30, 1)
    pr.continuous_retrigger_sec = _as_int(
        getattr(pr, "continuous_retrigger_sec", 60), 60, 0)
    pr.continuous_vehicle_confidence = _as_float(
        getattr(pr, "continuous_vehicle_confidence", 0.5), 0.5, 0.05, 1.0)
    pr.continuous_direction_growth = _as_float(
        getattr(pr, "continuous_direction_growth", 15.0), 15.0, 1.0, 100.0)
    pr.log_max_mb = _as_int(getattr(pr, "log_max_mb", 10), 10, 0)
    pr.log_backups = _as_int(getattr(pr, "log_backups", 3), 3, 0)
    pr.guest_plate_expiry_hours = _normalize_expiry_hours(
        getattr(pr, "guest_plate_expiry_hours", 24), 24)
    pr.guest_plate_expiry_action = _normalize_expiry_action(
        getattr(pr, "guest_plate_expiry_action", "disable"), "disable")
    pr.continuous_vehicle_model = (
        str(getattr(pr, "continuous_vehicle_model", "") or "").strip()
        or "rf-detr-nano-384-coco")
    pr.detection_mode = _normalize_detection_mode(getattr(pr, "detection_mode", "continuous"))
    if not isinstance(getattr(pr, "objects", None), list):
        pr.objects = list(pr.objects) if isinstance(pr.objects, tuple) else []
    if not isinstance(getattr(pr, "notification_zones", None), list):
        pr.notification_zones = _normalize_zone_list(pr.notification_zones)
    if getattr(pr, "fast_alpr", None) is None:
        pr.fast_alpr = FastAlprConfig()
    pr.fast_alpr.plate_detector_model = (
        getattr(pr.fast_alpr, "plate_detector_model", None)
        or "yolo-v9-t-640-license-plate-end2end")
    pr.fast_alpr.ocr_model = (
        getattr(pr.fast_alpr, "ocr_model", None) or "cct-s-v2-global-model")
    return pr


def _normalize_detection_mode(value, default="continuous") -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in ("frigate", "continuous") else default


def _normalize_cameras(raw) -> list:
    cameras = []
    if not isinstance(raw, list):
        return cameras
    for cam in raw:
        if not isinstance(cam, dict):
            continue
        cameras.append(Camera(
            name=str(cam.get("name") or "").strip(),
            rtsp_url=str(cam.get("rtsp_url") or "").strip() or None,
            video_file_name=str(cam.get("video_file_name") or "").strip() or None,
            enabled=_as_bool(cam.get("enabled"), False),
            zones=_normalize_zone_list(cam.get("zones")),
            polygons=_normalize_polygons(cam.get("polygons")),
            direction_invert=bool(cam.get("direction_invert", False)),
        ))
    return cameras


def _normalize_polygons(raw) -> list:
    """Validate camera polygons: unique names with >=3 normalized points.

    A zone's function is decided by whether the camera's ``zones`` field
    references its name, so only the geometry is stored here.
    """
    if not isinstance(raw, list):
        return []
    result = []
    for zone in raw:
        if not isinstance(zone, dict):
            continue
        name = str(zone.get("name") or "").strip()
        points = []
        for point in zone.get("points") or []:
            try:
                x, y = float(point[0]), float(point[1])
            except (TypeError, ValueError, IndexError):
                continue
            if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
                points.append([x, y])
        if not name or len(points) < 3:
            continue
        result.append({"name": name, "points": points})
    return result


def _normalize_zone_list(value) -> list:
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _normalize_destination(value, default="mqtt") -> str:
    destination = str(value or "").strip().lower()
    return destination if destination in ("mqtt", "webhook") else default


def _normalize_port(value, default=1883) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 0 < port <= 65535 else default


def _normalize_destination_fields(config):
    config.destination_type = _normalize_destination(getattr(config, "destination_type", None))
    config.webhook_url = str(getattr(config, "webhook_url", "") or "").strip()
    config.mqtt_use_frigate = _as_bool(getattr(config, "mqtt_use_frigate", True), True)
    config.mqtt_destination_server = (
        str(getattr(config, "mqtt_destination_server", "") or "localhost").strip() or "localhost"
    )
    config.mqtt_destination_port = _normalize_port(getattr(config, "mqtt_destination_port", 1883))
    config.mqtt_destination_username = str(getattr(config, "mqtt_destination_username", "") or "")
    config.mqtt_destination_password = str(getattr(config, "mqtt_destination_password", "") or "")
    config.mqtt_destination_auth_enabled = _as_bool(
        getattr(config, "mqtt_destination_auth_enabled", False), False
    )
    config.notification_zones = _normalize_zone_list(
        getattr(config, "notification_zones", [])
    )
    return config


def _normalize_expiry_hours(value, default=24) -> int:
    try:
        hours = int(float(value))
    except (TypeError, ValueError):
        return default
    return hours if hours > 0 else default


def _normalize_expiry_action(value, default="disable") -> str:
    action = str(value or "").strip().lower()
    return action if action in ("disable", "delete") else default


def create_default_config(config_path: str):
    """Create a config.yml with default values if it does not exist."""
    if os.path.exists(config_path):
        return False
    os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
    with open(config_path, "w") as file:
        yaml.safe_dump(DEFAULT_CONFIG, file, sort_keys=False)
    print(f"Created default config at {config_path}")
    return True


def get_yaml_config() -> dict[Any, Any] | Config:
    local = os.getenv("LOCAL", "True").lower() == "true"
    config_dir = "config" if local else "/config"

    # Load YAML content
    if os.getenv("SKIP_CONFIG", "false").lower() == "true":
        return {}
    config_path = os.path.join(config_dir, "config.yml")
    create_default_config(config_path)
    with open(config_path, "r") as file:
        data = yaml.safe_load(file) or {}

    # Helper to resolve paths
    def resolve_path(path: str) -> str:
        if path and not path.startswith("/"):
            # Already prefixed with the config dir (e.g. re-saving a resolved
            # path) — keep it as-is so saving config.yml never doubles paths.
            if path == config_dir or path.startswith(config_dir + os.sep):
                return path
            return os.path.join(config_dir, path)
        return path

    pr = data.get("plate_recogniser") or {}
    cameras = _normalize_cameras(pr.get("cameras"))
    db_path = resolve_path(pr.get("db_path", "platebook.db"))
    log_file_path = resolve_path(pr.get("log_file_path", "late_recogniser.log"))
    snapshots_path = resolve_path(pr.get("snapshots_path", "snapshots"))
    clips_path = resolve_path(pr.get("clips_path", "clips"))
    test_stream_dir = resolve_path(pr.get("test_stream_dir", "test_stream"))

    log_max_mb = _as_int(pr.get("log_max_mb", 10), 10, 0)
    log_backups = _as_int(pr.get("log_backups", 3), 3, 0)

    # Frigate connection: host/port fields (frigate_url kept for backward compat)
    frigate_host_val = pr.get("frigate_host")
    frigate_port_val = pr.get("frigate_port", 5000)
    frigate_url_val = pr.get("frigate_url") or "http://localhost:5000"
    if frigate_host_val:
        try:
            frigate_port_val = int(frigate_port_val or 5000)
        except (TypeError, ValueError):
            frigate_port_val = 5000
        frigate_url_val = f"http://{frigate_host_val}:{frigate_port_val}"
    else:
        # legacy config: parse the URL into host/port
        try:
            from urllib.parse import urlparse
            parsed = urlparse(frigate_url_val)
            frigate_host_val = parsed.hostname or "localhost"
            frigate_port_val = parsed.port or 5000
        except Exception:
            frigate_host_val, frigate_port_val = "localhost", 5000

    # Bounded pools: the old 500-worker executor let replay jobs, MQTT tasks and
    # 30-second "sleeping" reset tasks pile up until RSS reached the GB range.
    executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="platebook")
    replay_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="replay")
    default_objects = ["car", "motorcycle", "bus"]
    # Construct and return Config object
    return _normalize_config(Config(
        fuzzy_match=pr.get("fuzzy_match", 0.9),
        frigate_host=frigate_host_val,
        frigate_port=frigate_port_val,
        frigate_url=frigate_url_val,
        plate_events_table_name=pr.get("plate_events_table_name", "plate_events"),
        events_table_name=pr.get(
            "events_table_name", pr.get("event_table_name", "events")),
        detection_resize_factor=pr.get("detection_resize_factor", 1.0),
        plates_table_name=pr.get("plates_table_name", "plates"),
        guest_plate_expiry_hours=pr.get("guest_plate_expiry_hours", 24),
        guest_plate_expiry_action=pr.get("guest_plate_expiry_action", "disable"),
        config_dir=config_dir,
        db_path=db_path,
        schedular_interval_in_minutes=pr.get("schedular_interval_in_minutes", 60),
        detection_timeout_in_sec=pr.get("detection_timeout_in_sec", 120),
        test_stream_dir=test_stream_dir,
        log_file_path=log_file_path,
        log_max_mb=log_max_mb,
        log_backups=log_backups,
        snapshots_path=snapshots_path,
        clips_path=clips_path,
        executor=executor,
        replay_executor=replay_executor,
        frame_skip=pr.get("frame_skip", 5),
        detection_mode=pr.get("detection_mode", "continuous") or "continuous",
        continuous_motion_threshold=pr.get("continuous_motion_threshold", 20),
        continuous_event_window_sec=pr.get("continuous_event_window_sec", 30),
        continuous_vehicle_model=pr.get("continuous_vehicle_model", "rf-detr-nano-384-coco"),
        continuous_retrigger_sec=pr.get("continuous_retrigger_sec", 60),
        continuous_vehicle_confidence=pr.get("continuous_vehicle_confidence", 0.5),
        continuous_direction_growth=pr.get("continuous_direction_growth", 15.0),
        default_objects=default_objects,
        mqtt_server=pr.get("mqtt_server") or "localhost",
        manufacturer=pr.get("manufacturer") or "PlateBook",
        mqtt_port=pr.get("mqtt_port", 1883),
        mqtt_username=pr.get("mqtt_username"),
        server_host=pr.get("server_host") or "localhost",
        server_port=pr.get("server_port", 5556),
        mqtt_password=pr.get("mqtt_password"),
        mqtt_auth_enabled=_as_bool(pr.get("mqtt_auth_enabled"), False),
        frigate_username=pr.get("frigate_username"),
        frigate_password=pr.get("frigate_password"),
        frigate_auth_enabled=_as_bool(pr.get("frigate_auth_enabled"), False),
        frigate_mqtt_topic=(
            pr.get("frigate_mqtt_topic")
            or pr.get("main_topic")  # legacy config files
            or "frigate"
        ),
        discovery_topic=pr.get("discovery_topic") or "homeassistant",
        notification_zones=_normalize_zone_list(pr.get("notification_zones")),
        destination_type=_normalize_destination(pr.get("destination_type"), "mqtt"),
        webhook_url=str(pr.get("webhook_url") or "").strip(),
        mqtt_use_frigate=_as_bool(pr.get("mqtt_use_frigate"), True),
        mqtt_destination_server=(
            str(pr.get("mqtt_destination_server") or "localhost").strip() or "localhost"
        ),
        mqtt_destination_port=_normalize_port(pr.get("mqtt_destination_port", 1883)),
        mqtt_destination_username=str(pr.get("mqtt_destination_username") or ""),
        mqtt_destination_password=str(pr.get("mqtt_destination_password") or ""),
        mqtt_destination_auth_enabled=_as_bool(
            pr.get("mqtt_destination_auth_enabled"), False),
        days_to_keep_media=pr.get("days_to_keep_media", 7),
        keep_min_events=pr.get("keep_min_events", 50),
        binary_sensor_reset_in_sec=pr.get("binary_sensor_reset_in_sec", 30),
        cameras=cameras,
        objects=pr.get("objects", []),
        fast_alpr=FastAlprConfig(
            plate_detector_model=(pr.get("fast_alpr") or {}).get("plate_detector_model"),
            ocr_model=(pr.get("fast_alpr") or {}).get("ocr_model"),
        ),
        logger_level=pr.get("logger_level"),
    ))


def config_to_dict(config: Config) -> dict:
    """Serialize a Config object into a YAML/JSON-friendly dict."""
    data = {
        "plate_recogniser": {
            "fuzzy_match": config.fuzzy_match,
            "frigate_url": config.frigate_url,
            "frigate_host": config.frigate_host,
            "frigate_port": config.frigate_port,
            "mqtt_server": config.mqtt_server,
            "mqtt_port": config.mqtt_port,
            "mqtt_username": config.mqtt_username,
            "mqtt_password": config.mqtt_password,
            "server_host": config.server_host,
            "server_port": config.server_port,
            "db_path": config.db_path,
            "log_file_path": config.log_file_path,
            "log_max_mb": config.log_max_mb,
            "log_backups": config.log_backups,
            "snapshots_path": config.snapshots_path,
            "clips_path": config.clips_path,
            "test_stream_dir": config.test_stream_dir,
            "manufacturer": config.manufacturer,
            "mqtt_auth_enabled": config.mqtt_auth_enabled,
            "frigate_username": config.frigate_username,
            "frigate_password": config.frigate_password,
            "frigate_auth_enabled": config.frigate_auth_enabled,
            "frigate_mqtt_topic": config.frigate_mqtt_topic,
            "discovery_topic": config.discovery_topic,
            "destination_type": config.destination_type,
            "webhook_url": config.webhook_url,
            "mqtt_use_frigate": config.mqtt_use_frigate,
            "mqtt_destination_server": config.mqtt_destination_server,
            "mqtt_destination_port": config.mqtt_destination_port,
            "mqtt_destination_username": config.mqtt_destination_username,
            "mqtt_destination_password": config.mqtt_destination_password,
            "mqtt_destination_auth_enabled": config.mqtt_destination_auth_enabled,
            "notification_zones": config.notification_zones,
            "days_to_keep_media": config.days_to_keep_media,
            "keep_min_events": config.keep_min_events,
            "binary_sensor_reset_in_sec": config.binary_sensor_reset_in_sec,
            "detection_timeout_in_sec": config.detection_timeout_in_sec,
            "schedular_interval_in_minutes": config.schedular_interval_in_minutes,
            "detection_resize_factor": config.detection_resize_factor,
            "frame_skip": config.frame_skip,
            "detection_mode": config.detection_mode,
            "continuous_motion_threshold": config.continuous_motion_threshold,
            "continuous_event_window_sec": config.continuous_event_window_sec,
            "continuous_vehicle_model": config.continuous_vehicle_model,
            "continuous_retrigger_sec": config.continuous_retrigger_sec,
            "continuous_vehicle_confidence": config.continuous_vehicle_confidence,
            "continuous_direction_growth": config.continuous_direction_growth,
            "events_table_name": config.events_table_name,
            "plate_events_table_name": config.plate_events_table_name,
            "plates_table_name": config.plates_table_name,
            "guest_plate_expiry_hours": config.guest_plate_expiry_hours,
            "guest_plate_expiry_action": config.guest_plate_expiry_action,
            "logger_level": config.logger_level,
            "objects": config.objects,
            "fast_alpr": {
                "plate_detector_model": config.fast_alpr.plate_detector_model if config.fast_alpr else None,
                "ocr_model": config.fast_alpr.ocr_model if config.fast_alpr else None,
            },
            "cameras": [
                {
                    "name": cam.name,
                    "rtsp_url": cam.rtsp_url,
                    "video_file_name": cam.video_file_name,
                    "enabled": cam.enabled,
                    "zones": cam.zones,
                    "polygons": cam.polygons or [],
                    "direction_invert": bool(getattr(cam, "direction_invert", False)),
                }
                for cam in (config.cameras or [])
            ],
        }
    }
    return data


def save_yaml_config(config: Config):
    """Persist the current Config back to the YAML config file."""
    config_dir = getattr(config, "config_dir", None) or "config"
    config_path = os.path.join(config_dir, "config.yml")
    os.makedirs(config_dir, exist_ok=True)
    data = config_to_dict(config)
    with open(config_path, "w") as file:
        yaml.safe_dump(data, file, sort_keys=False)


SCALAR_FIELDS = {
    "fuzzy_match", "frigate_url", "frigate_host", "frigate_port", "mqtt_server", "mqtt_port",
    "mqtt_username", "mqtt_password", "server_host", "server_port", "db_path",
    "log_file_path", "snapshots_path", "clips_path", "test_stream_dir",
    "log_max_mb", "log_backups", "manufacturer",
    "frigate_mqtt_topic", "discovery_topic", "days_to_keep_media",
    "keep_min_events", "binary_sensor_reset_in_sec", "detection_timeout_in_sec",
    "schedular_interval_in_minutes", "detection_resize_factor",
    "detection_mode", "continuous_motion_threshold",
    "continuous_event_window_sec", "continuous_vehicle_model",
    "continuous_vehicle_confidence", "continuous_retrigger_sec",
    "continuous_direction_growth", "frame_skip", "events_table_name",
    "plate_events_table_name", "plates_table_name", "guest_plate_expiry_hours",
    "guest_plate_expiry_action", "logger_level", "mqtt_auth_enabled",
    "frigate_auth_enabled", "frigate_username", "frigate_password",
    "destination_type", "webhook_url", "mqtt_use_frigate",
    "mqtt_destination_server", "mqtt_destination_port",
    "mqtt_destination_username", "mqtt_destination_password",
    "mqtt_destination_auth_enabled", "notification_zones",
}


def apply_config_updates(config: Config, updates: dict) -> Config:
    """Apply a flat dict of config field updates to the Config object.

    Accepts either top-level fields or a ``plate_recogniser`` mapping;
    scalars, booleans, numeric values, cameras and nested fast_alpr settings
    are normalized so runtime code always sees valid types.
    """
    updates = updates if isinstance(updates, dict) else {}
    pr = updates.get("plate_recogniser")
    if not isinstance(pr, dict):
        pr = {}
    top_level = {k: v for k, v in updates.items() if k != "plate_recogniser"}

    for field_name in SCALAR_FIELDS:
        if field_name in top_level:
            setattr(config, field_name, top_level[field_name])
        if field_name in pr:
            setattr(config, field_name, pr[field_name])

    # Legacy name still accepted from older API clients / config files.
    legacy_topic = top_level.get("main_topic", pr.get("main_topic"))
    if legacy_topic is not None and "frigate_mqtt_topic" not in top_level and "frigate_mqtt_topic" not in pr:
        config.frigate_mqtt_topic = legacy_topic
    # Legacy singular key for events table.
    if "event_table_name" in pr and "events_table_name" not in pr:
        config.events_table_name = pr["event_table_name"]

    if (
        "frigate_host" in top_level or "frigate_port" in top_level
        or "frigate_host" in pr or "frigate_port" in pr
    ):
        host = str(config.frigate_host or "localhost").strip() or "localhost"
        port = _normalize_port(config.frigate_port, 5000)
        config.frigate_url = f"http://{host}:{port}"

    objects = pr.get("objects", top_level.get("objects"))
    if isinstance(objects, list):
        config.objects = list(objects)
    if isinstance(pr.get("fast_alpr"), dict):
        fa = pr["fast_alpr"]
        if config.fast_alpr is None:
            config.fast_alpr = FastAlprConfig()
        if "plate_detector_model" in fa:
            config.fast_alpr.plate_detector_model = fa["plate_detector_model"]
        if "ocr_model" in fa:
            config.fast_alpr.ocr_model = fa["ocr_model"]
    if isinstance(pr.get("cameras"), list):
        config.cameras = _normalize_cameras(pr["cameras"])

    _normalize_config(config)
    return _normalize_destination_fields(config)
