from datetime import datetime
from unittest.mock import patch

import pytest
from platebook.video.helpers import is_invalid_event, initialize_video, delete_old_entries


@patch("platebook.video.helpers.delete_from_table")
@patch("os.remove")
@patch("os.path.isfile")
@patch("os.listdir")
def test_clean_old_media_no_unmapped_files(mock_listdir, mock_is_file, mock_remove, mock_delete):
    mock_delete.return_value = True
    mock_remove.return_value = True
    mock_is_file.return_value = True
    mock_listdir.return_value = []

    now = detected_at = datetime.now()

    config = type("Config", (), {"days_to_keep_media": 5}, )()
    items = [
        type("Item", (), {"id": 1, "created_at": "2023-01-01 00:00:00.000000"}),
        type("Item", (), {"id": 2, "created_at": "2023-01-01 00:00:00.000000"}),
        type("Item", (), {"id": 3, "created_at": str(now)}),
    ]
    items_dir = "/path/to/media"
    item_extension = "mp4"
    id_column_name = "id"
    table_name = "events"
    delete_old_entries(config, items, items_dir, item_extension, id_column_name, table_name)

    calls = mock_delete.call_args_list
    assert calls[0] == ((config,), {'where': 'id = ?', 'params': (1,), 'table': table_name})
    assert calls[1] == ((config,), {'where': 'id = ?', 'params': (2,), 'table': table_name})
    assert mock_delete.call_count == 2
    assert mock_remove.call_count == 2
    assert mock_is_file.call_count == 2

@patch("platebook.video.helpers.delete_from_table")
@patch("os.remove")
@patch("os.path.isfile")
@patch("os.listdir")
def test_clean_old_media_with_unmapped_files(mock_listdir, mock_is_file, mock_remove, mock_delete):
    mock_delete.return_value = True
    mock_remove.return_value = True
    mock_is_file.return_value = True
    mock_listdir.return_value = ["3.mp4", "orphan.mp4", "tempfile.mp4.temp"]

    now = detected_at = datetime.now()

    config = type("Config", (), {"days_to_keep_media": 5}, )()
    items = [
        type("Item", (), {"id": "1", "created_at": "2023-01-01 00:00:00.000000"}),
        type("Item", (), {"id": "2", "created_at": "2023-01-01 00:00:00.000000"}),
        type("Item", (), {"id": "3", "created_at": str(now)}),
    ]
    items_dir = "/path/to/media"
    item_extension = "mp4"
    id_column_name = "id"
    table_name = "events"
    delete_old_entries(config, items, items_dir, item_extension, id_column_name, table_name)

    calls = mock_delete.call_args_list
    assert calls[0] == ((config,), {'where': 'id = ?', 'params': ("1",), 'table': table_name})
    assert calls[1] == ((config,), {'where': 'id = ?', 'params': ('2',), 'table': table_name})
    assert mock_delete.call_count == 2
    assert mock_remove.call_count == 4
    assert mock_is_file.call_count == 4


@patch("platebook.video.helpers.delete_from_table")
@patch("os.remove")
@patch("os.path.isfile")
@patch("os.listdir")
def test_clean_old_media_without_fractional_seconds(mock_listdir, mock_is_file, mock_remove, mock_delete):
    mock_listdir.return_value = []
    mock_is_file.return_value = True
    config = type("Config", (), {"days_to_keep_media": 5})()
    items = [
        type("Item", (), {"id": 1, "created_at": "2020-01-01 00:00:00"}),
        type("Item", (), {"id": 2, "created_at": str(datetime.now())}),
    ]
    delete_old_entries(config, items, "/media", "mp4", "id", "events")

    assert mock_delete.call_count == 1
    assert mock_delete.call_args_list[0][1]["params"] == (1,)


@patch("platebook.video.helpers.delete_from_table")
@patch("os.remove")
@patch("os.path.isfile")
@patch("os.listdir")
def test_clean_old_media_keeps_protected_newest_events(mock_listdir, mock_is_file, mock_remove, mock_delete):
    mock_is_file.return_value = True
    mock_listdir.return_value = []
    config = type("Config", (), {"days_to_keep_media": 1, "keep_min_events": 1})()
    items = [
        type("Item", (), {"event_id": "old-keep", "created_at": "2020-01-02 00:00:00.000000"}),
        type("Item", (), {"event_id": "old-drop", "created_at": "2020-01-01 00:00:00.000000"}),
    ]
    from platebook.video.helpers import newest_ids
    protected = newest_ids(items, "event_id", 1)
    assert protected == {"old-keep"}
    delete_old_entries(config, items, "/media", "mp4", "event_id", "events", protected_ids=protected)
    # only the older unprotected row is deleted
    assert mock_delete.call_count == 1
    assert mock_delete.call_args.kwargs["params"] == ("old-drop",)
