# python
from unittest.mock import Mock, patch

from platebook.video.helpers import find_similar_plate_group, ocr_confidence_value, similar_plate_text


def test_similar_plate_text():
    assert similar_plate_text("ABC123", "ABC12E")            # 0.83
    assert similar_plate_text("ABC123", "abc123")
    assert not similar_plate_text("ABC123", "XYZ789")
    assert not similar_plate_text("ABC123", "")
    assert similar_plate_text("TEST123", "TEST124")        # 0.93


def test_ocr_confidence_value():
    assert ocr_confidence_value(0.9) == 0.9
    assert ocr_confidence_value([1.0, 0.5]) == 0.75
    assert ocr_confidence_value([]) == 0.0
    assert ocr_confidence_value(None) == 0.0
    assert ocr_confidence_value("bad") == 0.0


def test_find_similar_plate_group():
    groups = [{"text": "ABC123"}, {"text": "XYZ789"}]
    assert find_similar_plate_group(groups, "ABC12E") == groups[0]
    assert find_similar_plate_group(groups, "XYZ789") == groups[1]
    assert find_similar_plate_group(groups, "QQQ111") is None
