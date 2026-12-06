from modules.status.detection import get_detection_status, set_detection_status


def test_detection_status_round_trip():
    set_detection_status("continuous", True, "car detection running")
    status = get_detection_status()
    assert status["mode"] == "continuous"
    assert status["running"] is True
    assert status["status"] == "car detection running"
    assert status["since"]

    returned = get_detection_status()
    returned["running"] = False
    assert get_detection_status()["running"] is True
