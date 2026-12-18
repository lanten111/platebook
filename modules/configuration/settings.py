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
    first_zone: Optional[str] = None
    last_zone: Optional[str] = None
    polygons: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class FastAlprConfig:
    plate_detector_model: Optional[str] = "yolo-v9-t-640-license-plate-end2end"
    ocr_model: Optional[str] = "cct-s-v2-global-model"


@dataclass
class Config:
    fuzzy_match: Optional[float] = None
    frigate_url: Optional[str] = None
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
    server_host: Optional[str] = None
    server_port: Optional[str] = None
    db_path: Optional[str] = None
    log_file_path: Optional[str] = None
    snapshots_path: Optional[str] = None
    clips_path: Optional[str] = None
    gifs_path: Optional[str] = None
    test_stream_dir: Optional[str] = None
    date_format: Optional[str] = None
    config_dir: Optional[str] = None
    table: Optional[str] = None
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
    days_to_keep_media: Optional[int] = None
    binary_sensor_reset_in_sec: Optional[int] = None
    cameras: List[Camera] = field(default_factory=list)
    objects: List[str] = field(default_factory=list)
    fast_alpr: FastAlprConfig = field(default_factory=FastAlprConfig)
    logger_level: Optional[str] = None
    detection_timeout_in_sec: Optional[int] = None
    schedular_interval_in_minutes: int = None
    detection_resize_factor: Optional[float] = 1.0
    frame_skip: Optional[int] = None
    detection_mode: str = "frigate"
    continuous_motion_threshold: int = 500
    continuous_inactivity_sec: int = 3
    continuous_event_window_sec: int = 30
    continuous_cooldown_sec: int = 5
    continuous_max_cameras: int = 3
    continuous_vehicle_model: str = "rf-detr-nano-384-coco"
    continuous_sweep_interval_sec: int = 0
    continuous_vehicle_confidence: float = 0.5
    continuous_confirm_hits: int = 1
    continuous_retrigger_sec: int = 60
    continuous_moving_px: int = 600
    events_table_name: str = None
    plate_events_table_name: str = None
    plates_table_name: Optional[str] = None
    guest_plate_expiry_hours: int = 24
    guest_plate_expiry_action: str = "disable"
    alpr: Optional[any] = None
    log_timings: bool = None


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
        "detection_mode": "frigate",
        "continuous_motion_threshold": 500,
        "continuous_inactivity_sec": 3,
        "continuous_event_window_sec": 30,
        "continuous_cooldown_sec": 5,
        "continuous_max_cameras": 3,
        "continuous_vehicle_model": "rf-detr-nano-384-coco",
        "continuous_sweep_interval_sec": 0,
        "continuous_confirm_hits": 1,
        "continuous_retrigger_sec": 60,
        "continuous_moving_px": 600,
        "continuous_vehicle_confidence": 0.5,
        "db_path": "platebook.db",
        "log_file_path": "plate_recogniser.log",
        "snapshots_path": "snapshots",
        "clips_path": "clips",
        "gifs_path": "gifs",
        "test_stream_dir": "test_stream",
        "days_to_keep_media": 7,
        "binary_sensor_reset_in_sec": 30,
        "schedular_interval_in_minutes": 60,
        "logger_level": "INFO",
        "log_timings": False,
        "manufacturer": "PlateBook",
        "date_format": "%Y-%m-%d_%H-%M-%S",
        "table": "plates",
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


