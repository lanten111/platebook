from types import SimpleNamespace

from modules.notifications import notification_allowed
from platebook.zones import (
    anchor_from_box,
    filter_plate_results,
    filter_vehicle_detections,
    point_in_polygon,
    vehicle_anchor,
    zone_flags,
    zone_functions,
    zones_at,
)

SQUARE = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]
SMALL_SQUARE = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]]


def _zone(name, points):
    return {"name": name, "points": points}


def _camera(zones=()):
    return SimpleNamespace(
        zones=list(zones),
    )


def test_point_in_polygon():
    assert point_in_polygon(0.5, 0.5, SQUARE) is True
    assert point_in_polygon(0.1, 0.5, SQUARE) is False
    assert point_in_polygon(0.5, 0.9, SQUARE) is False
    assert point_in_polygon(0.2, 0.5, []) is False


def test_zone_functions_come_from_camera_fields():
    camera = _camera(zones=["driveway"])
    assert zone_functions(camera) == {
        "driveway": {"include"},
    }


def test_zone_flags_classify_by_field_membership():
    zones = [
        _zone("driveway", SQUARE),
        _zone("unwired", SQUARE),  # drawn but referenced by no field
    ]
    camera = _camera(zones=["driveway"])
    flags = zone_flags(0.5, 0.5, zones, camera)
    assert flags["included"] is True          # driveway includes the point
    assert flags["has_include"] is True
    # a zone referenced by no field is inert
    assert zone_flags(0.5, 0.5, [_zone("unwired", SQUARE)], camera)["included"] is False
    assert zone_flags(0.5, 0.5, [_zone("unwired", SQUARE)], camera)["has_include"] is False


def test_zones_at_returns_all_zone_names():
    zones = [_zone("driveway", SQUARE), _zone("gate", SMALL_SQUARE)]
    assert zones_at(0.5, 0.5, zones) == ["driveway", "gate"]
    assert zones_at(0.3, 0.3, zones) == ["driveway"]


def test_vehicle_anchor_uses_bottom_center():
    detection = SimpleNamespace(
        bounding_box=SimpleNamespace(x1=10, y1=20, x2=30, y2=80)
    )
    assert anchor_from_box((10, 20, 30, 80), 100, 100) == (0.2, 0.8)
    assert vehicle_anchor(detection, 100, 100) == (0.2, 0.8)
    assert vehicle_anchor(SimpleNamespace(), 100, 100) is None


def test_filter_vehicle_detections_respects_include_zones():
    camera = _camera(zones=["driveway"])
    zones = [_zone("driveway", SQUARE)]
    included = SimpleNamespace(bounding_box=(25, 25, 35, 35))  # inside include
    outside = SimpleNamespace(bounding_box=(5, 5, 10, 10))     # outside include
    kept = filter_vehicle_detections([included, outside], zones, 100, 100, camera)
    assert kept == [included]
    # no polygons at all -> nothing filtered
    assert filter_vehicle_detections([outside], [], 100, 100, camera) == [outside]
    # without a camera the zone functions are unknown -> nothing filtered
    assert filter_vehicle_detections([outside], zones, 100, 100) == [outside]


def test_filter_plate_results_uses_detection_box():
    camera = _camera(zones=["driveway"])
    zones = [_zone("driveway", SQUARE)]
    result = SimpleNamespace(detection=SimpleNamespace(bounding_box=(45, 45, 55, 55)))
    filtered = SimpleNamespace(detection=SimpleNamespace(bounding_box=(90, 90, 99, 99)))
    assert filter_plate_results([result, filtered], zones, 100, 100, camera) == [result]


def test_notification_zone_filter():
    config = SimpleNamespace(notification_zones=[])
    assert notification_allowed(config, ["driveway"]) is True
    config.notification_zones = ["gate", "driveway"]
    assert notification_allowed(config, ["driveway"]) is True
    assert notification_allowed(config, ["street"]) is False
    assert notification_allowed(config, []) is False
