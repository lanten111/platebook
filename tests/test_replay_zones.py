import numpy as np
from types import SimpleNamespace as NS

from modules.replay.overlay import _camera_zones, _draw_zones, _zone_color


def _camera(zones=None, first="", last=""):
    return NS(
        name="outside_gate",
        polygons=[
            {"name": "Zone 1", "points": [[0.0, 1.0], [0.5, 1.0], [0.5, 0.5]]},
            {"name": "Trigger zone", "points": [[0.9, 0.2], [1.0, 0.2], [1.0, 0.4], [0.9, 0.4]]},
        ],
        zones=zones or [],
    )


def test_zone_color_follows_the_wired_role():
    cam = _camera(zones=["Zone 1"])
    assert _zone_color("Zone 1", cam) == (0, 255, 0)       # wired via zones -> green
    unwired = _camera()                                      # no roles wired
    assert _zone_color("Zone 1", unwired) == (255, 255, 255)


def test_camera_zones_lookup_by_name():
    config = NS(cameras=[_camera()])
    assert _camera_zones(config, "outside_gate").name == "outside_gate"
    assert _camera_zones(config, "unknown") is None
    assert _camera_zones(config, None) is None


def test_draw_zones_paints_the_polygon_edge():
    """The polygon outline lands where the normalized points predict, scaled
    to the replay's encode resolution."""
    cam = _camera(zones=["Zone 1"])
    frame = np.zeros((180, 320, 3), dtype=np.uint8)  # 320x180
    _draw_zones(frame, cam, (320, 180), font=1.1)
    # "Zone 1" polygon covers x in [0, 0.5], y in [0.5, 1.0]. Pixel (160, 150)
    # sits on its right edge.
    col = frame[120:179, 159:161]
    assert (col == (0, 255, 0)).any(), "the Zone 1 outline must be green at x=0.5"
    # a pixel well outside any polygon stays untouched
    assert frame[10, 10, 0] == 0


def test_draw_zones_without_camera_is_a_noop():
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    _draw_zones(frame, None, (320, 180), font=1.1)
    assert not frame.any()
