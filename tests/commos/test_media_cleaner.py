# python
import datetime
import os
import tempfile

from platebook.video.helpers import clean_media_files, _media_id


def test_media_id_strips_multiple_extensions_and_dotted_ids():
    assert _media_id("1757970016.964859-1a2b.mp4") == "1757970016.964859-1a2b"
    assert _media_id("1a2b.mp4.temp") == "1a2b"
    assert _media_id("1a2b.webm") == "1a2b"
    assert _media_id("1a2b") == "1a2b"


def test_clean_media_files_removes_aged_and_orphans_across_all_dirs():
    root = tempfile.mkdtemp()
    clips = os.path.join(root, "clips")
    overlays = os.path.join(clips, "overlays")
    test_stream = os.path.join(root, "test_stream")
    snapshots = os.path.join(root, "snapshots")
    for d in (clips, overlays, test_stream, snapshots):
        os.makedirs(d, exist_ok=True)

    now = str(datetime.datetime.now())
    old = "2020-01-01 00:00:00.000000"
    items = [
        type("Item", (), {"event_id": "fresh", "created_at": now}),
        type("Item", (), {"event_id": "aged", "created_at": old}),
    ]
    files = {
        os.path.join(clips, "fresh.mp4"): True,
        os.path.join(clips, "aged.mp4"): False,
        os.path.join(clips, "aged.webm"): False,
        os.path.join(overlays, "aged.webm"): False,
        os.path.join(overlays, "aged.json"): False,
        os.path.join(test_stream, "aged.mp4"): False,
        os.path.join(test_stream, "fresh.mp4"): True,
        os.path.join(clips, "orphan.mp4.temp"): False,          # dotted Frigate id / multi-ext
        os.path.join(clips, "1757970016.964859-old.webm"): False,
    }
    for path, _ in files.items():
        with open(path, "wb") as f:
            f.write(b"x")

    config = type("Config", (), {"days_to_keep_media": 5})()
    removed = clean_media_files(
        config, items, "event_id", [clips, overlays, test_stream],
    )

    for path, should_survive in files.items():
        assert os.path.exists(path) is should_survive, path
    assert removed == 7


def test_clean_media_files_handles_timestamps_without_fractional_seconds():
    root = tempfile.mkdtemp()
    clips = os.path.join(root, "clips")
    os.makedirs(clips, exist_ok=True)

    items = [
        type("Item", (), {"event_id": "fresh", "created_at": str(datetime.datetime.now())}),
        type("Item", (), {"event_id": "aged", "created_at": "2020-01-01 00:00:00"}),
    ]
    for name in ("fresh.mp4", "aged.mp4"):
        with open(os.path.join(clips, name), "wb") as f:
            f.write(b"x")

    config = type("Config", (), {"days_to_keep_media": 5})()
    removed = clean_media_files(config, items, "event_id", [clips])

    assert os.path.exists(os.path.join(clips, "fresh.mp4")) is True
    assert os.path.exists(os.path.join(clips, "aged.mp4")) is False
    assert removed == 1


def test_clean_media_files_keeps_protected_aged_files(tmp_path):
    from datetime import datetime, timedelta
    from platebook.video.helpers import clean_media_files
    old = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S.000000")
    events = [{"event_id": "e1", "created_at": old}, {"event_id": "e2", "created_at": old}]
    (tmp_path / "e1.mp4").write_bytes(b"a")
    (tmp_path / "e2.mp4").write_bytes(b"b")
    config = type("Config", (), {"days_to_keep_media": 7})()
    removed = clean_media_files(config, events, "event_id", [str(tmp_path)], protected_ids={"e1"})
    assert removed == 1
    assert (tmp_path / "e1.mp4").exists()
    assert not (tmp_path / "e2.mp4").exists()
