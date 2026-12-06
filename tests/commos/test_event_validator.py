import pytest
from platebook.video.helpers import is_invalid_event, initialize_video


def test_valid_event():
    label = "car"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera1"
    current_camera = type("Camera", (), {"name": "Camera1", "enable": True, "zones":["zone1"]})()
    event_id = "event123"
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is False

def test_valid_event_with_no_configured_zones():
    label = "car"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera1"
    current_camera = type("Camera", (), {"name": "Camera1", "enable": True, "zones":[]})()
    event_id = "event123"
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is False


def test_invalid_event_when_zones_dont_match():
    label = "car"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera1"
    current_camera = type("Camera", (), {"name": "Camera1", "enable": True, "zones":["zone3"]})()
    event_id = "event123"
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is True

def test_invalid_event_when_label_dont_match():
    label = "person"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera1"
    current_camera = type("Camera", (), {"name": "Camera1", "enable": True, "zones":["zone3"]})()
    event_id = "event123"
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is True

def test_invalid_event_when_camera_disabled():
    label = "person"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera1"
    current_camera = type("Camera", (), {"name": "Camera1", "enable": False, "zones":["zone3"]})()
    event_id = "event123"
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is True

def test_invalid_event_when_camera_not_found():
    label = "car"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera2"
    current_camera = None
    event_id = "event123"
    config = type("Config", (), {"cameras": [] , "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is True

def test_invalid_event_when_no_matching_zones():
    label = "car"
    entered_zones = []
    event_camera = "Camera1"
    current_camera = type("Camera", (), {"name": "Camera1", "enable": True, "zones":["zone1"]})()
    event_id = "event123"
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is True

def test_invalid_event_with_no_configured_camera():
    label = "car"
    entered_zones = ["zone1", "zone2"]
    event_camera = "Camera1"
    current_camera = None
    event_id = "event123"
    config = type("Config", (), {"cameras": [], "default_objects": ["car"]},)()
    result = is_invalid_event(config, event_id, label, entered_zones, event_camera, current_camera)
    assert result is True



def test_objects_setting_controls_frigate_event_validation():
    camera = type("Camera", (), {"name": "cam", "enabled": True, "zones": []})()
    config = type("Config", (), {
        "cameras": [camera],
        "objects": ["car", "truck"],
        "default_objects": ["person"],
    })()
    assert is_invalid_event(config, "e1", "truck", [], "cam", camera) is False
    assert is_invalid_event(config, "e1", "person", [], "cam", camera) is True
