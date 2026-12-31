# python
import io
import os
from datetime import datetime
from unittest.mock import patch

from modules.api import server


@patch("modules.api.server.render_template")
@patch("modules.api.server.get_events_page")
def test_get_events_api_renders_template_sorted(mock_get_events, mock_render):
    # prepare events unsorted
    mock_get_events.return_value = ([
        {"created_at": "2020-01-02 00:00:00.000000", "detect_event_id": "d2", "id": 1, "message": "m"},
        {"created_at": "2020-01-01 00:00:00.000000", "detect_event_id": "d1", "id": 2, "message": "m"},
    ], 2)
    mock_render.return_value = "RENDERED"
    # ensure config used for url building
    server.config = type("C", (), {"server_host": "h", "server_port": 8000})()
    client = server.app.test_client()
    resp = client.get("/")

    assert resp.status_code == 200
    assert b"RENDERED" in resp.data
    # render_template called with sorted rows
    mock_render.assert_called_once()
    args, kwargs = mock_render.call_args
    assert args[0] == "plates.html"
    rows = kwargs.get("rows") or args[1].get("rows")
    assert rows[0]["detect_event_id"] == "d2"


@patch("modules.api.server.render_template")
@patch("modules.api.server.get_events_page")
def test_page_paths_select_initial_tab(mock_get_events, mock_render):
    mock_get_events.return_value = ([], 0)
    mock_render.return_value = "RENDERED"
    server.config = type("C", (), {"server_host": "h", "server_port": 8000})()
    client = server.app.test_client()
    for path, expected in [("/events", "events"), ("/plates", "plates"),
                           ("/settings", "settings"), ("/benchmark", "test"),
                           ("/logs", "logs")]:
        resp = client.get(path, headers={"Accept": "text/html,application/xhtml+xml"})
        assert resp.status_code == 200
        assert mock_render.call_args.kwargs["initial_tab"] == expected
    # API JSON routes still work without an HTML Accept header
    with patch("modules.api.server.get_recent_logs", return_value=["line"]):
        resp = client.get("/logs?lines=5")
        assert resp.get_json() == {"lines": ["line"]}


@patch("modules.api.server.get_plate_events_by_event")
@patch("modules.api.server.get_plates")
def test_get_plate_events_api_returns_json_and_enriches(mock_get_plates, mock_get_plate_events):
    server.config = type("C", (), {"server_host": "host", "server_port": 1234})()
    # single plate_event that should be enriched
    pe = {
        "plate_event_id": "pe1",
        "plate_id": "p1",
        "identified": 1,
        "confidence": "90%",
        "created_at": "2020-01-01 00:00:00.000000",
        "id": "x",
    }
    mock_get_plate_events.return_value = [pe]
    mock_get_plates.return_value = {"plate_id": "p1", "vehicle_brand": "B", "vehicle_model": "M", "vehicle_owner": "O", "number": "NUM"}

    client = server.app.test_client()
    resp = client.get("/plate-events/evt1")

    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list)
    assert data[0]["snapshot"].startswith(f"http://{server.config.server_host}:{server.config.server_port}/plate-events/snapshot/")
    # enriched fields present from get_plates
    assert data[0]["vehicle_brand"] == "B"
    assert data[0]["number"] == "NUM"


@patch("modules.api.server.get_event_clip")
def test_serve_clip_api_delegates_to_service(mock_get_event_clip):
    server.config = type("C", (), {"server_host": "h", "server_port": 1})()
    mock_get_event_clip.return_value = "CLIP_SENT"
    client = server.app.test_client()
    resp = client.get("/events/clip/e1")

    assert resp.status_code == 200
    assert b"CLIP_SENT" in resp.data
    mock_get_event_clip.assert_called_once_with(server.config, "e1")


@patch("modules.api.server.get_plate_event_image")
def test_serve_image_api_delegates_to_service(mock_get_image):
    mock_get_image.return_value = ("IMG", 200)
    client = server.app.test_client()
    resp = client.get("/plate-events/snapshot/pe1")

    # Flask will convert returned tuple into proper response
    assert resp.status_code == 200
    assert b"IMG" in resp.data
    mock_get_image.assert_called_once_with(server.config, "pe1")


@patch("modules.api.server.CameraFrameProvider.get")
def test_camera_frame_info_api(mock_provider_get):
    from modules.configuration.settings import Camera

    camera = Camera(name="c1", rtsp_url="rtsp://cam/1", enabled=True)
    server.config = type("C", (), {"cameras": [camera]})()
    mock_provider_get.return_value.latest.return_value = (None, 1920, 1080)

    resp = server.app.test_client().get("/cameras/c1/frame-info")

    assert resp.status_code == 200
    assert resp.get_json() == {"name": "c1", "width": 1920, "height": 1080}
    mock_provider_get.assert_called_once_with(server.config, camera)


