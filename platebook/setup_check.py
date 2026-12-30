"""First-run setup checklist state shared by the UI and the watcher.

The landing page uses this to show what still needs configuring; the
continuous watcher uses ``setup_needed`` to defer MQTT connection attempts
until the user has finished setup.
"""


def _configured(value):
    text = str(value or "").strip().lower()
    return bool(text) and text not in ("localhost", "127.0.0.1", "none")


def setup_steps(config, mode=None):
    """Checklist steps for one detection mode.

    A fresh config points Frigate/MQTT at 'localhost' and has no cameras,
    so the landing page shows exactly what still needs configuring. Each
    step carries the Settings tab it links to.
    """
    mode = str(mode or getattr(config, "detection_mode", "continuous") or "continuous").strip().lower()
    # Any camera with an RTSP URL counts as configured, enabled or not —
    # the user can flip the enabled toggle once the rest of setup is done.
    has_camera = any(
        getattr(cam, "rtsp_url", None)
        for cam in (getattr(config, "cameras", None) or [])
    )
    try:
        from modules.services.plates_service import get_plates
        has_plates = bool(get_plates(config))
    except Exception:
        has_plates = False
    plate_step = {
        "title": "Register a plate",
        "detail": "Add new plates → get alerts for your own car",
        "done": has_plates,
        "tab": "plates",
        "settingsTab": None,
        "required": False,
    }
    camera_step = {
        "title": "Camera stream",
        "detail": "Settings → Cameras → camera with an RTSP URL",
        "done": has_camera,
        "tab": "settings",
        "settingsTab": "cameras",
        "required": True,
    }
    mqtt_step = {
        "title": "Destination" if mode == "continuous" else "MQTT broker",
        "detail": "Settings → Connections → Detection Destination → MQTT Host",
        "done": _configured(getattr(config, "mqtt_server", None)),
        "tab": "settings",
        "settingsTab": "connections",
        "required": True,
    }
    if mode == "continuous":
        steps = [camera_step]
        if str(getattr(config, "destination_type", "mqtt") or "mqtt").strip().lower() == "mqtt":
            steps.append(mqtt_step)
        steps.append(plate_step)
        return steps
    return [
        {
            "title": "Frigate host",
            "detail": "Settings → Connections → Frigate Host",
            "done": _configured(getattr(config, "frigate_host", None)),
            "tab": "settings",
            "settingsTab": "connections",
            "required": True,
        },
        camera_step,
        {**mqtt_step, "detail": "Settings → Connections → Frigate MQTT Host",
         "title": "MQTT broker"},
        plate_step,
    ]


def setup_data(config):
    """Setup state for both modes so switching mode updates the checklist
    immediately without a reload."""
    mode = str(getattr(config, "detection_mode", "continuous") or "continuous").strip().lower()
    if mode not in ("frigate", "continuous"):
        mode = "continuous"
    modes = {m: setup_steps(config, m) for m in ("frigate", "continuous")}
    return {
        "mode": mode,
        "modes": modes,
        "needsSetup": any(not s["done"] for s in modes[mode]),
    }


def setup_needed(config):
    """True while any setup step for the active mode is still incomplete."""
    return setup_data(config)["needsSetup"]
