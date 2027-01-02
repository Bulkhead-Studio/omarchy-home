#!/usr/bin/env python3
"""Ephemeral real-socket fake Keel (pinned TLS + SSE) and Home Assistant (RFC6455 WS + REST)
servers for offline end-to-end tests of omarchy-home.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import queue
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def generate_ephemeral_tls_cert(temp_dir: Path) -> tuple[Path, Path, str]:
    """Generate a real self-signed EC P-256 cert + key and return (cert_pem, key_pem, sha256_pin)."""
    cert_path = temp_dir / "keel.pem"
    key_path = temp_dir / "keel.key"
    der_path = temp_dir / "keel.der"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=keel.example",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "x509", "-in", str(cert_path), "-outform", "DER", "-out", str(der_path)],
        check=True,
        capture_output=True,
    )
    pin = hashlib.sha256(der_path.read_bytes()).hexdigest().lower()
    return cert_path, key_path, pin


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Pin-mismatch negative tests intentionally drop the TLS socket before HTTP bytes.
        return


class FakeKeelTlsServer:
    """Real TLS 1.2/1.3 Keel Display API server with SSE /v1/events."""

    def __init__(self, token: str = "keel-display-test-tok") -> None:
        self.token = token
        self._tmp = tempfile.TemporaryDirectory()
        self.cert_path, self.key_path, self.pin_sha256 = generate_ephemeral_tls_cert(Path(self._tmp.name))
        self.requests_seen = 0
        self.sse_queues: list[queue.Queue[tuple[str, dict[str, Any]] | None]] = []
        self._lock = threading.Lock()
        self.allow_lock_write = False
        self.guest_mode_active = False
        self.daemon_started_at = "2026-12-31T05:00:00Z"
        self.map_fields: dict[str, Any] = {}
        self.map_error: dict[str, Any] | None = None
        self.get_paths: list[str] = []
        self.sse_ready = threading.Event()
        self.entities: dict[str, dict[str, Any]] = {
            "desk_lamp": {
                "id": "desk_lamp",
                "name": "Desk Lamp",
                "room": "Office",
                "kind": "light",
                "bridged_by_keel": True,
                "hm_uuid": "11111111-1111-4111-8111-111111111111",
                "privileged": False,
                "reachable": True,
                "controllable": True,
                "confirmation": "confirmed",
                "capabilities": {"supports_brightness": True, "supports_color_temp": True, "min_mired": 153, "max_mired": 500},
                "state": {"on": False, "brightness": 50, "color_temp_mired": 300},
            },
            "office_ac": {
                "id": "office_ac",
                "name": "Office AC",
                "room": "Office",
                "kind": "heater_cooler",
                "bridged_by_keel": True,
                "hm_uuid": "11111111-1111-4111-8111-111111111112",
                "privileged": False,
                "reachable": True,
                "controllable": True,
                "confirmation": "confirmed",
                "capabilities": {
                    "min_c": 16.0,
                    "max_c": 30.0,
                    "temp_step": 0.5,
                    "hvac_modes": ["off", "cool", "heat", "auto"],
                    "supports_swing": True,
                    "supports_fan_speed": True,
                    "fan_modes": ["auto", "low", "high"],
                    "power_model": "separate_active",
                },
                "state": {"active": True, "mode": "cool", "current_c": 24.0, "target_c": 22.0, "rotation_speed": 50, "swing": False},
            },
            "front_lock": {
                "id": "front_lock",
                "name": "Front Door",
                "room": "Entryway",
                "kind": "lock",
                "bridged_by_keel": True,
                "hm_uuid": "22222222-2222-4222-8222-222222222222",
                "privileged": True,
                "reachable": True,
                "controllable": True,
                "confirmation": "confirmed",
                "capabilities": {},
                "state": {"locked": True},
            },
            "unbridged_keel_lamp": {
                "id": "unbridged_keel_lamp",
                "name": "Studio Accent",
                "room": "Office",
                "kind": "light",
                "bridged_by_keel": False,
                "hm_uuid": None,
                "privileged": False,
                "reachable": True,
                "controllable": True,
                "read_only": False,
                "confirmation": "confirmed",
                "capabilities": {"supports_brightness": True},
                "state": {"on": True, "brightness": 80},
            },
            "hk:33333333-3333-4333-8333-333333333333": {
                "id": "hk:33333333-3333-4333-8333-333333333333",
                "name": "Patio Strip (Apple Home)",
                "room": "Patio",
                "kind": "light",
                "bridged_by_keel": False,
                "hm_uuid": "33333333-3333-4333-8333-333333333333",
                "privileged": False,
                "reachable": True,
                "controllable": False,
                "read_only": True,
                "confirmation": "confirmed",
                "capabilities": {},
                "state": {},
            },
            "front_bell": {
                "id": "front_bell",
                "name": "Front Doorbell",
                "room": "Entryway",
                "kind": "doorbell",
                "bridged_by_keel": True,
                "hm_uuid": "22222222-2222-4222-8222-222222222223",
                "privileged": False,
                "reachable": True,
                "controllable": False,
                "read_only": True,
                "confirmation": "confirmed",
                "capabilities": {},
                "state": {},
            },
            "kitchen_leak": {
                "id": "kitchen_leak",
                "name": "Kitchen Sink Leak",
                "room": "Kitchen",
                "kind": "leak_sensor",
                "bridged_by_keel": True,
                "hm_uuid": "22222222-2222-4222-8222-222222222224",
                "privileged": False,
                "reachable": True,
                "controllable": False,
                "read_only": True,
                "confirmation": "confirmed",
                "capabilities": {},
                "state": {"detected": False},
            },
        }
        self._server = _ThreadedHTTPServer(("127.0.0.1", 0), self._make_handler())
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        self._server.socket = ctx.wrap_socket(self._server.socket, server_side=True)
        self.port = self._server.server_address[1]
        self.url = f"https://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def push_sse(self, event_name: str, payload: dict[str, Any]) -> None:
        with self._lock:
            for q in list(self.sse_queues):
                q.put((event_name, payload))

    def _make_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _check_auth(self) -> bool:
                outer.requests_seen += 1
                auth = self.headers.get("Authorization") or ""
                if auth != f"Bearer {outer.token}":
                    self._send_json(401, {"error": "unauthorized"})
                    return False
                return True

            def _send_json(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                outer.get_paths.append(self.path)
                if not self._check_auth():
                    return
                parsed = urlparse(self.path)
                if parsed.path == "/v1/map":
                    if outer.map_error is not None:
                        self._send_json(503, outer.map_error)
                        return
                    self._send_json(
                        200,
                        {
                            **outer.map_fields,
                            "home_name": "Test Home",
                            "map_revision": 4,
                            "shadow_only": False,
                            "rooms": ["Office", "Entryway", "Patio", "Kitchen"],
                            "entities": list(outer.entities.values()),
                            "scene_details": [
                                {
                                    "hm_uuid": "44444444-4444-4444-8444-444444444444",
                                    "name": "Focus",
                                    "executability": "full",
                                    "executable_target_count": 1,
                                    "unmanaged_target_count": 0,
                                    "has_privileged_targets": False,
                                }
                            ],
                            "cameras": [
                                {
                                    "id": "hk:cam-front",
                                    "hm_uuid": "55555555-5555-4555-8555-555555555555",
                                    "name": "Front Porch",
                                    "room": "Entryway",
                                    "reachable": True,
                                }
                            ],
                            "presence": {
                                "any_resident_home": True,
                                "residents_home": ["resident_a", "resident_b"],
                                "guests_present": False,
                                "guest_mode_active": outer.guest_mode_active,
                            },
                        },
                    )
                    return

                if parsed.path == "/v1/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    q: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()
                    with outer._lock:
                        outer.sse_queues.append(q)
                    outer.sse_ready.set()
                    stale = bool(self.headers.get("Last-Event-ID"))
                    hello = json.dumps(
                        {
                            "seq": 1,
                            "cursor": "1000:1",
                            "daemon_started_at": outer.daemon_started_at,
                            "resync_required": stale,
                        }
                    )
                    self.wfile.write(f"id: 1000:1\nevent: hello\ndata: {hello}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    try:
                        while True:
                            item = q.get(timeout=5.0)
                            if item is None:
                                self.close_connection = True
                                break
                            ev_name, payload = item
                            data = json.dumps(payload)
                            self.wfile.write(f"event: {ev_name}\ndata: {data}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except (queue.Empty, OSError):
                        pass
                    finally:
                        with outer._lock:
                            if q in outer.sse_queues:
                                outer.sse_queues.remove(q)
                    return

                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
                parsed = urlparse(self.path)

                if parsed.path.startswith("/v1/entities/") and parsed.path.endswith("/set"):
                    eid = parsed.path[len("/v1/entities/") : -len("/set")]
                    from urllib.parse import unquote

                    eid = unquote(eid)
                    if eid.startswith("hk:"):
                        self._send_json(422, {"ok": False, "code": "native_hk_only", "error": "native Apple Home only"})
                        return
                    ent = outer.entities.get(eid)
                    if not ent:
                        self._send_json(404, {"ok": False, "code": "unknown_entity", "error": "unknown"})
                        return
                    if ent.get("privileged") and not outer.allow_lock_write:
                        self._send_json(403, {"ok": False, "code": "privileged_denied", "error": "privileged denied"})
                        return
                    patch = body.get("patch") or {}
                    ent["state"].update(patch)
                    # Real Keel /v1/events SSE entity_changed wire shape (http.rs:2464)
                    outer.push_sse(
                        "entity_changed",
                        {
                            "seq": 2,
                            "entity_id": eid,
                            "patch": patch,
                            "state": ent["state"],
                            "reachable": ent["reachable"],
                            "power_gated_off": False,
                            "booting": False,
                            "confirmation": "confirmed",
                            "pending_fields": [],
                        },
                    )
                    self._send_json(200, {"ok": True, "confirmation": "confirmed", "entity": ent})
                    return

                if parsed.path.startswith("/v1/scenes/") and parsed.path.endswith("/activate"):
                    outer.entities["desk_lamp"]["state"]["on"] = True
                    outer.entities["desk_lamp"]["state"]["brightness"] = 100
                    outer.push_sse(
                        "entity_changed",
                        {
                            "seq": 3,
                            "entity_id": "desk_lamp",
                            "state": outer.entities["desk_lamp"]["state"],
                            "reachable": True,
                            "confirmation": "confirmed",
                            "pending_fields": [],
                        },
                    )
                    self._send_json(200, {"ok": True, "status": "ok"})
                    return

                if parsed.path == "/v1/presence/guest-mode":
                    outer.guest_mode_active = bool(body.get("active", False))
                    outer.push_sse("presence_changed", {"guest_mode_active": outer.guest_mode_active})
                    self._send_json(200, {"ok": True, "guest_mode_active": outer.guest_mode_active})
                    return

                self._send_json(404, {"error": "not found"})

        return Handler

    def close(self) -> None:
        with self._lock:
            for q in list(self.sse_queues):
                q.put(None)
        self._server.shutdown()
        self._server.server_close()
        self._tmp.cleanup()


def _ws_read_frame(sock: socket.socket) -> tuple[int, bytes] | None:
    def exact(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    try:
        hdr = exact(2)
    except (EOFError, OSError):
        return None
    opcode = hdr[0] & 0x0F
    masked = bool(hdr[1] & 0x80)
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", exact(8))[0]
    mask = exact(4) if masked else b""
    payload = exact(length) if length else b""
    if masked:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return opcode, payload


def _ws_send_json(sock: socket.socket, obj: dict[str, Any]) -> None:
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    hdr = bytearray([0x81])
    length = len(raw)
    if length < 126:
        hdr.append(length)
    elif length < 65536:
        hdr.append(126)
        hdr.extend(struct.pack("!H", length))
    else:
        hdr.append(127)
        hdr.extend(struct.pack("!Q", length))
    sock.sendall(bytes(hdr) + raw)


class FakeHomeAssistantServer:
    """Real loopback HTTP + RFC6455 WebSocket Home Assistant server for end-to-end tests."""

    def __init__(self, token: str = "ha-access-tok", refresh_token: str = "ha-refresh-tok") -> None:
        self.token = token
        self.refresh_token = refresh_token
        self.service_calls: list[tuple[str, str, dict[str, Any]]] = []
        self._ws_lock = threading.Lock()
        self._ws_clients: list[tuple[socket.socket, int, threading.Lock]] = []
        self.ws_subscribed = threading.Event()
        self.areas: list[dict[str, str]] = [
            {"area_id": "living", "name": "Living Room"},
            {"area_id": "entryway", "name": "Entryway"},
        ]
        self.entity_registry: list[dict[str, str]] = [
            {"entity_id": "media_player.living_sonos", "area_id": "living"},
            {"entity_id": "camera.porch", "area_id": "entryway"},
            {"entity_id": "binary_sensor.front_doorbell", "area_id": "entryway"},
        ]
        self.states: dict[str, dict[str, Any]] = {
            "light.patio_strip": {
                "entity_id": "light.patio_strip",
                "state": "off",
                "attributes": {
                    "friendly_name": "Raw HA Patio",
                    "supported_color_modes": ["brightness"],
                    "brightness": 0,
                    "hm_uuid": "33333333-3333-4333-8333-333333333333",
                },
            },
            "media_player.living_sonos": {
                "entity_id": "media_player.living_sonos",
                "state": "paused",
                "attributes": {
                    "friendly_name": "Living Sonos",
                    "supported_features": 1 | 4 | 8 | 16384,
                    "volume_level": 0.35,
                    "is_volume_muted": False,
                    "media_title": "Test Track",
                },
            },
            "camera.porch": {
                "entity_id": "camera.porch",
                "state": "idle",
                "attributes": {
                    "friendly_name": "Porch Cam",
                    "entity_picture": "/api/camera_proxy/camera.porch?token=tok123",
                },
            },
        }
        self._server = _ThreadedHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def push_state_changed(
        self,
        entity_id: str,
        old_state_dict: dict[str, Any] | None,
        new_state_dict: dict[str, Any],
    ) -> None:
        if isinstance(new_state_dict, dict):
            self.states[entity_id] = new_state_dict
        with self._ws_lock:
            clients = list(self._ws_clients)
        for sock, sub_id, send_lock in clients:
            try:
                with send_lock:
                    _ws_send_json(
                        sock,
                        {
                            "id": sub_id,
                            "type": "event",
                            "event": {
                                "event_type": "state_changed",
                                "data": {
                                    "entity_id": entity_id,
                                    "old_state": old_state_dict,
                                    "new_state": new_state_dict,
                                },
                            },
                        },
                    )
            except OSError:
                pass

    def _make_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path == "/api/websocket":
                    key = self.headers.get("Sec-WebSocket-Key") or ""
                    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
                    self.send_response(101, "Switching Protocols")
                    self.send_header("Upgrade", "websocket")
                    self.send_header("Connection", "Upgrade")
                    self.send_header("Sec-WebSocket-Accept", accept)
                    self.end_headers()
                    self._handle_ws(self.connection)
                    return

                if self.path == "/api/camera_proxy/camera.porch?token=tok123":
                    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpeg)))
                    self.end_headers()
                    self.wfile.write(jpeg)
                    return

                if self.path == "/api/camera_proxy/camera.bad?token=tok123":
                    bad = b"not-an-image"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(bad)))
                    self.end_headers()
                    self.wfile.write(bad)
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if self.path != "/auth/token":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode("utf-8"))
                grant = (form.get("grant_type") or [""])[0]
                if grant == "refresh_token" and (form.get("refresh_token") or [""])[0] == outer.refresh_token:
                    body = json.dumps({"access_token": outer.token, "expires_in": 1800}).encode("utf-8")
                    self.send_response(200)
                elif grant == "authorization_code" and (form.get("code") or [""])[0] == "good-code":
                    body = json.dumps(
                        {"access_token": outer.token, "refresh_token": outer.refresh_token, "expires_in": 1800}
                    ).encode("utf-8")
                    self.send_response(200)
                else:
                    body = json.dumps({"error_description": "invalid_grant"}).encode("utf-8")
                    self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle_ws(self, sock: socket.socket) -> None:
                send_lock = threading.Lock()

                def send(obj: dict[str, Any]) -> None:
                    with send_lock:
                        _ws_send_json(sock, obj)

                send({"type": "auth_required"})
                frame = _ws_read_frame(sock)
                if not frame:
                    return
                auth_msg = json.loads(frame[1].decode("utf-8"))
                if auth_msg.get("access_token") != outer.token:
                    send({"type": "auth_invalid", "message": "bad token"})
                    return
                send({"type": "auth_ok"})
                sub_id = None
                entry: tuple[socket.socket, int, threading.Lock] | None = None
                try:
                    while True:
                        fr = _ws_read_frame(sock)
                        if not fr or fr[0] == 0x8:
                            break
                        if fr[0] != 0x1:
                            continue
                        msg = json.loads(fr[1].decode("utf-8"))
                        mid = msg.get("id")
                        mtype = msg.get("type")
                        if mtype == "get_config":
                            send({"id": mid, "type": "result", "success": True, "result": {"unit_system": {"temperature": "°C"}}})
                        elif mtype == "config/area_registry/list":
                            send({"id": mid, "type": "result", "success": True, "result": list(outer.areas)})
                        elif mtype == "config/device_registry/list":
                            send({"id": mid, "type": "result", "success": True, "result": []})
                        elif mtype == "config/entity_registry/list":
                            send({"id": mid, "type": "result", "success": True, "result": list(outer.entity_registry)})
                        elif mtype == "get_states":
                            send({"id": mid, "type": "result", "success": True, "result": list(outer.states.values())})
                        elif mtype == "subscribe_events":
                            sub_id = mid
                            send({"id": mid, "type": "result", "success": True, "result": None})
                            with outer._ws_lock:
                                if entry is not None and entry in outer._ws_clients:
                                    outer._ws_clients.remove(entry)
                                entry = (sock, int(sub_id), send_lock)
                                outer._ws_clients.append(entry)
                            outer.ws_subscribed.set()
                        elif mtype == "call_service":
                            dom = msg.get("domain")
                            svc = msg.get("service")
                            sdata = msg.get("service_data") or {}
                            outer.service_calls.append((dom, svc, sdata))
                            eid = sdata.get("entity_id")
                            if eid in outer.states:
                                st = outer.states[eid]
                                if dom == "light":
                                    st["state"] = "on" if svc == "turn_on" else "off"
                                    if "brightness_pct" in sdata:
                                        st["attributes"]["brightness"] = int(round(sdata["brightness_pct"] * 2.55))
                                elif dom == "media_player" and svc == "volume_set":
                                    st["attributes"]["volume_level"] = sdata["volume_level"]
                                send({"id": mid, "type": "result", "success": True, "result": {}})
                                if sub_id is not None:
                                    send(
                                        {
                                            "id": sub_id,
                                            "type": "event",
                                            "event": {"event_type": "state_changed", "data": {"new_state": st}},
                                        }
                                    )
                            else:
                                send({"id": mid, "type": "result", "success": False, "error": {"message": "not found"}})
                finally:
                    if entry is not None:
                        with outer._ws_lock:
                            if entry in outer._ws_clients:
                                outer._ws_clients.remove(entry)

        return Handler

    def close(self) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients)
            self._ws_clients.clear()
        for sock, _sub_id, _lock in clients:
            try:
                sock.close()
            except OSError:
                pass
        self._server.shutdown()
        self._server.server_close()