@patch("modules.api.server.CameraFrameProvider.get")
def test_camera_frame_api_returns_jpeg(mock_provider_get):
    from modules.configuration.settings import Camera

    camera = Camera(name="c1", video_file_name="clip.mp4", enabled=True)
    server.config = type("C", (), {"cameras": [camera]})()
    provider = mock_provider_get.return_value
    provider.latest.return_value = (b"\xff\xd8jpeg", 640, 480)

    resp = server.app.test_client().get("/cameras/c1/frame.jpg")

    assert resp.status_code == 200
    assert resp.data == b"\xff\xd8jpeg"
    provider.acquire.assert_called_once()
    provider.release.assert_called_once()


def test_camera_frame_api_rejects_unknown_camera():
    server.config = type("C", (), {"cameras": []})()
    assert server.app.test_client().get("/cameras/missing/frame.jpg").status_code == 404


@patch("modules.api.server.create_plate")
def test_create_plate_api_calls_service_and_returns_json(mock_create_plate):
    server.config = type("C", (), {})()
    mock_create_plate.return_value = {"plate_id": "p1"}
    client = server.app.test_client()
    form = {
        "vehicle_brand": "B",
        "vehicle_model": "M",
        "vehicle_owner": "O",
        "number": "NUM",
        "enabled": "0",
        "access_level": "admin",
    }
    resp = client.post("/plates", data=form)
    assert resp.status_code == 200
    assert resp.get_json() == {"plate_id": "p1"}
    mock_create_plate.assert_called_once()
    # first two args are config and brand/model/owner/number
    called_args = mock_create_plate.call_args[0]
    assert called_args[1] == "B"
    assert called_args[4] == "NUM"


@patch("modules.api.server.create_plate")
def test_create_plate_api_passes_guest_fields(mock_create_plate):
    server.config = type("C", (), {})()
    mock_create_plate.return_value = {"plate_id": "p1"}
    client = server.app.test_client()
    resp = client.post("/plates", data={
        "number": "GUEST9",
        "is_guest": "1",
        "expiry_hours": "6",
    })

    assert resp.status_code == 200
    kwargs = mock_create_plate.call_args.kwargs
    assert kwargs["is_guest"] == "1"
    assert kwargs["guest_expiry_hours"] == "6"


@patch("modules.api.server.get_plates")
@patch("modules.api.server.update_plate")
def test_update_plate_api_sets_guest_expiry(mock_update_plate, mock_get_plates):
    server.config = type("C", (), {"guest_plate_expiry_hours": 24})()
    mock_get_plates.return_value = {"plate_id": "p1", "is_guest": 1, "expires_at": None}
    mock_update_plate.return_value = {"plate_id": "p1"}
    client = server.app.test_client()
    resp = client.put("/plates/p1", data={"is_guest": "1", "expiry_hours": "6"})

    assert resp.status_code == 200
    kwargs = mock_update_plate.call_args.kwargs
    assert kwargs["is_guest"] == 1
    assert kwargs["expires_at"]


@patch("modules.api.server.get_plates")
@patch("modules.api.server.update_plate")
def test_enabling_expired_guest_plate_restarts_expiry(mock_update_plate, mock_get_plates):
    """The enable toggle sends only enabled=1 — an expired guest plate must
    get a fresh window instead of keeping the stale (past) one."""
    server.config = type("C", (), {"guest_plate_expiry_hours": 24})()
    mock_get_plates.return_value = {
        "plate_id": "p1", "is_guest": 1,
        "expires_at": "2020-01-01 00:00:00.000000",
    }
    mock_update_plate.return_value = {"plate_id": "p1"}
    client = server.app.test_client()
    resp = client.put("/plates/p1", data={"enabled": "1"})

    assert resp.status_code == 200
    kwargs = mock_update_plate.call_args.kwargs
    expires_at = datetime.strptime(kwargs["expires_at"], "%Y-%m-%d %H:%M:%S.%f")
    assert expires_at > datetime.now()  # a fresh window, not the old one