def _normalize_polygons(raw) -> list:
    """Validate camera polygons: unique names with >=3 normalized points.

    A zone's function is decided by which camera field references its name
    (``zones``/``first_zone``/``last_zone``), so only the
    geometry is stored here.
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
    print("skip config "  + os.getenv("SKIP_CONFIG", "false"))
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

    cameras = []
    camera_dict = data.get("plate_recogniser", {}).get("cameras", {})
    for camera in camera_dict:
        cameras.append(
            Camera(
                rtsp_url=camera.get("rtsp_url", None),
                video_file_name=camera.get("video_file_name", None),
                enabled=camera.get("enabled", False),
                first_zone=camera.get("first_zone", None),
                last_zone=camera.get("last_zone", None),
                zones=camera.get("zones", []),
                polygons=_normalize_polygons(camera.get("polygons")),
                name=camera.get("name", []),
            )
        )

    db_path = resolve_path(data.get("plate_recogniser", {}).get("db_path", "platebook.db"))
    log_file_path = resolve_path(data.get("plate_recogniser", {}).get("log_file_path", "late_recogniser.log"))
    snapshots_path = resolve_path(data.get("plate_recogniser", {}).get("snapshots_path", "snapshots"))
    clips_path = resolve_path(data.get("plate_recogniser", {}).get("clips_path", "clips"))
    gifs_path = resolve_path(data.get("plate_recogniser", {}).get("gifs_path", "gifs"))
    test_stream_dir = resolve_path(data.get("plate_recogniser", {}).get("test_stream_dir", "test_stream"))

    # Frigate connection: host/port fields (frigate_url kept for backward compat)
    frigate_host_val = data.get("plate_recogniser", {}).get("frigate_host")
    frigate_port_val = data.get("plate_recogniser", {}).get("frigate_port", 5000)
    frigate_url_val = data.get("plate_recogniser", {}).get("frigate_url") or "http://localhost:5000"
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
    date_format = "%Y-%m-%d_%H-%M-%S"
    default_objects = ["car", "motorcycle", "bus"]
    table = "plates"
    # Construct and return Config object
    return Config(
        fuzzy_match=data.get("plate_recogniser", {}).get("fuzzy_match"),
        frigate_host=frigate_host_val,
        frigate_port=frigate_port_val,
        frigate_url=frigate_url_val,
        plate_events_table_name=data.get("plate_recogniser", {}).get("plate_events_table_name", "plate_events"),
        events_table_name=data.get("plate_recogniser", {}).get("event_table_name", "events"),
        detection_resize_factor=data.get("plate_recogniser", {}).get("detection_resize_factor", 1.0),
        plates_table_name=data.get("plate_recogniser", {}).get("plates_table_name", "plates"),
        guest_plate_expiry_hours=_normalize_expiry_hours(
            data.get("plate_recogniser", {}).get("guest_plate_expiry_hours"), 24
        ),
        guest_plate_expiry_action=_normalize_expiry_action(
            data.get("plate_recogniser", {}).get("guest_plate_expiry_action"), "disable"
        ),
        config_dir=config_dir,
        log_timings=data.get("plate_recogniser", {}).get("log_timings", False),
        db_path=db_path,
        schedular_interval_in_minutes=data.get("plate_recogniser", {}).get("schedular_interval_in_minutes", 60),
        detection_timeout_in_sec=data.get("plate_recogniser", {}).get("detection_timeout_in_sec", 120),
        test_stream_dir=test_stream_dir,
        log_file_path=log_file_path,
        snapshots_path=snapshots_path,
        clips_path=clips_path,
        gifs_path=gifs_path,
        executor=executor,
        replay_executor=replay_executor,
        frame_skip=data.get("plate_recogniser", {}).get("frame_skip", 5),
        detection_mode=data.get("plate_recogniser", {}).get("detection_mode", "frigate") or "frigate",
        continuous_motion_threshold=int(data.get("plate_recogniser", {}).get("continuous_motion_threshold", 500)),
        continuous_inactivity_sec=int(data.get("plate_recogniser", {}).get("continuous_inactivity_sec", 3)),
        continuous_event_window_sec=int(data.get("plate_recogniser", {}).get("continuous_event_window_sec", 30)),
        continuous_cooldown_sec=int(data.get("plate_recogniser", {}).get("continuous_cooldown_sec", 5)),
        continuous_max_cameras=int(data.get("plate_recogniser", {}).get("continuous_max_cameras", 3)),
        continuous_vehicle_model=data.get("plate_recogniser", {}).get("continuous_vehicle_model", "rf-detr-nano-384-coco") or "rf-detr-nano-384-coco",
        continuous_sweep_interval_sec=int(data.get("plate_recogniser", {}).get("continuous_sweep_interval_sec", 0)),
        continuous_confirm_hits=max(1, int(float(data.get("plate_recogniser", {}).get("continuous_confirm_hits", 1) or 1))),
        continuous_retrigger_sec=max(0, int(float(data.get("plate_recogniser", {}).get("continuous_retrigger_sec", 60) or 0))),
        continuous_moving_px=max(0, int(float(data.get("plate_recogniser", {}).get("continuous_moving_px", 600) or 0))),
        continuous_vehicle_confidence=float(data.get("plate_recogniser", {}).get("continuous_vehicle_confidence", 0.5) or 0.5),
        date_format=date_format,
        default_objects=default_objects,
        table=table,
        mqtt_server=data.get("plate_recogniser", {}).get("mqtt_server") or "localhost",
        manufacturer=data.get("plate_recogniser", {}).get("manufacturer") or "PlateBook",
        mqtt_port=data.get("plate_recogniser", {}).get("mqtt_port"),
        mqtt_username=data.get("plate_recogniser", {}).get("mqtt_username"),
        server_host=data.get("plate_recogniser", {}).get("server_host") or "localhost",
        server_port=data.get("plate_recogniser", {}).get("server_port"),
        mqtt_password=data.get("plate_recogniser", {}).get("mqtt_password"),
        mqtt_auth_enabled=bool(data.get("plate_recogniser", {}).get("mqtt_auth_enabled", False)),
        frigate_username=data.get("plate_recogniser", {}).get("frigate_username"),
        frigate_password=data.get("plate_recogniser", {}).get("frigate_password"),
        frigate_auth_enabled=bool(data.get("plate_recogniser", {}).get("frigate_auth_enabled", False)),
        frigate_mqtt_topic=(
            data.get("plate_recogniser", {}).get("frigate_mqtt_topic")
            or data.get("plate_recogniser", {}).get("main_topic")  # legacy config files
            or "frigate"
        ),
        discovery_topic=data.get("plate_recogniser", {}).get("discovery_topic") or "homeassistant",
        notification_zones=_normalize_zone_list(
            data.get("plate_recogniser", {}).get("notification_zones")
        ),
        destination_type=_normalize_destination(
            data.get("plate_recogniser", {}).get("destination_type"), "mqtt"
        ),
        webhook_url=str(data.get("plate_recogniser", {}).get("webhook_url") or "").strip(),
        mqtt_use_frigate=_as_bool(
            data.get("plate_recogniser", {}).get("mqtt_use_frigate"), True
        ),
        mqtt_destination_server=(
            str(data.get("plate_recogniser", {}).get("mqtt_destination_server") or "localhost").strip()
            or "localhost"
        ),
        mqtt_destination_port=_normalize_port(
            data.get("plate_recogniser", {}).get("mqtt_destination_port", 1883)
        ),
        mqtt_destination_username=str(
            data.get("plate_recogniser", {}).get("mqtt_destination_username") or ""
        ),
        mqtt_destination_password=str(
            data.get("plate_recogniser", {}).get("mqtt_destination_password") or ""
        ),
        mqtt_destination_auth_enabled=_as_bool(
            data.get("plate_recogniser", {}).get("mqtt_destination_auth_enabled"), False
        ),
        days_to_keep_media=data.get("plate_recogniser", {}).get("days_to_keep_media"),
        binary_sensor_reset_in_sec=data.get("plate_recogniser", {}).get("binary_sensor_reset_in_sec"),
        cameras=cameras,
        objects=data.get("plate_recogniser", {}).get("objects", []),
        fast_alpr=FastAlprConfig(
            plate_detector_model=data.get("plate_recogniser", {}).get("fast_alpr", {}).get("plate_detector_model"),
            ocr_model=data.get("plate_recogniser", {}).get("fast_alpr", {}).get("ocr_model"),
        ),
        logger_level=data.get("plate_recogniser", {}).get("logger_level"),
    )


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
            "snapshots_path": config.snapshots_path,
            "clips_path": config.clips_path,
            "gifs_path": config.gifs_path,
            "test_stream_dir": config.test_stream_dir,
            "date_format": config.date_format,
            "table": config.table,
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
            "binary_sensor_reset_in_sec": config.binary_sensor_reset_in_sec,
            "detection_timeout_in_sec": config.detection_timeout_in_sec,
            "schedular_interval_in_minutes": config.schedular_interval_in_minutes,
            "detection_resize_factor": config.detection_resize_factor,
            "frame_skip": config.frame_skip,
            "detection_mode": config.detection_mode,
            "continuous_motion_threshold": config.continuous_motion_threshold,
            "continuous_inactivity_sec": config.continuous_inactivity_sec,
            "continuous_event_window_sec": config.continuous_event_window_sec,
            "continuous_cooldown_sec": config.continuous_cooldown_sec,
            "continuous_max_cameras": config.continuous_max_cameras,
            "continuous_vehicle_model": config.continuous_vehicle_model,
            "continuous_sweep_interval_sec": config.continuous_sweep_interval_sec,
            "continuous_confirm_hits": config.continuous_confirm_hits,
            "continuous_retrigger_sec": config.continuous_retrigger_sec,
            "continuous_moving_px": config.continuous_moving_px,
            "continuous_vehicle_confidence": config.continuous_vehicle_confidence,
            "events_table_name": config.events_table_name,
            "plate_events_table_name": config.plate_events_table_name,
            "plates_table_name": config.plates_table_name,
            "guest_plate_expiry_hours": config.guest_plate_expiry_hours,
            "guest_plate_expiry_action": config.guest_plate_expiry_action,
            "log_timings": config.log_timings,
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
                    "first_zone": cam.first_zone,
                    "last_zone": cam.last_zone,
                    "polygons": cam.polygons or [],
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


def apply_config_updates(config: Config, updates: dict) -> Config:
    """Apply a flat dict of config field updates to the Config object.

    Supports nested keys using dot notation, e.g. "fast_alpr.ocr_model" or
    "cameras.0.name". Camera list entries can be targeted by index.
    """
    pr = updates.get("plate_recogniser") if isinstance(updates, dict) else None
    top_level = {k: v for k, v in updates.items() if k != "plate_recogniser"}

    # Simple top-level scalar fields
    simple_fields = {
        "fuzzy_match", "frigate_url", "frigate_host", "frigate_port", "mqtt_server", "mqtt_port",
        "mqtt_username", "mqtt_password", "server_host", "server_port", "db_path",
        "log_file_path", "snapshots_path", "clips_path", "gifs_path",
        "test_stream_dir", "date_format", "table", "manufacturer",
        "frigate_mqtt_topic", "discovery_topic", "days_to_keep_media",
        "binary_sensor_reset_in_sec", "detection_timeout_in_sec",
        "schedular_interval_in_minutes", "detection_resize_factor",
        "detection_mode", "continuous_motion_threshold",
        "continuous_inactivity_sec", "continuous_event_window_sec",
        "continuous_cooldown_sec",
        "continuous_max_cameras", "continuous_vehicle_model",
        "continuous_sweep_interval_sec", "continuous_vehicle_confidence",
        "continuous_confirm_hits", "continuous_moving_px",
        "continuous_retrigger_sec",
        "frame_skip", "events_table_name", "plate_events_table_name",
        "plates_table_name", "guest_plate_expiry_hours",
        "guest_plate_expiry_action", "log_timings", "logger_level",
        "mqtt_auth_enabled", "frigate_auth_enabled",
        "frigate_username", "frigate_password",
        "destination_type", "webhook_url", "mqtt_use_frigate",
        "mqtt_destination_server", "mqtt_destination_port",
        "mqtt_destination_username", "mqtt_destination_password",
        "mqtt_destination_auth_enabled", "notification_zones",
    }
    for field_name in simple_fields:
        if field_name in top_level:
            setattr(config, field_name, top_level[field_name])
    if "guest_plate_expiry_hours" in top_level:
        config.guest_plate_expiry_hours = _normalize_expiry_hours(config.guest_plate_expiry_hours)
    if "guest_plate_expiry_action" in top_level:
        config.guest_plate_expiry_action = _normalize_expiry_action(
            config.guest_plate_expiry_action, "disable"
        )

    # Legacy name still accepted from older API clients / config.yml files.
    if "main_topic" in top_level and "frigate_mqtt_topic" not in top_level:
        config.frigate_mqtt_topic = top_level["main_topic"]

    if pr is not None:
        # Simple scalar fields nested under plate_recogniser
        scalar_fields = {
            "fuzzy_match", "frigate_url", "frigate_host", "frigate_port", "mqtt_server", "mqtt_port",
            "mqtt_username", "mqtt_password", "server_host", "server_port",
            "db_path", "log_file_path", "snapshots_path", "clips_path",
            "gifs_path", "test_stream_dir", "date_format", "table",
            "manufacturer", "frigate_mqtt_topic",
            "discovery_topic", "days_to_keep_media",
            "binary_sensor_reset_in_sec", "detection_timeout_in_sec",
            "schedular_interval_in_minutes", "detection_resize_factor",
                "detection_mode", "continuous_motion_threshold",
            "continuous_inactivity_sec", "continuous_event_window_sec",
            "continuous_cooldown_sec",
            "continuous_max_cameras", "continuous_vehicle_model",
            "continuous_sweep_interval_sec", "continuous_vehicle_confidence",
            "continuous_confirm_hits", "continuous_moving_px",
            "continuous_retrigger_sec",
        "continuous_retrigger_sec",
            "frame_skip",
            "events_table_name", "plate_events_table_name",
            "plates_table_name", "guest_plate_expiry_hours",
            "guest_plate_expiry_action", "log_timings", "logger_level",
            "mqtt_auth_enabled", "frigate_auth_enabled",
            "frigate_username", "frigate_password",
            "destination_type", "webhook_url", "mqtt_use_frigate",
            "mqtt_destination_server", "mqtt_destination_port",
            "mqtt_destination_username", "mqtt_destination_password",
            "mqtt_destination_auth_enabled", "notification_zones",
        }
        for field_name in scalar_fields:
            if field_name in pr:
                setattr(config, field_name, pr[field_name])
        if "guest_plate_expiry_hours" in pr:
            config.guest_plate_expiry_hours = _normalize_expiry_hours(
                config.guest_plate_expiry_hours
            )
        if "guest_plate_expiry_action" in pr:
            config.guest_plate_expiry_action = _normalize_expiry_action(
                config.guest_plate_expiry_action, "disable"
            )
        if "main_topic" in pr and "frigate_mqtt_topic" not in pr:
            config.frigate_mqtt_topic = pr["main_topic"]

        # keep frigate_url in sync when host/port change
        if "frigate_host" in pr or "frigate_port" in pr:
            host = config.frigate_host or "localhost"
            try:
                port = int(config.frigate_port or 5000)
            except (TypeError, ValueError):
                port = 5000
            config.frigate_url = f"http://{host}:{port}"

        if isinstance(pr.get("objects"), list):
            config.objects = list(pr["objects"])
        if isinstance(pr.get("fast_alpr"), dict):
            fa = pr["fast_alpr"]
            if config.fast_alpr is None:
                config.fast_alpr = FastAlprConfig()
            if "plate_detector_model" in fa:
                config.fast_alpr.plate_detector_model = fa["plate_detector_model"]
            if "ocr_model" in fa:
                config.fast_alpr.ocr_model = fa["ocr_model"]
        if isinstance(pr.get("cameras"), list):
            config.cameras = []
            for cam_data in pr["cameras"]:
                config.cameras.append(
                    Camera(
                        name=cam_data.get("name"),
                        rtsp_url=cam_data.get("rtsp_url"),
                        video_file_name=cam_data.get("video_file_name"),
                        enabled=cam_data.get("enabled"),
                        zones=cam_data.get("zones", []),
                        first_zone=cam_data.get("first_zone"),
                        last_zone=cam_data.get("last_zone"),
                        polygons=_normalize_polygons(cam_data.get("polygons")),
                    )
                )

    return _normalize_destination_fields(config)
