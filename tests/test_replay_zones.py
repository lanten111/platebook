import numpy as np
from types import SimpleNamespace as NS

from modules.replay.overlay import _camera_zones, _draw_zones, _zone_color


def _camera(zones=None, first="", last=""):
    return NS(
        name="outside_gate",
        polygons=[
            {"name": "First zone", "points": [[0.0, 1.0], [0.5, 1.0], [0.5, 0.5]]},
            {"name": "Last zone", "points": [[0.9, 0.2], [1.0, 0.2], [1.0, 0.4], [0.9, 0.4]]},
        ],
        zones=zones or [],
        first_zone=first,
        last_zone=last,
    )


def test_zone_color_follows_the_wired_role():
    cam = _camera(zones=["Last zone"], first="First zone", last="Last zone")
    assert _zone_color("Last zone", cam) == (0, 255, 0)       # include wins
    assert _zone_color("First zone", cam) == (0, 165, 255)    # first marker
    unwired = _camera()                                       # no roles wired
    assert _zone_color("Last zone", unwired) == (255, 255, 255)


def test_camera_zones_lookup_by_name():
    config = NS(cameras=[_camera()])
    assert _camera_zones(config, "outside_gate").name == "outside_gate"
    assert _camera_zones(config, "unknown") is None
    assert _camera_zones(config, None) is None


def test_draw_zones_paints_the_polygon_edge():
    """The polygon outline lands where the normalized points predict, scaled
    to the replay's encode resolution."""
    cam = _camera(zones=["Last zone"])
    frame = np.zeros((180, 320, 3), dtype=np.uint8)  # 320x180
    _draw_zones(frame, cam, (320, 180), font=1.1)
    # "Last zone" edge: the x=0.9 vertical line -> pixel x=288, y in 36..72
    col = frame[36:72, 287:290]
    assert (col == (0, 0, 255)).any(), "the Last zone outline must be red at x=0.9"
    # a pixel well outside any polygon stays untouched
    assert frame[10, 10, 0] == 0


def test_draw_zones_without_camera_is_a_noop():
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    _draw_zones(frame, None, (320, 180), font=1.1)
    assert not frame.any()