@patch("modules.api.server.get_plates")
@patch("modules.api.server.update_plate")
def test_update_plate_api_calls_update(mock_update_plate, mock_get_plates):
    server.config = type("C", (), {})()
    mock_get_plates.return_value = {"plate_id": "p2", "is_guest": 0}
    mock_update_plate.return_value = {"plate_id": "p2"}
    client = server.app.test_client()
    data = {
        "vehicle_brand": "B2",
        "vehicle_model": "M2",
        "vehicle_owner": "O2",
        "number": "NUM2",
        "enabled": "1",
        "access_level": "user",
    }
    resp = client.put("/plates/p2", data=data)
    assert resp.status_code == 200
    assert resp.get_json() == {"plate_id": "p2"}
    mock_update_plate.assert_called_once()
    called_args, called_kwargs = mock_update_plate.call_args
    assert called_args[1] == "p2"
    assert "vehicle_brand" in called_kwargs


@patch("modules.api.server.get_plates")
def test_get_plates_api_returns_sorted_list(mock_get_plates):
    # create two plates with different last_seen_at
    p1 = {"last_seen_at": "2020-01-02 00:00:00.000000"}
    p2 = {"last_seen_at": "2020-01-01 00:00:00.000000"}
    mock_get_plates.return_value = [p2, p1]
    client = server.app.test_client()
    resp = client.get("/plates")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data[0]["last_seen_at"] == p1["last_seen_at"]


@patch("modules.api.server.delete_plate")
def test_delete_plates_api_returns_confirmation(mock_delete):
    mock_delete.return_value = None
    client = server.app.test_client()
    resp = client.delete("/plates/p42")
    assert resp.status_code == 200
    assert resp.get_json() == "Plate p42 deleted successfully."
    mock_delete.assert_called_once_with(server.config, "p42")


def test_removed_single_plate_route_returns_404():
    client = server.app.test_client()
    assert client.get("/plate").status_code == 404


@patch("modules.api.server.process_uploaded_video")
def test_upload_test_video_processes_file(mock_process):
    server.config = type("C", (), {})()
    mock_process.return_value = {"event_id": "test-upload-1", "plates": [], "processed_frames": 10}
    client = server.app.test_client()

    resp = client.post("/test-video", data={"video": (io.BytesIO(b"fake-video-bytes"), "clip.mp4")})

    assert resp.status_code == 200
    assert resp.get_json()["event_id"] == "test-upload-1"
    args, kwargs = mock_process.call_args
    assert args[0] is server.config
    assert args[1].endswith(".mp4")
    assert kwargs["debug_ocr"] is False
    # the event id is reserved before processing so progress is visible
    assert kwargs["event_id"].startswith("test-upload-")
    assert kwargs["event_precreated"] is True


def test_upload_test_video_creates_event_and_registers_progress_early():
    server.config = type("C", (), {"detection_mode": "continuous"})()
    client = server.app.test_client()
    with patch("modules.api.server.create_event") as mock_create, \
         patch("modules.api.server.update_event") as mock_update, \
         patch("modules.api.server.process_uploaded_video", return_value={"event_id": "test-upload-20260101010101", "plates": []}) as mock_process, \
         patch("modules.api.server.progress.register") as mock_reg, \
         patch("modules.api.server.progress.unregister") as mock_unreg:
        resp = client.post("/test-video", data={
            "video": (io.BytesIO(b"fake"), "clip.mp4"),
            "event_id": "test-upload-20260101010101",
            "debug_mode": "frigate",
        })
    assert resp.status_code == 200
    mock_create.assert_called_once()
    assert mock_create.call_args.args[1] == "test-upload-20260101010101"
    mock_update.assert_any_call(server.config, "test-upload-20260101010101", event_processing=1)
    mock_reg.assert_called_once_with("test-upload-20260101010101", 0)
    assert mock_process.call_args.kwargs["debug_mode"] == "frigate"
    assert mock_process.call_args.kwargs["event_id"] == "test-upload-20260101010101"
    mock_unreg.assert_called_with("test-upload-20260101010101")


def test_upload_test_video_rejects_unknown_debug_mode():
    server.config = type("C", (), {"detection_mode": "continuous"})()
    client = server.app.test_client()
    resp = client.post("/test-video", data={
        "video": (io.BytesIO(b"fake"), "clip.mp4"), "debug_mode": "nope",
    })
    assert resp.status_code == 400
    assert "debug mode" in resp.get_json()["error"]


def test_upload_test_video_accepts_legacy_debug_modes():
    server.config = type("C", (), {"detection_mode": "continuous"})()
    client = server.app.test_client()
    with patch("modules.api.server.process_uploaded_video", return_value={"event_id": "x"}) as mock_process:
        resp = client.post("/test-video", data={
            "video": (io.BytesIO(b"fake"), "clip.mp4"), "debug_mode": "alpr",
        })
    assert resp.status_code == 200
    assert mock_process.call_args.kwargs["debug_mode"] == "frigate"


