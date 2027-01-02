"""Shared HTTP, MQTT and webhook helpers for the Docker integration tests."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime

BASE_URL = (os.getenv("PLATEBOOK_LIVE_URL") or "").strip().rstrip("/")
MQTT_HOST = (os.getenv("PLATEBOOK_TEST_MQTT_HOST") or "127.0.0.1").strip()
MQTT_PORT = int(os.getenv("PLATEBOOK_TEST_MQTT_PORT") or "1883")
WEBHOOK_BASE_URL = (os.getenv("PLATEBOOK_TEST_WEBHOOK_URL") or "http://127.0.0.1:8099").rstrip("/")
TIMEOUT = float(os.getenv("PLATEBOOK_LIVE_TIMEOUT", "30"))
TEST_PLATE = "5AU5341"
SECRET_FIELDS = ("mqtt_password", "frigate_password", "mqtt_destination_password")
SECRET_MASK = "********"


def request(method, path, *, data=None, json_body=None, headers=None, timeout=None):
    url = path if path.startswith(("http://", "https://")) else BASE_URL + path
    hdrs = dict(headers or {})
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    elif data is not None:
        body = urllib.parse.urlencode(data).encode()
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout or TIMEOUT) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def get_json(path, **kwargs):
    status, headers, body = request("GET", path, **kwargs)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = None
    return status, data


def post_json_form(path, data):
    status, headers, body = request("POST", path, data=data)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        payload = None
    return status, payload, body


def wait_for(description, predicate, timeout=120, interval=0.5):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
        except Exception as exc:  # network hiccups while containers warm up
            last_error = exc
        else:
            if result:
                return result
        time.sleep(interval)
    suffix = f" (last error: {last_error!r})" if last_error else ""
    raise AssertionError(f"timed out after {timeout}s waiting for {description}{suffix}")


def wait_for_http_ok(path, timeout=180):
    def check():
        try:
            status, _, _ = request("GET", path, timeout=5)
        except Exception:
            return False
        return status == 200

    return wait_for(f"HTTP 200 from {path}", check, timeout=timeout, interval=1.0)


def parse_timestamp(value):
    text = str(value or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    parsed = parsedate_to_datetime(str(value or "").strip())
    return parsed.replace(tzinfo=None)


def ensure_registered_plate(number=TEST_PLATE, **fields):
    status, plates = get_json("/plates")
    assert status == 200 and isinstance(plates, list)
    existing = next(
        (p for p in plates if str(p.get("number") or "").upper() == number.upper()),
        None,
    )
    if existing:
        return existing["plate_id"]
    data = {
        "number": number,
        "vehicle_brand": fields.get("vehicle_brand", "Integration"),
        "vehicle_model": fields.get("vehicle_model", "TestCar"),
        "vehicle_owner": fields.get("vehicle_owner", "CI"),
        "enabled": "1",
    }
    status, created, body = post_json_form("/plates", data)
    assert status == 200, body[:300]
    assert created["number"].upper() == number.upper()
    return created["plate_id"]


def existing_event_ids():
    status, data = get_json("/api/events?limit=100&offset=0")
    assert status == 200 and isinstance(data, dict), data
    return {row["event_id"] for row in data.get("rows", []) if row.get("event_id")}


def continuous_event_epoch_ms(event_id):
    """Epoch milliseconds encoded in a continuous event id (camera-<ms>)."""
    match = re.search(r"-(\d{13})$", str(event_id or ""))
    return int(match.group(1)) if match else None


def _config_value_expected(key, expected):
    if key in SECRET_FIELDS and expected:
        return SECRET_MASK
    return expected


def get_config():
    status, cfg = get_json("/config")
    assert status == 200 and isinstance(cfg, dict), cfg
    assert isinstance(cfg.get("plate_recogniser"), dict), cfg
    return cfg


def update_config(updates, camera_patch=None):
    """PUT /config with field updates and optional first-camera patch; verify GET."""
    cfg = get_config()
    pr = cfg["plate_recogniser"]
    pr.update(updates or {})
    if camera_patch:
        cameras = pr.get("cameras") or []
        assert cameras, "integration config must have at least one camera"
        cameras[0].update(camera_patch)
    status, _, body = request("PUT", "/config", json_body=cfg)
    assert status == 200, body[:300]
    reloaded = get_config()
    for key, expected in (updates or {}).items():
        expected_cmp = _config_value_expected(key, expected)
        assert reloaded["plate_recogniser"].get(key) == expected_cmp, (
            key, reloaded["plate_recogniser"].get(key), expected_cmp,
        )
    if camera_patch:
        saved_cam = reloaded["plate_recogniser"]["cameras"][0]
        for key, expected in camera_patch.items():
            assert saved_cam.get(key) == expected, (key, saved_cam.get(key), expected)
    return reloaded


def restart_app(expected_mode=None, timeout=180):
    """POST /restart and wait for a new process status; returns restart epoch ms."""
    status, before = get_json("/status")
    assert status == 200 and isinstance(before, dict), before
    old_since = before.get("since")
    restart_epoch_ms = int(time.time() * 1000)
    status, _, body = request("POST", "/restart")
    assert status == 200, body[:300]

    def restarted():
        try:
            st, data = get_json("/status")
        except Exception:
            return None
        if st != 200 or not isinstance(data, dict):
            return None
        if data.get("since") == old_since:
            return None
        if not data.get("running"):
            return None
        if expected_mode and data.get("mode") != expected_mode:
            return None
        return data

    wait_for("PlateBook to restart and report running", restarted,
             timeout=timeout, interval=1.0)
    return restart_epoch_ms


def apply_settings_and_restart(updates, camera_patch=None, expected_mode="continuous"):
    """PUT settings (and optional camera patch), then restart and wait.

    Returns (event_ids_seen_before_restart, restart_epoch_ms, reloaded_config).
    New continuous events created after the restart have an epoch-ms id greater
    than restart_epoch_ms, so callers can reliably ignore pre-restart events.
    """
    update_config(updates, camera_patch=camera_patch)
    old_ids = existing_event_ids()
    restart_epoch_ms = restart_app(expected_mode=expected_mode)
    reloaded = get_config()
    for key, expected in (updates or {}).items():
        expected_cmp = _config_value_expected(key, expected)
        assert reloaded["plate_recogniser"].get(key) == expected_cmp, (
            key, reloaded["plate_recogniser"].get(key), expected_cmp,
        )
    return old_ids, restart_epoch_ms, reloaded


def wait_for_identified_event(camera="gate", plate_number=TEST_PLATE, event_id=None,
                              timeout=None, exclude_event_ids=None,
                              min_event_epoch_ms=None):
    """Wait for an event whose plate_event matched the registered plate."""
    timeout = timeout or float(os.getenv("PLATEBOOK_EVENT_TIMEOUT", "180"))
    exclude = set(exclude_event_ids or ())

    def check():
        status, data = get_json("/api/events?limit=100&offset=0")
        if status != 200 or not isinstance(data, dict):
            return None
        for row in data.get("rows", []) or []:
            eid = row.get("event_id")
            if not eid or eid in exclude:
                continue
            if event_id is not None and eid != event_id:
                continue
            if min_event_epoch_ms is not None:
                epoch = continuous_event_epoch_ms(eid)
                if epoch is None or epoch <= min_event_epoch_ms:
                    continue
            if camera and row.get("camera_name") != camera:
                continue
            pe_status, plate_events = get_json("/plate-events/" + urllib.parse.quote(eid, safe=""))
            if pe_status != 200 or not isinstance(plate_events, list):
                continue
            for pe in plate_events:
                if pe.get("identified") != 1:
                    continue
                matched = str(pe.get("number") or "").upper()
                detected = str(pe.get("detected_plate") or "").upper()
                if matched == plate_number.upper() or detected == plate_number.upper():
                    return row, pe
        return None

    return wait_for(
        f"identified event for plate {plate_number}"
        + (f" (event {event_id})" if event_id else ""),
        check,
        timeout=timeout,
        interval=1.0,
    )


def wait_for_new_event(exclude_event_ids=(), min_event_epoch_ms=None,
                       camera=None, timeout=60):
    """Wait for any new event row (continuous events must be after restart)."""
    exclude = set(exclude_event_ids or ())

    def check():
        status, data = get_json("/api/events?limit=100&offset=0")
        if status != 200 or not isinstance(data, dict):
            return None
        for row in data.get("rows", []) or []:
            eid = row.get("event_id")
            if not eid or eid in exclude:
                continue
            if camera and row.get("camera_name") != camera:
                continue
            if min_event_epoch_ms is not None:
                epoch = continuous_event_epoch_ms(eid)
                if epoch is None or epoch <= min_event_epoch_ms:
                    continue
            return row
        return None

    return wait_for("new event", check, timeout=timeout, interval=0.5)


def wait_for_event_finished(event_id, timeout=90):
    """Wait until the event row has finished_at set (workers freed the clip)."""
    def check():
        status, data = get_json("/api/events?limit=100&offset=0")
        if status != 200 or not isinstance(data, dict):
            return None
        for row in data.get("rows", []) or []:
            if row.get("event_id") == event_id and row.get("finished_at"):
                return row
        return None

    return wait_for(f"event {event_id} to finish processing", check,
                    timeout=timeout, interval=1.0)


def assert_snapshot_available(plate_event, expected_plate=None):
    url = plate_event.get("snapshot")
    assert url, plate_event
    assert "/plate-events/snapshot/" in url, url
    status, headers, body = request("GET", url)
    assert status == 200, f"snapshot {url} returned HTTP {status}"
    assert "image" in headers.get("Content-Type", "").lower(), headers
    assert body.startswith(b"\xff\xd8"), "snapshot is not a JPEG"
    if expected_plate:
        assert str(plate_event.get("detected_plate") or "").upper() == expected_plate.upper()


def assert_event_clip_available(event_id, timeout=60):
    path = "/events/clip/" + urllib.parse.quote(event_id, safe="")

    def check():
        status, headers, body = request("GET", path, timeout=15)
        return bool(
            status == 200
            and "video" in headers.get("Content-Type", "").lower()
            and len(body) > 1000
        )

    wait_for(f"video clip for event {event_id}", check, timeout=timeout, interval=1.0)


class MqttClient:
    """Small paho wrapper collecting messages (with receive times) and publishing."""

    def __init__(self, topic=None, host=None, port=None, client_id=None,
                 username=None, password=None):
        import paho.mqtt.client as mqtt
        self._mqtt = mqtt
        self.host = host or MQTT_HOST
        self.port = port or MQTT_PORT
        self.topic = topic
        self.username = username
        self.password = password
        self._lock = threading.Lock()
        self.messages = []
        self._mark_index = 0
        self._connected = threading.Event()
        self._subscribed = threading.Event()
        self._client_id = client_id or f"platebook-it-{os.getpid()}-{int(time.time() * 1000)}"
        try:
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self._client_id)
        except (AttributeError, TypeError):
            self.client = mqtt.Client(client_id=self._client_id)
        if self.username is not None:
            self.client.username_pw_set(self.username, self.password)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_subscribe = self._on_subscribe

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        code = getattr(reason_code, "value", reason_code)
        if code == 0:
            self._connected.set()

    def _on_subscribe(self, *args, **kwargs):
        self._subscribed.set()

    def _on_message(self, client, userdata, message):
        with self._lock:
            self.messages.append((
                message.topic, bytes(message.payload), bool(message.retain), time.monotonic(),
            ))

    def start(self):
        self.client.connect(self.host, self.port, keepalive=30)
        self.client.loop_start()
        if not self._connected.wait(timeout=15):
            raise RuntimeError(f"MQTT client could not connect to {self.host}:{self.port}")
        if self.topic:
            self.client.subscribe(self.topic)
            if not self._subscribed.wait(timeout=15):
                raise RuntimeError(f"MQTT subscribe to {self.topic} did not complete")
        return self

    def publish(self, topic, payload, qos=1):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload)
        info = self.client.publish(topic, payload, qos=qos)
        try:
            info.wait_for_publish(timeout=10)
        except TypeError:
            info.wait_for_publish()
        return info

    def mark(self):
        """Ignore messages already received (e.g. retained topics from earlier tests)."""
        with self._lock:
            self._mark_index = len(self.messages)

    def messages_for(self, topic):
        with self._lock:
            return [payload for t, payload, _, _ in self.messages[self._mark_index:] if t == topic]

    def message_entries_for(self, topic):
        with self._lock:
            return [
                (payload, ts)
                for t, payload, _, ts in self.messages[self._mark_index:]
                if t == topic
            ]

    def wait_for_message(self, topic, predicate=None, timeout=30):
        payload, _ = self.wait_for_message_with_time(topic, predicate=predicate, timeout=timeout)
        return payload

    def wait_for_message_with_time(self, topic, predicate=None, timeout=30):
        def check():
            for payload, ts in self.message_entries_for(topic):
                if predicate is None:
                    return payload, ts
                try:
                    if predicate(payload):
                        return payload, ts
                except Exception:
                    continue
            return None

        return wait_for(f"MQTT message on {topic}", check, timeout=timeout, interval=0.1)

    def stop(self):
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            pass


def _mqtt_state_topic(base_topic, entity_type, key):
    return f"{base_topic}/{entity_type}/vehicle_data/{key}/state"


def _mqtt_config_topic(base_topic, entity_type, key):
    return f"{base_topic}/{entity_type}/vehicle_data/{key}/config"


def assert_mqtt_detection_published(mqtt, plate_event, plate_number=TEST_PLATE,
                                    base_topic="homeassistant", manufacturer=None,
                                    reset_timeout=None):
    """Verify the MQTT discovery/state payloads for a matched plate."""
    base_topic = (base_topic or "homeassistant").rstrip("/")
    vehicle_plate_topic = _mqtt_state_topic(base_topic, "sensor", "vehicle_plate")
    vehicle_plate = mqtt.wait_for_message(
        vehicle_plate_topic,
        lambda payload: payload.decode("utf-8", "replace").strip().upper() == plate_number.upper(),
        timeout=45,
    )
    assert vehicle_plate.decode().strip().upper() == plate_number.upper()

    detected = str(plate_event.get("detected_plate") or "").upper()
    mqtt.wait_for_message(
        _mqtt_state_topic(base_topic, "sensor", "detected_plate"),
        lambda payload: payload.decode("utf-8", "replace").strip().upper() == detected,
        timeout=30,
    )
    _, identified_ts = mqtt.wait_for_message_with_time(
        _mqtt_state_topic(base_topic, "sensor", "identified"),
        lambda payload: payload.decode("utf-8", "replace").strip().lower() in ("true", "1"),
        timeout=30,
    )

    image_path = mqtt.wait_for_message(
        _mqtt_state_topic(base_topic, "sensor", "image_path"),
        lambda payload: payload.decode("utf-8", "replace").strip() == plate_event["snapshot"],
        timeout=30,
    ).decode("utf-8", "replace").strip()
    assert image_path == plate_event["snapshot"], (image_path, plate_event["snapshot"])
    status, headers, body = request("GET", image_path)
    assert status == 200 and "image" in headers.get("Content-Type", "").lower()
    assert body.startswith(b"\xff\xd8")

    camera_image = mqtt.wait_for_message(
        _mqtt_state_topic(base_topic, "camera", "snapshot"), timeout=30
    )
    assert camera_image.startswith(b"\xff\xd8") and len(camera_image) > 100

    config_raw = mqtt.wait_for_message(
        _mqtt_config_topic(base_topic, "sensor", "vehicle_plate"), timeout=30
    )
    config_payload = json.loads(config_raw.decode("utf-8"))
    assert config_payload["state_topic"] == vehicle_plate_topic
    assert config_payload["unique_id"] == "vehicle_sensor_vehicle_plate"
    if manufacturer is not None:
        assert config_payload["device"]["manufacturer"] == manufacturer

    if reset_timeout is not None:
        detected_state = _mqtt_state_topic(base_topic, "binary_sensor", "detected")
        # Config/state topics are published with retain=True; wait for the
        # explicit ON then the delayed OFF reset message on the same topic.
        true_payload = mqtt.wait_for_message(
            detected_state,
            lambda payload: payload.decode("utf-8", "replace").strip().lower() in ("true", "1"),
            timeout=30,
        )
        assert true_payload
        false_payload, false_ts = mqtt.wait_for_message_with_time(
            detected_state,
            lambda payload: payload.decode("utf-8", "replace").strip().lower() in ("false", "0"),
            timeout=max(10, reset_timeout + 10),
        )
        assert false_payload
        delay = false_ts - identified_ts
        assert reset_timeout - 1.0 <= delay <= reset_timeout + 10.0, (
            f"binary sensor reset delay {delay:.2f}s for configured {reset_timeout}s"
        )


def webhook_reset():
    status, _, _ = request("POST", WEBHOOK_BASE_URL + "/reset")
    assert status == 200


def webhook_posts():
    status, _, body = request("GET", WEBHOOK_BASE_URL + "/received")
    assert status == 200
    data = json.loads(body.decode("utf-8"))
    assert isinstance(data, list)
    return data


def wait_for_webhook_payload(plate_number=TEST_PLATE, exclude_event_ids=(),
                             min_event_epoch_ms=None, timeout=120):
    exclude = set(exclude_event_ids or ())

    def check():
        for payload in webhook_posts():
            event_id = str(payload.get("frigate_event_id") or "")
            if not event_id or event_id in exclude:
                continue
            if min_event_epoch_ms is not None:
                epoch = continuous_event_epoch_ms(event_id)
                if epoch is None or epoch < min_event_epoch_ms:
                    continue
            if str(payload.get("vehicle_plate") or "").upper() == plate_number.upper():
                return payload
        return None

    return wait_for("webhook detection payload", check, timeout=timeout, interval=0.5)
