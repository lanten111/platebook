from modules.configuration.settings import (
    Config,
    apply_config_updates,
    config_to_dict,
    _normalize_polygons,
)


def test_polygon_config_defaults():
    cfg = Config()
    assert cfg.cameras == []
    assert cfg.notification_zones == []
    data = config_to_dict(cfg)["plate_recogniser"]
    assert data["notification_zones"] == []


def test_apply_config_updates_polygons_and_zone_filter():
    cfg = Config()
    apply_config_updates(cfg, {
        "plate_recogniser": {
            "notification_zones": "driveway, gate ,",
            "cameras": [{
                "name": "c1",
                "rtsp_url": "rtsp://cam/1",
                "enabled": True,
                "zones": ["driveway"],
                "trigger_zones": [],
                "first_zone": "entrance",
                "last_zone": "exit",
                "polygons": [
                    {"name": "driveway", "points": [[0.1, 0.5], [0.9, 0.5], [0.9, 0.9]]},
                    {"name": "bad", "points": [[0.1, 0.1], [0.2, 0.2]]},
                    {"name": "outside", "points": [[1.5, 0.1], [0.2, 0.2], [0.3, 0.3]]},
                ],
            }],
        }
    })

    assert cfg.notification_zones == ["driveway", "gate"]
    assert len(cfg.cameras) == 1
    cam = cfg.cameras[0]
    assert cam.polygons == [
        {"name": "driveway", "points": [[0.1, 0.5], [0.9, 0.5], [0.9, 0.9]]},
    ]

    data = config_to_dict(cfg)["plate_recogniser"]
    assert data["cameras"][0]["polygons"] == cam.polygons
    assert data["notification_zones"] == ["driveway", "gate"]


def test_normalize_polygons_rejects_bad_values():
    assert _normalize_polygons(None) == []
    assert _normalize_polygons([{"name": "x", "points": [[0.1, 0.1]]}]) == []
    assert _normalize_polygons([{"name": "x", "points": [[2, 0.1], [0.2, 0.2], [0.3, 0.3]]}]) == []
    # legacy role values are dropped, the zone still validates
    assert _normalize_polygons([{"name": "x", "role": "include", "points": [[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]]}]) == [{"name": "x", "points": [[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]]}]