def test_upload_test_video_without_file_returns_400():
    server.config = type("C", (), {})()
    client = server.app.test_client()

    resp = client.post("/test-video", data={})

    assert resp.status_code == 400
    assert "error" in resp.get_json()


def test_upload_test_video_disallowed_extension_returns_400():
    server.config = type("C", (), {})()
    client = server.app.test_client()

    resp = client.post("/test-video", data={"video": (io.BytesIO(b"x"), "clip.txt")})

    assert resp.status_code == 400
    assert "Unsupported video format" in resp.get_json()["error"]


@patch("modules.api.server.process_uploaded_video")
def test_upload_test_video_processing_failure_returns_500(mock_process):
    server.config = type("C", (), {})()
    mock_process.side_effect = RuntimeError("bad video")
    client = server.app.test_client()

    resp = client.post("/test-video", data={"video": (io.BytesIO(b"fake"), "clip.mp4")})

    assert resp.status_code == 500
    assert "bad video" in resp.get_json()["error"]


@patch("modules.api.server.get_recent_logs")
def test_get_logs_api_returns_lines(mock_logs):
    server.config = type("C", (), {})()
    mock_logs.return_value = ["2026-11-16 [INFO] modules.x: hi", "2026-11-16 [ERROR] modules.y: boom"]
    client = server.app.test_client()

    resp = client.get("/logs?lines=100")

    assert resp.status_code == 200
    data = resp.get_json()
    assert len(data["lines"]) == 2
    mock_logs.assert_called_once_with(100, hide_access=False)


@patch("modules.api.server.get_recent_logs")
def test_get_logs_api_filters_by_level(mock_logs):
    server.config = type("C", (), {})()
    mock_logs.return_value = [
        "2026-11-16 [INFO] modules.x: hi",
        "2026-11-16 [ERROR] modules.y: boom",
    ]
    client = server.app.test_client()

    resp = client.get("/logs?lines=100&level=error")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["lines"] == ["2026-11-16 [ERROR] modules.y: boom"]


@patch("modules.api.server.get_recent_logs")
def test_get_logs_api_caps_lines_at_2000(mock_logs):
    server.config = type("C", (), {})()
    mock_logs.return_value = []
    client = server.app.test_client()

    resp = client.get("/logs?lines=99999")

    assert resp.status_code == 200
    mock_logs.assert_called_once_with(2000, hide_access=False)


@patch("modules.api.server.get_recent_logs")
def test_get_logs_api_passes_hide_access(mock_logs):
    server.config = type("C", (), {})()
    mock_logs.return_value = []
    client = server.app.test_client()

    resp = client.get("/logs?lines=50&hide_access=true")

    assert resp.status_code == 200
    mock_logs.assert_called_once_with(50, hide_access=True)


def test_get_recent_logs_hides_access_lines():
    from platebook import logger as log_module

    original = list(log_module._log_buffer)
    try:
        log_module._log_buffer.clear()
        log_module._log_buffer.append("2026-12-16 [INFO] modules.x: started")
        log_module._log_buffer.append('192.168.1.2 - - [16/Dec/2026] "GET /status HTTP/1.1" 200 -')
        log_module._log_buffer.append('192.168.1.2 - - [16/Dec/2026] "POST /events/e1 HTTP/1.1" 200 -')

        with_access = log_module.get_recent_logs(100)
        without = log_module.get_recent_logs(100, hide_access=True)

        assert len(with_access) == 3
        assert without == ["2026-12-16 [INFO] modules.x: started"]
    finally:
        log_module._log_buffer.clear()
        log_module._log_buffer.extend(original)


@patch("modules.api.server.process_uploaded_video")
def test_rerun_test_video_copies_clip_and_overrides(mock_process):
    import tempfile as _tempfile
    server.config = type("C", (), {"clips_path": _tempfile.mkdtemp(), "test_stream_dir": ""})()
    clip = os.path.join(server.config.clips_path, "test-upload-1.mp4")
    with open(clip, "wb") as f:
        f.write(b"clip")
    mock_process.return_value = {"event_id": "test-upload-2", "timings": {}}

    client = server.app.test_client()
    resp = client.post("/test-video/rerun", json={"event_id": "test-upload-1", "frame_skip": 5, "resize_factor": 0.5})

    assert resp.status_code == 200
    assert resp.get_json()["event_id"] == "test-upload-2"
    args, kwargs = mock_process.call_args
    assert kwargs["frame_skip_override"] == 5
    assert kwargs["resize_factor_override"] == 0.5
    # the original clip is untouched (copied, not moved)
    assert os.path.exists(clip)


