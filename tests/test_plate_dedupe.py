# python
import os
import tempfile
from unittest.mock import Mock, patch

import modules.detection.pipeline as sp


def _config():
    config = Mock()
    config.snapshots_path = tempfile.mkdtemp()
    config.fuzzy_match = 0.9
    config.executor = Mock()
    return config


def _result(text="ABC123", confidence=0.9):
    result = Mock()
    result.ocr.text = text
    result.ocr.confidence = confidence
    result.detection.bounding_box.x1 = 1
    result.detection.bounding_box.y1 = 2
    result.detection.bounding_box.x2 = 10
    result.detection.bounding_box.y2 = 20
    return result


def _run(config, results, matched=(None, None), existing=None):
    sp.plate_event_groups.clear()
    sp.plate_identified_store.clear()
    match_kwargs = {"side_effect": matched} if isinstance(matched, list) else {"return_value": matched}
    with patch("modules.detection.pipeline.get_plate_events_by_event", return_value=existing or []), \
         patch("modules.detection.pipeline.match_detected_plates", **match_kwargs), \
         patch("modules.detection.pipeline.create_plate_event") as mock_create, \
         patch("modules.detection.pipeline.update_plate_event") as mock_update, \
         patch("modules.detection.pipeline.cv2.imwrite") as mock_imwrite, \
         patch("modules.detection.pipeline.draw_annotations"), \
         patch("modules.detection.pipeline.update_plate"):
        identified = sp.process_results(
            config, "e1", results, [], "FRAME", None, "cam", Mock(), (100, 100), (100, 100), Mock(),
        )
    return identified, mock_create, mock_update, mock_imwrite


def test_variants_collapse_into_one_plate_event():
    config = _config()
    # TEST123 / TEST124 style variants of one physical plate
    results = [_result("ABC123", 0.9), _result("ABC12E", 0.7), _result("ABC123", 0.95)]
    identified, mock_create, mock_update, mock_imwrite = _run(config, results)

    assert not identified
    # one row created by the first read, updated once by the best read
    mock_create.assert_called_once()
    args, kwargs = mock_create.call_args
    assert args[1] == "e1-ABC123"
    assert kwargs["detected_plate"] == "ABC123"
    assert kwargs["confidence"] == "90%"

    mock_update.assert_called_once()
    uargs, ukwargs = mock_update.call_args
    assert uargs[1] == "e1-ABC123"
    assert ukwargs["detected_plate"] == "ABC123"
    assert ukwargs["confidence"] == "95%"


def test_registered_read_upgrades_unknown_group():
    config = _config()
    # first read: no match; second read: matches a registered plate above threshold
    matched_seq = [(None, None), ({"plate_id": "p1", "number": "ABC123", "enabled": 1}, 0.93)]
    results = [_result("ABC12E", 0.7), _result("ABC123", 0.9)]
    identified, mock_create, mock_update, mock_imwrite = _run(config, results, matched=matched_seq)

    assert identified is True
    # first read creates an unknown group, second read upgrades it in place
    mock_create.assert_called_once()
    args, kwargs = mock_create.call_args
    assert args[1] == "e1-ABC12E"
    assert kwargs["identified"] == 0

    mock_update.assert_called_once()
    uargs, ukwargs = mock_update.call_args
    assert uargs[1] == "e1-ABC12E"
    assert ukwargs["identified"] == 1
    assert ukwargs["plate_id"] == "p1"
    assert ukwargs["detected_plate"] == "ABC123"
    # MQTT trigger was submitted for the gate
    assert config.executor.submit.called


def test_identified_group_not_downgraded_by_unknown_read():
    config = _config()
    matched = ({"plate_id": "p1", "number": "ABC123", "enabled": 1}, 0.93)
    results = [_result("ABC123", 0.9)]
    identified, mock_create, _, _ = _run(config, results, matched=matched)
    assert identified is True
    mock_create.assert_called_once()

    # now an unknown lower read of the same physical plate arrives
    with patch("modules.detection.pipeline.match_detected_plates", return_value=(None, None)), \
         patch("modules.detection.pipeline.create_plate_event") as mock_create2, \
         patch("modules.detection.pipeline.update_plate_event") as mock_update2, \
         patch("modules.detection.pipeline.cv2.imwrite"), \
         patch("modules.detection.pipeline.draw_annotations"):
        # groups persist in the global store keyed by event
        sp.process_results(config, "e1", [_result("ABC12E", 0.5)], [], "FRAME", None, "cam", Mock(),
                           (100, 100), (100, 100), Mock())

    mock_create2.assert_not_called()
    mock_update2.assert_not_called()


