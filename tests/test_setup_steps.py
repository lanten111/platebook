"""First-run setup checklist on the Events landing page."""
from types import SimpleNamespace

from modules.api.server import _setup_data
from platebook.setup_check import setup_steps as _setup_steps


def _config(**overrides):
    base = dict(
        detection_mode="frigate",
        frigate_host="localhost",
        mqtt_server="localhost",
        destination_type="mqtt",
        cameras=[],
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_default_detection_mode_is_continuous():
    from modules.configuration.settings import Config

    assert Config().detection_mode == "continuous"


def test_fresh_frigate_config_lists_required_steps():
    steps = _setup_steps(_config())
    assert len(steps) == 4
    assert [s["title"] for s in steps] == [
        "Frigate host", "Camera stream", "MQTT broker", "Register a plate"
    ]
    assert [s["done"] for s in steps] == [False, False, False, False]
    assert [s["required"] for s in steps] == [True, True, True, False]
    assert steps[0]["settingsTab"] == "connections"
    assert steps[1]["settingsTab"] == "cameras"
    assert "Frigate MQTT Host" in steps[2]["detail"]


def test_continuous_config_requires_camera_and_mqtt_broker():
    steps = _setup_steps(_config(detection_mode="continuous"))
    assert [s["title"] for s in steps] == ["Camera stream", "Destination", "Register a plate"]
    assert [s["required"] for s in steps] == [True, True, False]
    assert "Detection Destination → MQTT Host" in steps[1]["detail"]
    assert "Frigate" not in steps[1]["detail"]


def test_continuous_webhook_destination_skips_mqtt_step():
    steps = _setup_steps(_config(detection_mode="continuous", destination_type="webhook"))
    assert [s["title"] for s in steps] == ["Camera stream", "Register a plate"]


def test_configured_frigate_steps_are_done(monkeypatch):
    import modules.services.plates_service as plates_service

    monkeypatch.setattr(plates_service, "get_plates", lambda config: [{"plate_id": "p1"}])
    cfg = _config(
        frigate_host="192.168.1.2",
        mqtt_server="192.168.1.2",
        cameras=[SimpleNamespace(enabled=True, rtsp_url="rtsp://192.168.1.2:8554/gate")],
    )
    assert all(s["done"] for s in _setup_steps(cfg))
    assert all(s["done"] for s in _setup_steps(cfg, "continuous"))


def test_disabled_cameras_still_satisfy_camera_step():
    """Any camera with an RTSP URL counts as configured, enabled or not."""
    cfg = _config(
        detection_mode="continuous",
        cameras=[
            SimpleNamespace(enabled=False, rtsp_url="rtsp://192.168.1.2:8554/gate"),
            SimpleNamespace(enabled="false", rtsp_url="rtsp://192.168.1.2:8554/other"),
        ],
    )
    steps = _setup_steps(cfg, "continuous")
    assert steps[0]["title"] == "Camera stream"
    assert steps[0]["done"] is True

    cfg.cameras = []
    assert _setup_steps(cfg, "continuous")[0]["done"] is False


def test_setup_data_switches_steps_by_mode():
    cfg = _config(
        detection_mode="frigate",
        frigate_host="192.168.1.2",
        mqtt_server="192.168.1.2",
        cameras=[SimpleNamespace(enabled=True, rtsp_url="rtsp://192.168.1.2:8554/gate")],
    )
    data = _setup_data(cfg)
    assert data["mode"] == "frigate"
    assert [s["title"] for s in data["modes"]["frigate"]][0] == "Frigate host"
    assert [s["title"] for s in data["modes"]["continuous"]] == [
        "Camera stream", "Destination", "Register a plate"
    ]
    assert data["needsSetup"] is True   # no registered plates yet