@patch("modules.api.server.process_uploaded_video")
def test_rerun_prefers_original_upload_over_downscaled_clip(mock_process):
    """Reruns must read test_stream_dir's original (full-res) upload, not the
    recorder's downscaled clips_path copy — otherwise resolution compounds."""
    import tempfile as _tempfile
    clips = _tempfile.mkdtemp()
    stream = _tempfile.mkdtemp()
    server.config = type("C", (), {"clips_path": clips, "test_stream_dir": stream})()
    original = os.path.join(stream, "test-upload-9.mp4")
    downscaled = os.path.join(clips, "test-upload-9.mp4")
    with open(original, "wb") as f:
        f.write(b"ORIGINAL-FULL-RES")
    with open(downscaled, "wb") as f:
        f.write(b"small")
    seen = {}

    def fake_process(cfg, source, **kwargs):
        with open(source, "rb") as f:
            seen["source"] = f.read()
        return {"event_id": "test-upload-10", "timings": {}}

    mock_process.side_effect = fake_process

    client = server.app.test_client()
    resp = client.post("/test-video/rerun", json={"event_id": "test-upload-9"})

    assert resp.status_code == 200
    assert seen["source"] == b"ORIGINAL-FULL-RES"


@patch("modules.api.server.process_uploaded_video")
def test_rerun_test_video_keeps_normal_assessment(mock_process):
    import tempfile as _tempfile
    server.config = type("C", (), {"clips_path": _tempfile.mkdtemp()})()
    clip = os.path.join(server.config.clips_path, "test-upload-9.mp4")
    with open(clip, "wb") as f:
        f.write(b"clip")
    mock_process.return_value = {"event_id": "test-upload-10", "timings": {}}

    client = server.app.test_client()
    resp = client.post("/test-video/rerun", json={"event_id": "test-upload-9"})

    assert resp.status_code == 200
    kwargs = mock_process.call_args.kwargs
    assert kwargs["debug_ocr"] is False


def test_rerun_test_video_rejects_bad_event_id():
    server.config = type("C", (), {})()
    client = server.app.test_client()

    resp = client.post("/test-video/rerun", json={"event_id": "not-a-test"})

    assert resp.status_code == 400
    assert "Invalid event id" in resp.get_json()["error"]


@patch("modules.api.server.save_yaml_config")
def test_config_to_dict_covers_all_fields(mock_save):
    from modules.configuration.settings import config_to_dict, Config, Camera, FastAlprConfig

    cfg = Config(
        fuzzy_match=0.92,
        frigate_url="http://frigate:5000",
        mqtt_server="mqtt.local",
        mqtt_port=1884,
        mqtt_username="user",
        mqtt_password="pass",
        server_host="0.0.0.0",
        server_port=5556,
        db_path="/data/platebook.db",
        log_file_path="/logs/app.log",
        snapshots_path="/data/snapshots",
        clips_path="/data/clips",
        test_stream_dir="/data/test_stream",
        manufacturer="Makhadoni",
        frigate_mqtt_topic="frigate",
        discovery_topic="homeassistant",
        days_to_keep_media=30,
        binary_sensor_reset_in_sec=10,
        detection_timeout_in_sec=120,
        schedular_interval_in_minutes=60,
        detection_resize_factor=0.5,
        frame_skip=5,
        events_table_name="events",
        plate_events_table_name="plate_events",
        plates_table_name="plates",
        logger_level="DEBUG",
        objects=["car", "motorcycle"],
        fast_alpr=FastAlprConfig(
            plate_detector_model="yolo-v9-t-640-license-plate-end2end",
            ocr_model="cct-s-v1-global-model",
        ),
        cameras=[
            Camera(
                name="test",
                rtsp_url="rtsp://cam.local/stream",
                video_file_name="car_port-1.mp4",
                enabled=True,
                zones=["driveway", "gate"],
            )
        ],
    )

    data = config_to_dict(cfg)
    pr = data["plate_recogniser"]

    assert pr["fuzzy_match"] == 0.92
    assert pr["frigate_url"] == "http://frigate:5000"
    assert pr["mqtt_server"] == "mqtt.local"
    assert pr["mqtt_port"] == 1884
    assert pr["mqtt_username"] == "user"
    assert pr["mqtt_password"] == "pass"
    assert pr["server_host"] == "0.0.0.0"
    assert pr["server_port"] == 5556
    assert pr["db_path"] == "/data/platebook.db"
    assert pr["log_file_path"] == "/logs/app.log"
    assert pr["snapshots_path"] == "/data/snapshots"
    assert pr["clips_path"] == "/data/clips"
    assert pr["test_stream_dir"] == "/data/test_stream"
    assert pr["manufacturer"] == "Makhadoni"
    assert pr["frigate_mqtt_topic"] == "frigate"
    assert pr["discovery_topic"] == "homeassistant"
    assert pr["days_to_keep_media"] == 30
    assert pr["binary_sensor_reset_in_sec"] == 10
    assert pr["detection_timeout_in_sec"] == 120
    assert pr["schedular_interval_in_minutes"] == 60
    assert pr["detection_resize_factor"] == 0.5
    assert pr["frame_skip"] == 5
    assert pr["events_table_name"] == "events"
    assert pr["plate_events_table_name"] == "plate_events"
    assert pr["plates_table_name"] == "plates"
    assert pr["logger_level"] == "DEBUG"
    assert pr["objects"] == ["car", "motorcycle"]
    assert pr["fast_alpr"]["plate_detector_model"] == "yolo-v9-t-640-license-plate-end2end"
    assert pr["fast_alpr"]["ocr_model"] == "cct-s-v1-global-model"
    assert len(pr["cameras"]) == 1
    cam = pr["cameras"][0]
    assert cam["name"] == "test"
    assert cam["rtsp_url"] == "rtsp://cam.local/stream"
    assert cam["video_file_name"] == "car_port-1.mp4"
    assert cam["enabled"] is True
    assert cam["zones"] == ["driveway", "gate"]


