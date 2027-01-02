"""HTTP integration tests against a running PlateBook instance/container.

These are skipped unless ``PLATEBOOK_LIVE_URL`` is set. CI starts the freshly
built Docker image and points these tests at http://127.0.0.1:5556:

    PLATEBOOK_LIVE_URL=http://127.0.0.1:5556 pytest tests/integration -m integration
    PLATEBOOK_LIVE_URL=http://127.0.0.1:5556 PLATEBOOK_LIVE_WRITE=1 pytest tests/integration -m integration

They exercise the real HTTP endpoints (not mocked Flask test clients).
Read-only checks always run; plate create/update/delete tests only run with
``PLATEBOOK_LIVE_WRITE=1`` and clean up after themselves.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

import pytest

pytestmark = pytest.mark.integration

BASE_URL = (os.getenv("PLATEBOOK_LIVE_URL") or "").strip().rstrip("/")
WRITE_TESTS = (os.getenv("PLATEBOOK_LIVE_WRITE") or "").strip().lower() in ("1", "true", "yes")
if not BASE_URL:
    pytest.skip("PLATEBOOK_LIVE_URL is not set (live integration tests skipped)", allow_module_level=True)

TIMEOUT = float(os.getenv("PLATEBOOK_LIVE_TIMEOUT", "30"))


def _request(method, path, *, data=None, json_body=None, headers=None):
    url = BASE_URL + path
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
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _get(path, **kwargs):
    return _request("GET", path, **kwargs)


def _json(method, path, **kwargs):
    status, headers, body = _request(method, path, **kwargs)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = None
    return status, headers, data, body


@pytest.fixture(scope="module", autouse=True)
def _live_reachable():
    try:
        status, _, _ = _get("/status")
    except Exception as exc:  # connection refused/timeout
        pytest.skip(f"live instance {BASE_URL} unreachable: {exc}")
    assert status == 200


def test_frontend_page_paths():
    for path in ("/", "/events", "/plates", "/settings", "/benchmark", "/logs"):
        status, headers, body = _get(path, headers={"Accept": "text/html,application/xhtml+xml"})
        assert status == 200, path
        assert "text/html" in headers.get("Content-Type", ""), path
        html = body.decode("utf-8", "replace")
        assert "window.PLATEBOOK" in html, path
        assert "<title>PlateBook</title>" in html, path
        assert "sidebar" in html, path
        assert "Cache-Control" in headers and "no-cache" in headers["Cache-Control"].lower()


def test_api_setup_shape():
    status, _, data, _ = _json("GET", "/api/setup")
    assert status == 200
    assert data["mode"] in ("continuous", "frigate")
    assert isinstance(data["needsSetup"], bool)
    assert set(data["modes"]) == {"continuous", "frigate"}
    for mode, steps in data["modes"].items():
        assert isinstance(steps, list) and steps, mode
        for step in steps:
            assert {"title", "detail", "done", "required"} <= set(step)


def test_events_api_pagination_and_shape():
    status, _, data, _ = _json("GET", "/api/events?limit=3&offset=0")
    assert status == 200
    assert data["limit"] == 3 and data["offset"] == 0
    assert isinstance(data["total"], int) and data["total"] >= 0
    rows = data["rows"]
    assert isinstance(rows, list) and len(rows) <= 3
    for row in rows:
        assert "event_id" in row and "created_at" in row and "event_type" in row
        assert not str(row["event_id"]).startswith("test-upload-")
        assert "clip" not in row  # removed dead field
    if data["total"] > 3:
        status2, _, page2, _ = _json("GET", "/api/events?limit=3&offset=3")
        assert status2 == 200
        ids1 = {r["event_id"] for r in rows}
        ids2 = {r["event_id"] for r in page2["rows"]}
        assert ids1.isdisjoint(ids2)
    # limit clamps to 100 and malformed offset falls back to 0
    status3, _, clamped, _ = _json("GET", "/api/events?limit=9999&offset=bad")
    assert status3 == 200 and clamped["limit"] <= 100
    assert clamped["offset"] == 0


def test_partials_events_and_plates():
    for path in ("/partials/events?limit=5&offset=0", "/partials/plates"):
        status, headers, body = _get(path, headers={"Accept": "text/html"})
        assert status == 200, path
        assert "text/html" in headers.get("Content-Type", "")
        assert body.strip(), path
    status, _, events_html = _get("/partials/events?limit=5&offset=0")
    assert status == 200 and b"event-item" in events_html
    status, _, plates_html = _get("/partials/plates")
    assert status == 200
    plates = json.loads(_get("/plates")[2].decode())
    if plates:
        assert b"plate-row-item" in plates_html


def test_plates_api_shape():
    status, _, plates, _ = _json("GET", "/plates")
    assert status == 200
    assert isinstance(plates, list)
    for plate in plates:
        assert "plate_id" in plate
        assert "number" in plate
        assert "enabled" in plate
        assert "is_guest" in plate


def test_config_api_and_partial_mask_secrets():
    status, _, cfg, _ = _json("GET", "/config")
    assert status == 200
    pr = cfg["plate_recogniser"]
    assert "cameras" in pr and "fast_alpr" in pr
    for field in ("mqtt_password", "frigate_password", "mqtt_destination_password"):
        if pr.get(field):
            assert pr[field] == "********", f"{field} leaked in /config"
    status, headers, body = _get("/partials/config", headers={"Accept": "text/html"})
    assert status == 200
    assert "text/html" in headers.get("Content-Type", "")
    html = body.decode("utf-8", "replace")
    assert "configPanel" in html and "settings-tabs" in html
    for secret_field in ("mqtt_password", "frigate_password", "mqtt_destination_password"):
        secret = pr.get(secret_field)
        if secret and secret != "********":
            assert secret not in html


def test_status_stats_and_progress():
    status, _, data, _ = _json("GET", "/status")
    assert status == 200
    assert data["mode"] in ("continuous", "frigate")
    assert isinstance(data["running"], bool)
    assert isinstance(data["status"], str)

    status, _, stats, _ = _json("GET", "/api/system/stats")
    assert status == 200
    assert stats["scope"] in ("container", "host")
    assert "cpu_pct" in stats
    assert stats.get("ram") is None or {"pct", "used_mb", "total_mb"} <= set(stats["ram"])

    status, _, prog, _ = _json("GET", "/test-video/progress")
    assert status == 200
    assert isinstance(prog.get("running"), bool)


def test_logs_json_and_page_path():
    status, _, data, _ = _json("GET", "/logs?lines=5&hide_access=true")
    assert status == 200
    lines = data["lines"]
    assert isinstance(lines, list) and len(lines) <= 5
    access = re.compile(r'"(?:GET|POST|PUT|DELETE|HEAD|OPTIONS|PATCH) \S+ HTTP/[0-9.]+" \d{3}')
    assert all(not access.search(line) for line in lines)
    status, headers, body = _get("/logs", headers={"Accept": "text/html,application/xhtml+xml"})
    assert status == 200
    assert "text/html" in headers.get("Content-Type", "")
    assert b"window.PLATEBOOK" in body


def test_debug_metrics_list_and_detail():
    status, _, data, _ = _json("GET", "/api/metrics?event_type=debug&limit=5&offset=0")
    assert status == 200
    assert isinstance(data["rows"], list) and len(data["rows"]) <= 5
    assert isinstance(data["total"], int)
    for row in data["rows"]:
        assert "event_id" in row and "detected_at" in row
        assert "settings" in row
        if row.get("status") != "running":
            assert row["event_id"].startswith("test-upload-")
    if data["rows"]:
        eid = data["rows"][0]["event_id"]
        status, _, detail, _ = _json("GET", "/api/metrics/" + urllib.parse.quote(eid))
        if status == 200:
            assert "timings" in detail and "assessment" in detail
            assert "models" in detail or "settings" in detail


def test_latest_event_endpoints():
    status, _, data, _ = _json("GET", "/api/events?limit=1&offset=0")
    assert status == 200
    if not data["rows"]:
        pytest.skip("live instance has no events")
    event_id = data["rows"][0]["event_id"]
    quoted = urllib.parse.quote(event_id)
    status, _, plate_events, _ = _json("GET", f"/plate-events/{quoted}")
    assert status == 200 and isinstance(plate_events, list)
    for pe in plate_events:
        if pe.get("plate_event_id"):
            snap = "/plate-events/snapshot/" + urllib.parse.quote(pe["plate_event_id"])
            s_status, s_headers, _ = _get(snap)
            assert s_status in (200, 404)
            if s_status == 200:
                assert "image" in s_headers.get("Content-Type", "")


def test_removed_and_missing_routes_404():
    assert _get("/plate")[0] == 404
    assert _get("/api/metrics/__does_not_exist__")[0] == 404
    assert _get("/cameras/__does_not_exist__/frame.jpg")[0] == 404


@pytest.mark.skipif(not WRITE_TESTS, reason="set PLATEBOOK_LIVE_WRITE=1 to run live write tests")
def test_plate_crud_round_trip_with_cleanup():
    number = "IT" + uuid.uuid4().hex[:7].upper()
    plate_id = None
    try:
        status, _, created, body = _json("POST", "/plates", data={
            "number": number,
            "vehicle_brand": "Integration",
            "vehicle_model": "Test",
            "vehicle_owner": "Live Test",
            "enabled": "1",
        })
        assert status == 200, body[:300]
        plate_id = created["plate_id"]
        assert created["number"] == number

        status, _, plates, _ = _json("GET", "/plates")
        assert status == 200 and any(p["plate_id"] == plate_id for p in plates)

        status, _, updated, _ = _json("PUT", "/plates/" + plate_id, data={
            "number": number,
            "vehicle_brand": "IntegrationEdited",
            "vehicle_model": "Test",
            "vehicle_owner": "Live Test",
            "enabled": "1",
        })
        assert status == 200 and updated["vehicle_brand"] == "IntegrationEdited"

        # guest conversion gets expiry, convert back clears it
        status, _, guest, _ = _json("PUT", "/plates/" + plate_id, data={
            "is_guest": "1", "expiry_hours": "2",
        })
        assert status == 200 and guest["expires_at"]
        status, _, normal, _ = _json("PUT", "/plates/" + plate_id, data={"is_guest": "0"})
        assert status == 200 and normal["expires_at"] in (None, "")
    finally:
        if plate_id:
            status, _, _, _ = _json("DELETE", "/plates/" + plate_id)
            assert status == 200
            _, _, plates, _ = _json("GET", "/plates")
            assert not any(p["plate_id"] == plate_id for p in plates)
