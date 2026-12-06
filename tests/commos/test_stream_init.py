# python
import pytest
from unittest.mock import patch, Mock
from platebook.video.helpers import initialize_video

def _mock_capture(width, height):
    capture = Mock()
    capture.isOpened.return_value = True
    capture.get.side_effect = lambda prop: {3: width, 4: height}.get(prop, 0)
    capture.release = Mock()
    return capture


def test_exception_when_no_url_or_video_during_video_initialization():
    event_id = "event123"
    current_camera = type("Camera", (), {"name": "Camera1"})()
    config = type("Config", (), {"cameras": [], "default_objects": ["car"]}, )()
    with pytest.raises(Exception):
        initialize_video(config, current_camera)


@patch("platebook.video.helpers.cv2.VideoCapture")
def test_local_video_during_video_initialization(mock_VideoCapture, tmp_path):
    current_camera = type(
        "Camera",
        (),
        {"name": "Camera1", "rtsp_url": None, "video_file_name": "test_1.mp4"},
    )()
    config = type(
        "Config",
        (),
        {"cameras": [current_camera], "test_stream_dir": str(tmp_path), "default_objects": ["car"]},
    )()

    mock_VideoCapture.return_value = _mock_capture(640, 480)

    video_capture, width, height, processing_resolution = initialize_video(config, current_camera)

    assert video_capture.isOpened() is True
    assert (width, height) == (640, 480)
    assert processing_resolution == (640, 480)
    video_capture.release()


@patch("platebook.video.helpers.cv2.VideoCapture")
def test_rtsp_video_during_video_initialization(mock_VideoCapture, tmp_path):
    current_camera = type(
        "Camera",
        (),
        {"name": "Camera1", "rtsp_url": "rtsp://dummy/stream", "video_file_name": None},
    )()
    config = type("Config", (), {"cameras": [current_camera], "default_objects": ["car"]}, )()

    mock_VideoCapture.return_value = _mock_capture(640, 480)

    video_capture, width, height, processing_resolution = initialize_video(config, current_camera)

    assert video_capture.isOpened() is True
    assert (width, height) == (640, 480)
    assert processing_resolution == (640, 480)
    video_capture.release()


@patch("platebook.video.helpers.cv2.VideoCapture")
def test_initialize_video_scales_processing_resolution_when_resize_factor_below_one(mock_VideoCapture, tmp_path):
    current_camera = type(
        "Camera",
        (),
        {"name": "Camera1", "rtsp_url": None, "video_file_name": "test_1.mp4"},
    )()
    config = type(
        "Config",
        (),
        {"cameras": [current_camera], "test_stream_dir": str(tmp_path), "default_objects": ["car"],
         "detection_resize_factor": 0.5},
    )()

    mock_VideoCapture.return_value = _mock_capture(3840, 2160)

    video_capture, width, height, processing_resolution = initialize_video(config, current_camera)

    assert (width, height) == (3840, 2160)
    assert processing_resolution == (1920, 1080)
    video_capture.release()