@patch("modules.api.server.save_yaml_config")
def test_apply_config_updates_round_trip_all_fields(mock_save):
    from modules.configuration.settings import Config, apply_config_updates, Camera, FastAlprConfig

    updates = {
        "plate_recogniser": {
            "fuzzy_match": 0.88,
            "frigate_url": "http://new-frigate:5000",
            "mqtt_server": "new-mqtt.local",
            "mqtt_port": 9001,
            "mqtt_username": "new-user",
            "mqtt_password": "new-pass",
            "server_host": "127.0.0.1",
            "server_port": 9999,
            "db_path": "/new/data/db.sqlite",
            "log_file_path": "/new/logs/app.log",
            "snapshots_path": "/new/snapshots",
            "clips_path": "/new/clips",
            "test_stream_dir": "/new/test_stream",
            "manufacturer": "New Maker",
            "frigate_mqtt_topic": "new-frigate",
            "discovery_topic": "new-homeassistant",
            "days_to_keep_media": 60,
            "binary_sensor_reset_in_sec": 20,
            "detection_timeout_in_sec": 300,
            "schedular_interval_in_minutes": 120,
            "detection_resize_factor": 0.75,
            "frame_skip": 2,
            "events_table_name": "custom_events",
            "plate_events_table_name": "custom_plate_events",
            "plates_table_name": "custom_plates_table",
            "logger_level": "WARNING",
            "objects": ["bus", "truck"],
            "fast_alpr": {
                "plate_detector_model": "new-detector",
                "ocr_model": "new-ocr",
            },
            "cameras": [
                {
                    "name": "cam2",
                    "rtsp_url": "rtsp://cam2.local/stream",
                    "video_file_name": "video2.mp4",
                    "enabled": False,
                    "zones": ["zone-a", "zone-b"],
                }
            ],
        }
    }

    cfg = Config()
    result = apply_config_updates(cfg, updates)
    pr_updates = updates["plate_recogniser"]

    for key, expected in pr_updates.items():
        if key == "fast_alpr":
            assert result.fast_alpr.plate_detector_model == expected["plate_detector_model"]
            assert result.fast_alpr.ocr_model == expected["ocr_model"]
        elif key == "cameras":
            assert len(result.cameras) == 1
            cam = result.cameras[0]
            cam_expected = expected[0]
            for ck, cv in cam_expected.items():
                assert getattr(cam, ck) == cv, f"camera field {ck} mismatch"
        else:
            assert getattr(result, key) == expected, f"field {key} mismatch: {getattr(result, key)!r} != {expected!r}"


