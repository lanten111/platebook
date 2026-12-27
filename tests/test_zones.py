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
    zone_flags,
    zone_functions,
    zones_at,
)

SQUARE = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]
SMALL_SQUARE = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]]


def _zone(name, points):
    return {"name": name, "points": points}


def _camera(zones=(), first_zone="", last_zone=""):
    return SimpleNamespace(
        zones=list(zones),
        first_zone=first_zone, last_zone=last_zone,
    )


def test_point_in_polygon():
    assert point_in_polygon(0.5, 0.5, SQUARE) is True
    assert point_in_polygon(0.1, 0.5, SQUARE) is False
    assert point_in_polygon(0.5, 0.9, SQUARE) is False
    assert point_in_polygon(0.2, 0.5, []) is False


def test_zone_functions_come_from_camera_fields():
    camera = _camera(zones=["driveway"], first_zone="entry", last_zone="exit")
    assert zone_functions(camera) == {
        "driveway": {"include"},
        "entry": {"first"},
        "exit": {"last"},
    }


def test_zone_flags_classify_by_field_membership():
    zones = [
        _zone("driveway", SQUARE),
        _zone("entry", [[0.0, 0.0], [0.1, 0.0], [0.1, 1.0], [0.0, 1.0]]),
        _zone("unwired", SQUARE),  # drawn but referenced by no field
    ]
    camera = _camera(zones=["driveway"], first_zone="entry", last_zone="exit")
    flags = zone_flags(0.5, 0.5, zones, camera)
    assert flags["included"] is True          # driveway includes the point
    assert flags["has_include"] is True
    assert flags["first"] == [] and flags["last"] == []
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


def test_zone_sequence_and_direction_order():
    zones = [
        _zone("gate", [[0.0, 0.0], [0.3, 0.0], [0.3, 1.0], [0.0, 1.0]]),
        _zone("street", [[0.7, 0.0], [1.0, 0.0], [1.0, 1.0], [0.7, 1.0]]),
    ]
    # zones run from the house outwards: first marker = gate, last = street;
    # a car ENTERING travels street -> gate
    sequence = update_zone_sequence([], 0.9, 0.5, zones)
    assert sequence == ["street"]
    # the direction function is called on every plate read — one marker is
    # enough to decide (street marker seen = entering, per the fallback)
    assert resolve_direction_from_sequence(sequence, "gate", "street") == "entering"
    sequence = update_zone_sequence(sequence, 0.1, 0.5, zones)
    assert sequence == ["street", "gate"]
    assert resolve_direction_from_sequence(sequence, "gate", "street") == "entering"
    sequence = update_zone_sequence(sequence, 0.9, 0.5, zones)
    assert resolve_direction_from_sequence(sequence, "gate", "street") == "exiting"
    assert resolve_direction_from_sequence(sequence, None, "street") is None
    # only the GATE marker seen -> exiting (a car readable only at the house
    # end of the path is heading back out)
    assert resolve_direction_from_sequence(["gate"], "gate", "street") == "exiting"
    assert resolve_direction_from_sequence([], "gate", "street") is None


def test_direction_names_come_from_camera_fields():
    camera = SimpleNamespace(first_zone="First zone", last_zone="Last zone",
                             polygons=[_zone("ignored", SQUARE)])
    assert direction_names(camera) == ("first zone", "last zone")
    assert direction_names(SimpleNamespace(first_zone="A", last_zone="B",
                                           polygons=[])) == ("a", "b")


def test_notification_zone_filter():
    config = SimpleNamespace(notification_zones=[])
    assert notification_allowed(config, ["driveway"]) is True
    config.notification_zones = ["gate", "driveway"]
    assert notification_allowed(config, ["driveway"]) is True
    assert notification_allowed(config, ["street"]) is False
    assert notification_allowed(config, []) is False
