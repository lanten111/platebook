from datetime import datetime, timedelta
from types import SimpleNamespace

from platebook.metrics.store import (
    count_metrics,
    get_metrics_for_events,
    init_metrics_db,
    list_metrics,
    prune_metrics,
    save_event_metrics,
)


def _config(tmp_path):
    return SimpleNamespace(config_dir=str(tmp_path))


def _save(config, event_id, when, event_type="frigate"):
    save_event_metrics(
        config, event_id, "frigate", "driveway", when,
        {"headroom": 1.25, "read_ms": 7.6},
        {"status": "ok", "status_text": "Comfortably ahead", "rows": []},
        event_type=event_type,
        models={"plate_detector_model": "yolo-v9-t-640-license-plate-end2end",
                "ocr_model": "cct-s-v2-global-model", "vehicle_model": "rf-detr-nano-384-coco"},
        settings={"frame_skip": 5, "resize_factor": 1.0},
    )


def test_save_and_get_metrics(tmp_path):
    config = _config(tmp_path)
    init_metrics_db(config)
    # Live events pass a datetime object; strings are used for pruning tests.
    _save(config, "event-1", datetime(2026, 1, 10, 8, 0, 0))

    result = get_metrics_for_events(config, ["event-1"])

    assert result["event-1"]["timings"]["headroom"] == 1.25
    assert result["event-1"]["timings"]["read_ms"] == 7.6
    assert result["event-1"]["assessment"]["status"] == "ok"
    assert result["event-1"]["mode"] == "frigate"
    assert result["event-1"]["camera"] == "driveway"
    assert result["event-1"]["models"]["ocr_model"] == "cct-s-v2-global-model"
    assert result["event-1"]["settings"]["frame_skip"] == 5
    assert result["event-1"]["event_type"] == "frigate"


def test_missing_events_return_nothing(tmp_path):
    config = _config(tmp_path)
    init_metrics_db(config)
    assert get_metrics_for_events(config, ["missing"]) == {}
    assert get_metrics_for_events(config, []) == {}


def test_paginated_list_and_count_by_event_type(tmp_path):
    config = _config(tmp_path)
    init_metrics_db(config)
    for i in range(3):
        _save(config, f"debug-{i}", f"2026-01-10 0{i}:00:00.000000", event_type="debug")
    _save(config, "live-1", "2026-01-11 08:00:00.000000", event_type="continuous")

    assert count_metrics(config, "debug") == 3
    assert count_metrics(config, "continuous") == 1
    page = list_metrics(config, "debug", limit=2, offset=0)
    assert len(page) == 2
    assert all(row["event_type"] == "debug" for row in page)
    second = list_metrics(config, "debug", limit=2, offset=2)
    assert len(second) == 1
    assert second[0]["event_id"] not in {row["event_id"] for row in page}


def test_prune_uses_detected_at(tmp_path):
    config = _config(tmp_path)
    init_metrics_db(config)
    fmt = "%Y-%m-%d %H:%M:%S.%f"
    old = (datetime.now() - timedelta(days=30)).strftime(fmt)
    recent = datetime.now().strftime(fmt)
    _save(config, "old", old)
    _save(config, "recent", recent)

    prune_metrics(config, 7)

    remaining = get_metrics_for_events(config, ["old", "recent"])
    assert "old" not in remaining
    assert "recent" in remaining


def test_get_metrics_for_events_includes_detected_at(tmp_path):
    from modules.configuration.settings import Config
    from platebook.metrics.store import init_metrics_db, save_event_metrics, get_metrics_for_events
    cfg = Config(config_dir=str(tmp_path))
    init_metrics_db(cfg)
    save_event_metrics(cfg, "e1", "continuous", "cam", "2026-01-02 03:04:05.000000",
                       {"headroom": 1.2}, {"status": "warn", "rows": []})
    data = get_metrics_for_events(cfg, ["e1"])
    assert data["e1"]["detected_at"] == "2026-01-02 03:04:05.000000"


def test_prune_metrics_respects_keep_event_ids(tmp_path):
    from modules.configuration.settings import Config
    from platebook.metrics.store import init_metrics_db, save_event_metrics, prune_metrics, list_metrics
    cfg = Config(config_dir=str(tmp_path))
    init_metrics_db(cfg)
    save_event_metrics(cfg, "keep-event", "continuous", "cam", "2020-01-01 00:00:00.000000",
                       {"headroom": 1.0}, {"status": "ok", "rows": []})
    save_event_metrics(cfg, "old-event", "continuous", "cam", "2020-01-02 00:00:00.000000",
                       {"headroom": 1.0}, {"status": "ok", "rows": []})
    prune_metrics(cfg, 7, keep_event_ids={"keep-event"})
    ids = {row["event_id"] for row in list_metrics(cfg, None, 10, 0)}
    assert "keep-event" in ids
    assert "old-event" not in ids