@patch("modules.api.server.save_yaml_config")
def test_put_config_api_updates_all_fields(mock_save):
    from modules.configuration.settings import Config

    cfg = Config()
    server.config = cfg
    client = server.app.test_client()

    payload = {
        "plate_recogniser": {
            "fuzzy_match": 0.9,
            "frigate_url": "http://api-frigate:5000",
            "mqtt_server": "api-mqtt.local",
            "mqtt_port": 1885,
            "mqtt_username": "api-user",
            "mqtt_password": "api-pass",
            "server_host": "0.0.0.0",
            "server_port": 5557,
            "db_path": "/api/data/db.sqlite",
            "log_file_path": "/api/logs/app.log",
            "snapshots_path": "/api/snapshots",
            "clips_path": "/api/clips",
            "test_stream_dir": "/api/test_stream",
            "manufacturer": "API Maker",
            "frigate_mqtt_topic": "api-frigate",
            "discovery_topic": "api-homeassistant",
            "days_to_keep_media": 45,
            "binary_sensor_reset_in_sec": 15,
            "detection_timeout_in_sec": 200,
            "schedular_interval_in_minutes": 90,
            "detection_resize_factor": 0.6,
            "frame_skip": 3,
            "events_table_name": "api_events",
            "plate_events_table_name": "api_plate_events",
            "plates_table_name": "api_plates_table",
            "logger_level": "INFO",
            "objects": ["car"],
            "fast_alpr": {
                "plate_detector_model": "api-detector",
                "ocr_model": "api-ocr",
            },
            "cameras": [
                {
                    "name": "api-cam",
                    "rtsp_url": "rtsp://api-cam.local/stream",
                    "video_file_name": "api_video.mp4",
                    "enabled": True,
                    "zones": ["api-zone"],
                }
            ],
        }
    }

    resp = client.put("/config", json=payload)
    assert resp.status_code == 200
    data = resp.get_json()
    pr = data["plate_recogniser"]

    assert pr["fuzzy_match"] == 0.9
    assert pr["frigate_url"] == "http://api-frigate:5000"
    assert pr["mqtt_server"] == "api-mqtt.local"
    assert pr["mqtt_port"] == 1885
    assert pr["mqtt_username"] == "api-user"
    assert pr["mqtt_password"] == "********"
    assert pr["server_host"] == "0.0.0.0"
    assert pr["server_port"] == 5557
    assert pr["db_path"] == "/api/data/db.sqlite"
    assert pr["log_file_path"] == "/api/logs/app.log"
    assert pr["snapshots_path"] == "/api/snapshots"
    assert pr["clips_path"] == "/api/clips"
    assert pr["test_stream_dir"] == "/api/test_stream"
    assert pr["manufacturer"] == "API Maker"
    assert pr["frigate_mqtt_topic"] == "api-frigate"
    assert pr["discovery_topic"] == "api-homeassistant"
    assert pr["days_to_keep_media"] == 45
    assert pr["binary_sensor_reset_in_sec"] == 15
    assert pr["detection_timeout_in_sec"] == 200
    assert pr["schedular_interval_in_minutes"] == 90
    assert pr["detection_resize_factor"] == 0.6
    assert pr["frame_skip"] == 3
    assert pr["events_table_name"] == "api_events"
    assert pr["plate_events_table_name"] == "api_plate_events"
    assert pr["plates_table_name"] == "api_plates_table"
    assert pr["logger_level"] == "INFO"
    assert pr["objects"] == ["car"]
    assert pr["fast_alpr"]["plate_detector_model"] == "api-detector"
    assert pr["fast_alpr"]["ocr_model"] == "api-ocr"
    assert len(pr["cameras"]) == 1
    assert pr["cameras"][0]["name"] == "api-cam"
    assert pr["cameras"][0]["enabled"] is True
    mock_save.assert_called_once()


def test_continuous_mode_config_round_trip():
    from modules.configuration.settings import Config, apply_config_updates, config_to_dict

    cfg = Config()
    values = {
        "detection_mode": "continuous",
        "continuous_motion_threshold": 750,
        "continuous_vehicle_model": "rf-detr-small-512-coco",
        "continuous_event_window_sec": 45,
        "continuous_retrigger_sec": 90,
        "continuous_vehicle_confidence": 0.6,
        "log_max_mb": 25,
        "log_backups": 5,
    }
    cfg = apply_config_updates(cfg, {"plate_recogniser": values})
    pr = config_to_dict(cfg)["plate_recogniser"]
    for key, value in values.items():
        assert pr[key] == value, key
    # removed continuous settings stay removed: saves must not resurrect them
    stale = apply_config_updates(cfg, {"plate_recogniser": {
        "continuous_max_cameras": 2, "continuous_confirm_hits": 3,
    }})
    assert "continuous_max_cameras" not in config_to_dict(stale)["plate_recogniser"]
    assert "continuous_confirm_hits" not in config_to_dict(stale)["plate_recogniser"]


def test_restart_route_schedules_execv():
    with patch("modules.api.server.threading.Timer") as timer_cls:
        resp = server.app.test_client().post("/restart")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "restarting"
    timer_cls.assert_called_once()
    timer_cls.return_value.start.assert_called_once()


def test_rerun_rejects_unknown_debug_mode():
    resp = server.app.test_client().post("/test-video/rerun", json={
        "event_id": "test-upload-20260101000000", "debug_mode": "nope",
    })
    assert resp.status_code == 400
    assert "debug mode" in resp.get_json()["error"]


