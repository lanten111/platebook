from types import SimpleNamespace

from modules.notifications import notification_allowed
from platebook.zones import (
    anchor_from_box,
    direction_names,
    filter_plate_results,
    filter_vehicle_detections,
    point_in_polygon,
    resolve_direction_from_sequence,
    update_zone_sequence,
    vehicle_anchor,
    zones_at,
)

SQUARE = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]
SMALL_SQUARE = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]]


def _zone(name, role, points):
    return {"name": name, "role": role, "points": points}


def test_point_in_polygon():
    assert point_in_polygon(0.5, 0.5, SQUARE) is True
    assert point_in_polygon(0.1, 0.5, SQUARE) is False
    assert point_in_polygon(0.5, 0.9, SQUARE) is False
    assert point_in_polygon(0.2, 0.5, []) is False


def test_zones_at_filters_by_role():
    zones = [_zone("driveway", "include", SQUARE), _zone("gate", "trigger", SMALL_SQUARE)]
    assert zones_at(0.5, 0.5, zones) == ["driveway", "gate"]
    assert zones_at(0.5, 0.5, zones, roles=["trigger"]) == ["gate"]
    assert zones_at(0.3, 0.3, zones) == ["driveway"]


def test_vehicle_anchor_uses_bottom_center():
    detection = SimpleNamespace(
        bounding_box=SimpleNamespace(x1=10, y1=20, x2=30, y2=80)
    )
    assert anchor_from_box((10, 20, 30, 80), 100, 100) == (0.2, 0.8)
    assert vehicle_anchor(detection, 100, 100) == (0.2, 0.8)
    assert vehicle_anchor(SimpleNamespace(), 100, 100) is None


def test_filter_vehicle_detections_respects_include_and_exclude():
    zones = [_zone("driveway", "include", SQUARE), _zone("inside", "exclude", SMALL_SQUARE)]
    inside = SimpleNamespace(bounding_box=(45, 45, 55, 55))   # excluded
    included = SimpleNamespace(bounding_box=(25, 25, 35, 35))  # included
    outside = SimpleNamespace(bounding_box=(5, 5, 10, 10))     # outside include
    kept = filter_vehicle_detections([inside, included, outside], zones, 100, 100)
    assert kept == [included]
    assert filter_vehicle_detections([outside], [], 100, 100) == [outside]


def test_filter_plate_results_uses_detection_box():
    zones = [_zone("driveway", "include", SQUARE)]
    result = SimpleNamespace(detection=SimpleNamespace(bounding_box=(45, 45, 55, 55)))
    filtered = SimpleNamespace(detection=SimpleNamespace(bounding_box=(90, 90, 99, 99)))
    assert filter_plate_results([result, filtered], zones, 100, 100) == [result]


def test_zone_sequence_and_direction_order():
    zones = [
        _zone("entrance", "first", [[0.0, 0.0], [0.3, 0.0], [0.3, 1.0], [0.0, 1.0]]),
        _zone("exit", "last", [[0.7, 0.0], [1.0, 0.0], [1.0, 1.0], [0.7, 1.0]]),
    ]
    sequence = update_zone_sequence([], 0.1, 0.5, zones)
    assert sequence == ["entrance"]
    assert resolve_direction_from_sequence(sequence, "entrance", "exit") is None
    sequence = update_zone_sequence(sequence, 0.9, 0.5, zones)
    assert sequence == ["entrance", "exit"]
    assert resolve_direction_from_sequence(sequence, "entrance", "exit") == "entering"
    sequence = update_zone_sequence(sequence, 0.1, 0.5, zones)
    assert resolve_direction_from_sequence(sequence, "entrance", "exit") == "exiting"
    assert resolve_direction_from_sequence(sequence, None, "exit") is None


def test_direction_names_prefers_polygon_roles():
    camera = SimpleNamespace(
        first_zone="frigate-first", last_zone="frigate-last",
        polygons=[_zone("in", "first", SQUARE), _zone("out", "last", SMALL_SQUARE)],
    )
    assert direction_names(camera) == ("in", "out")
    assert direction_names(SimpleNamespace(first_zone="A", last_zone="B", polygons=[])) == ("a", "b")


def test_notification_zone_filter():
    config = SimpleNamespace(notification_zones=[])
    assert notification_allowed(config, ["driveway"]) is True
    config.notification_zones = ["gate", "driveway"]
    assert notification_allowed(config, ["driveway"]) is True
    assert notification_allowed(config, ["street"]) is False
    assert notification_allowed(config, []) is False
