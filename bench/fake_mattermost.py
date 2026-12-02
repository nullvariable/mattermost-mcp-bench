"""Fake Mattermost for the benchmark harness: REST endpoints + RFC 6455 websocket.

Adapted from the `FakeMM` class in mattermost-mcp-roc/tests/e2e.py
(https://github.com/nullvariable/mattermost-mcp-roc, MIT). The REST routes,
the websocket handshake/frame parser (which rejects unmasked client frames),
the `ping` → pong reply and the `posted` event shape are taken from there.

Changes for benchmarking:
  * every REST request is timestamped with time.perf_counter() on arrival, so
    tool round-trips can be measured fake-side;
  * every outbound `posted` frame returns its perf_counter() send time;
  * `GET /channels/{id}/posts` honours `per_page` and returns newest-first,
    like the real server, so a pre-seeded history of K posts behaves properly;
  * `blackhole()` turns the current websocket(s) half-dead: the TCP connection
    stays open, no close frame is sent, pings go unanswered and no events are
    pushed. New connections after that are served normally;
  * `/users/ids` answers for any requested id instead of a fixed pair.

Stdlib only.
"""

import base64
import hashlib
import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BOT_ID = "bot-user"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def mk_post(pid, create_at, channel, user_id="user-id", message=None, ptype=""):
    # From e2e.py.
    return {
        "id": pid,
        "channel_id": channel,
        "user_id": user_id,
        "message": message if message is not None else f"msg {pid}",
        "create_at": create_at,
        "root_id": "",
        "type": ptype,
    }


class FakeMM:
    def __init__(self, channel):
        self.channel = channel
        self.lock = threading.Lock()
        self.posts = []  # channel history (server side)
        self.requests = []  # (perf_counter, method, path, auth, body)
        self.ws_connections = 0
        self.ws_frames = []  # parsed client frames
        self.pings = 0
        self.sockets = []
        self.post_arrivals = threading.Condition(self.lock)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _json(self, status, obj):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _record(self, t, body):
                with fake.lock:
                    fake.requests.append((t, self.command, self.path, self.headers.get("Authorization"), body))
                    fake.post_arrivals.notify_all()

            def do_GET(self):
                t = time.perf_counter()
                url = urlparse(self.path)
                if url.path == "/api/v4/websocket":
                    return fake._websocket(self)
                self._record(t, None)
                if url.path == "/api/v4/users/me":
                    return self._json(200, {"id": BOT_ID, "username": "bot"})
                if url.path == f"/api/v4/channels/{fake.channel}/posts":
                    per_page = int(parse_qs(url.query).get("per_page", ["60"])[0])
                    with fake.lock:
                        ordered = sorted(fake.posts, key=lambda p: -p["create_at"])[:per_page]
                    return self._json(200, {"order": [p["id"] for p in ordered], "posts": {p["id"]: p for p in ordered}})
                if url.path == f"/api/v4/channels/{fake.channel}":
                    return self._json(200, {"id": fake.channel, "team_id": "team1"})
                return self._json(404, {"message": "not found"})

            def do_POST(self):
                t = time.perf_counter()
                raw = self._body()
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw
                self._record(t, body)
                if self.path == "/api/v4/posts":
                    return self._json(201, {"id": "new"})
                if self.path == "/api/v4/reactions":
                    return self._json(200, {})
                if self.path == "/api/v4/users/ids":
                    ids = body if isinstance(body, list) else []
                    return self._json(200, [{"id": i, "username": f"user-{i[:6]}"} for i in ids])
                if self.path.startswith("/api/v4/users/") and self.path.endswith("/typing"):
                    return self._json(200, {})
                return self._json(404, {"message": "not found"})

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # clients hanging up mid-keepalive is normal here

        self.server = QuietServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # -- websocket (handshake + frame loop from e2e.py) ----------------------

    def _websocket(self, handler):
        key = handler.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        handler.wfile.write(
            ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        handler.wfile.flush()
        conn = handler.connection
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        wlock = threading.Lock()
        entry = {"conn": conn, "wlock": wlock, "open": True, "dead": False, "authed_at": None}
        with self.lock:
            self.ws_connections += 1
            self.sockets.append(entry)
        rfile = handler.rfile
        try:
            while True:
                head = rfile.read(2)
                if len(head) < 2:
                    break
                op = head[0] & 0x0F
                masked = head[1] & 0x80
                n = head[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", rfile.read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", rfile.read(8))[0]
                mask = rfile.read(4) if masked else b"\0\0\0\0"
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(rfile.read(n)))
                if not masked:
                    raise RuntimeError("client frame was not masked")
                if op == 0x8:
                    break
                if entry["dead"]:
                    continue  # half-dead: swallow everything, answer nothing
                if op == 0x9:  # protocol-level ping → pong
                    self._send_raw(entry, 0x8A, payload)
                if op == 0x1:
                    frame = json.loads(payload)
                    with self.lock:
                        self.ws_frames.append(frame)
                        if frame.get("action") == "authentication_challenge" and entry["authed_at"] is None:
                            entry["authed_at"] = time.perf_counter()
                    if frame.get("action") == "ping":
                        with self.lock:
                            self.pings += 1
                        self._send(entry, {"status": "OK", "data": {"text": "pong"}, "seq_reply": frame["seq"]})
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            entry["open"] = False
            handler.close_connection = True

    def _send_raw(self, entry, first_byte, data):
        n = len(data)
        head = bytes([first_byte, n]) if n < 126 else bytes([first_byte, 126]) + struct.pack(">H", n) if n < 65536 \
            else bytes([first_byte, 127]) + struct.pack(">Q", n)
        with entry["wlock"]:
            try:
                entry["conn"].sendall(head + data)
            except OSError:
                entry["open"] = False

    def _send(self, entry, obj):
        self._send_raw(entry, 0x81, json.dumps(obj).encode())

    def send_posted(self, post, sender="alice"):
        """Push a `posted` event to every live socket; returns perf_counter() at send (None if no live socket)."""
        frame = {"event": "posted", "broadcast": {"channel_id": post["channel_id"]},
                 "data": {"post": json.dumps(post), "sender_name": sender}}
        with self.lock:
            self.posts.append(post)
            live = [s for s in self.sockets if s["open"] and not s["dead"]]
        if not live:
            return None
        t = time.perf_counter()
        for s in live:
            self._send(s, frame)
        return t

    def add_history(self, post):
        """Add a post to REST history only (no websocket event) — e.g. during an outage."""
        with self.lock:
            self.posts.append(post)

    def blackhole(self):
        """Make every current socket half-dead (no close frame, no pongs, no events)."""
        with self.lock:
            for s in self.sockets:
                s["dead"] = True
        return time.perf_counter()

    def healthy_authed_sockets(self):
        with self.lock:
            return sum(1 for s in self.sockets if s["open"] and not s["dead"] and s["authed_at"] is not None)

    def wait_post_requests(self, n, timeout):
        """Block until at least n `POST /api/v4/posts` requests have arrived; return them."""
        deadline = time.perf_counter() + timeout
        with self.lock:
            while True:
                got = [r for r in self.requests if r[1] == "POST" and r[2] == "/api/v4/posts"]
                left = deadline - time.perf_counter()
                if len(got) >= n or left <= 0:
                    return got
                self.post_arrivals.wait(left)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        with self.lock:
            for s in self.sockets:
                try:
                    s["conn"].shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