def test_rerun_car_mode_accepts_vehicle_model():
    server.config = type("C", (), {
        "test_stream_dir": "", "clips_path": "/tmp", "snapshots_path": "/tmp",
    })()
    with patch("modules.api.server.os.path.exists", return_value=True), \
         patch("modules.api.server.shutil.copyfile"), \
         patch("modules.api.server.process_uploaded_video", return_value={"ok": True}) as mock_process:
        resp = server.app.test_client().post("/test-video/rerun", json={
            "event_id": "test-upload-20260101000000",
            "debug_mode": "car",
            "vehicle_model": "rf-detr-small-512-coco",
            "detector_model": "yolo-v9-t-640-license-plate-end2end",
        })
    assert resp.status_code == 200
    kwargs = mock_process.call_args.kwargs
    assert kwargs["vehicle_model_override"] == "rf-detr-small-512-coco"
    assert kwargs["debug_mode"] == "car"


@patch("modules.api.server.get_metrics_for_events", return_value={})
@patch("modules.api.server.get_events_page")
def test_events_api_paginates_with_ten_per_page(mock_get_events_page, mock_metrics):
    events = [
        {"created_at": f"2026-01-{i:02d} 00:00:00.000000", "event_id": f"e{i}"}
        for i in range(25, 0, -1)
    ]
    def _page(config, limit=10, offset=0):
        return events[offset:offset + limit], len(events)
    mock_get_events_page.side_effect = _page
    server.config = type("C", (), {"server_host": "h", "server_port": 8000})()
    client = server.app.test_client()

    resp = client.get("/api/events")
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["total"] == 25
    assert data["limit"] == 10 and data["offset"] == 0
    assert [r["event_id"] for r in data["rows"]] == [f"e{i}" for i in range(25, 15, -1)]

    resp2 = client.get("/api/events?limit=10&offset=10")
    data2 = resp2.get_json()
    assert [r["event_id"] for r in data2["rows"]] == [f"e{i}" for i in range(15, 5, -1)]

    # metrics are fetched only for the page, not all 25 events
    assert len(mock_metrics.call_args.args[1]) == 10


def test_test_video_progress_reports_running_flag():
    from platebook.runtime import progress

    progress.unregister("test-upload-progress-check")
    resp = server.app.test_client().get("/test-video/progress")
    assert resp.status_code == 200
    assert resp.get_json() == {"running": False}

    progress.register("test-upload-progress-check", total=100)
    progress.update("test-upload-progress-check", 42)
    try:
        resp = server.app.test_client().get("/test-video/progress")
        data = resp.get_json()
        assert data["running"] is True
        assert data["event_id"] == "test-upload-progress-check"
        assert data["frames"] == 42
        assert data["total"] == 100
    finally:
        progress.unregister("test-upload-progress-check")


def test_status_route_returns_detection_status():
    from modules.status.detection import set_detection_status
    set_detection_status("continuous", True, "car detection running")
    resp = server.app.test_client().get("/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["mode"] == "continuous"
    assert data["running"] is True
    assert data["status"] == "car detection running"


@patch("modules.api.server.save_yaml_config")
def test_config_api_masks_secrets_and_preserves_on_save(mock_save):
    from modules.configuration.settings import Config, config_to_dict
    cfg = Config(mqtt_password="secret1", frigate_password="secret2")
    server.config = cfg
    client = server.app.test_client()

    got = client.get("/config").get_json()["plate_recogniser"]
    assert got["mqtt_password"] == "********"
    assert got["frigate_password"] == "********"

    # submitting the placeholder keeps the real stored password
    resp = client.put("/config", json={"plate_recogniser": {"mqtt_password": "********"}})
    assert resp.status_code == 200
    assert config_to_dict(server.config)["plate_recogniser"]["mqtt_password"] == "secret1"


@patch("modules.api.server.process_uploaded_video")
def test_rerun_accepts_explicit_legacy_debug_ocr_flag(mock_process):
    import tempfile as _tempfile
    server.config = type("C", (), {"clips_path": _tempfile.mkdtemp()})()
    clip = os.path.join(server.config.clips_path, "test-upload-77.mp4")
    with open(clip, "wb") as f:
        f.write(b"clip")
    mock_process.return_value = {"event_id": "test-upload-78", "timings": {}}
    resp = server.app.test_client().post("/test-video/rerun", json={
        "event_id": "test-upload-77", "debug_ocr": True,
    })
    assert resp.status_code == 200
    assert mock_process.call_args.kwargs["debug_ocr"] is True