def test_worse_read_does_not_downgrade_best_text():
    config = _config()
    results = [_result("ABC123", 0.95), _result("ABC12E", 0.7)]
    _, mock_create, mock_update, mock_imwrite = _run(config, results)

    mock_create.assert_called_once()
    args, kwargs = mock_create.call_args
    assert args[1] == "e1-ABC123"
    assert kwargs["detected_plate"] == "ABC123"
    assert kwargs["confidence"] == "95%"
    mock_update.assert_not_called()


def test_new_event_sends_mqtt_again():
    """Regression: the identify dedupe was global per plate — a second event
    with the same registered plate never published MQTT again."""
    config = _config()
    matched = ({"plate_id": "p1", "number": "ABC123", "enabled": 1}, 1.0)

    # first event sends
    identified, _, _, _ = _run(config, [_result("ABC123", 0.95)], matched=matched)
    assert identified is True
    first_submits = config.executor.submit.call_count

    # second event (same plate, new event id) publishes again
    identified2, _, _, _ = _run(config, [_result("ABC123", 0.95)], matched=matched)
    assert identified2 is True
    assert config.executor.submit.call_count > first_submits


def test_disabled_plate_is_not_identified_and_not_published():
    config = _config()
    matched = ({"plate_id": "p1", "number": "ABC123", "enabled": 0}, 1.0)
    identified, mock_create, _, _ = _run(config, [_result("ABC123", 0.9)], matched=matched)

    assert identified is False
    args, kwargs = mock_create.call_args
    assert kwargs["identified"] == 0
    assert kwargs["status"] == "disabled"
    # the MQTT send is never submitted for a disabled plate (last_seen update
    # is unrelated bookkeeping and allowed)
    submitted_fns = [str(c.args[0]) for c in config.executor.submit.call_args_list if c.args]
    assert not any("send_mqtt_message" in s for s in submitted_fns), submitted_fns


def test_exact_match_fields_belong_to_one_read():
    """A lower-confidence exact match upgrades a similar higher-confidence
    variant in place — the stored text, confidence and fuzzy_score must all
    come from the exact read, never a mix of two reads."""
    config = _config()
    matched_seq = [(None, None), ({"plate_id": "p1", "number": "LS29TTGP", "enabled": 0}, 1.0)]
    results = [_result("LS29TTG", 0.98), _result("LS29TTGP", 0.92)]
    identified, mock_create, mock_update, _ = _run(config, results, matched=matched_seq)

    assert identified is False
    mock_create.assert_called_once()
    mock_update.assert_called_once()
    uargs, ukwargs = mock_update.call_args
    assert uargs[1] == "e1-LS29TTG"          # same plate-event row (similar reads grouped)
    assert ukwargs["detected_plate"] == "LS29TTGP"
    assert ukwargs["confidence"] == "92%"
    assert ukwargs["fuzzy_score"] == 1.0
    assert ukwargs["status"] == "disabled"
    assert ukwargs["identified"] == 0

def test_new_lower_confidence_plate_gets_snapshot():
    """Every newly seen plate must get a snapshot, even if its confidence is
    lower than another plate already identified in the same event."""
    config = _config()
    # first: registered plate at 100%
    matched_100 = ({"plate_id": "p1", "number": "TEST123", "enabled": 1}, 1.0)
    _, _, _, imwrite1 = _run(config, [_result("TEST123", 1.0)], matched=matched_100)
    assert imwrite1.call_count >= 1

    # second: a distinct plate at 74% in the same event (groups persist per event)
    _, _, _, imwrite2 = _run(config, [_result("M8826GP", 0.74)], matched=(None, None))
    assert imwrite2.call_count == 1  # snapshot written for the new plate
