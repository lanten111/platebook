"""Tiny webhook receiver + mock Frigate used by the Docker integration tests.

POST /webhook stores the JSON body; GET /received returns all stored payloads;
POST /reset clears them; GET /health returns ok.

Mock Frigate endpoints (for frigate_host/frigate_port/auth clip tests):
  POST /api/login                  -> {"token": ...} if credentials match
  GET  /api/events/<id>/clip       -> requires Bearer token or Basic auth
"""
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

POSTS = []
LOCK = threading.Lock()

FRIGATE_USER = "friger"
FRIGATE_PASS = "frigsecret"
FRIGATE_TOKEN = "mock-frigate-token"
MOCK_CLIP = b"\x00\x00\x00\x18ftypmp42" + (b"mock-frigate-clip-frame" * 1000)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body, content_type="application/json", headers=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        auth = self.headers.get("Authorization") or ""
        if auth == f"Bearer {FRIGATE_TOKEN}":
            return True
        expected = base64.b64encode(f"{FRIGATE_USER}:{FRIGATE_PASS}".encode()).decode()
        return auth == f"Basic {expected}"

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            return self._send(200, "ok", "text/plain")
        if path == "/received":
            with LOCK:
                payload = list(POSTS)
            return self._send(200, json.dumps(payload))
        if path.startswith("/api/events/") and path.endswith("/clip"):
            if not self._authorized():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            return self._send(200, MOCK_CLIP, "video/mp4")
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/reset":
            with LOCK:
                POSTS.clear()
            return self._send(200, json.dumps({"ok": True}))
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            payload = {"_raw": raw.decode("utf-8", "replace")}
        if path == "/api/login":
            if payload.get("username") == FRIGATE_USER and payload.get("password") == FRIGATE_PASS:
                return self._send(200, json.dumps({"token": FRIGATE_TOKEN}))
            return self._send(401, json.dumps({"error": "bad credentials"}))
        if path == "/webhook":
            with LOCK:
                POSTS.append(payload)
            return self._send(200, json.dumps({"ok": True}))
        return self._send(404, json.dumps({"error": "not found"}))


def main():
    server = ThreadingHTTPServer(("0.0.0.0", 8099), Handler)
    print("webhook/mock-frigate sink listening on :8099", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
