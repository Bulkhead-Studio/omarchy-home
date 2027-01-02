#!/usr/bin/env python3
"""Home Assistant adapter (pure stdlib RFC6455 WebSocket + REST + loopback OAuth +
fail-closed trusted_networks SSID guard + optional bounded /api/camera_proxy stills).

Standard library only (Python 3.11+).
INVARIANT: `local_url` is never attempted unless `trusted_networks` is configured AND
matches the active Wi-Fi SSID (fail-closed on missing nmcli, errors, Ethernet, or mismatch).
INVARIANT: Camera stills are fetched strictly on demand while the panel is open, validated
for magic bytes and byte size, and written atomically (0600) inside private runtime tmpfs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import http.server
import json
import re
import secrets
import select
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

from home_protocol import (
    MAX_JSON_BYTES,
    MAX_SNAPSHOT_BYTES,
    HomeBridgeError,
    ProviderConfig,
    is_loopback_host,
    runtime_dir,
    sanitize_text,
    validate_resolved_ip,
    write_private_bytes,
)

WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_WS_MESSAGE_BYTES = 32 * 1024 * 1024
HTTP_TIMEOUT = 8.0
WS_OPEN_TIMEOUT = 10.0
OAUTH_CALLBACK_PORT = 47293
OAUTH_TIMEOUT = 180.0

HA_ENTITY_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
HA_PICTURE_RE = re.compile(r"^/api/camera_proxy/[a-z0-9_]+\.[a-z0-9_]+\?token=[A-Za-z0-9_-]{1,128}$")
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

SENSOR_CLASS_TO_DOMAIN: dict[str, str] = {
    "temperature": "temperature",
    "humidity": "humidity",
    "carbon_dioxide": "co2",
    "pm25": "air_quality",
    "aqi": "air_quality",
    "illuminance": "illuminance",
    "pressure": "pressure",
    "atmospheric_pressure": "pressure",
}


def current_wifi_ssid() -> str | None:
    """Return the active Wi-Fi SSID via nmcli, failing closed (None) on any error."""
    if not shutil.which("nmcli"):
        return None
    try:
        res = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        if not line.startswith("yes:"):
            continue
        raw_ssid = line[4:].replace("\\:", ":").replace("\\\\", "\\").strip()
        if raw_ssid:
            return raw_ssid
    return None


def should_use_local_url(
    provider: ProviderConfig,
    ssid_lookup: Callable[[], str | None] = current_wifi_ssid,
) -> bool:
    """Fail-closed gate for trying HA `local_url` ahead of primary `url`."""
    if not provider.local_url or not provider.trusted_networks:
        return False
    ssid = ssid_lookup()
    if not ssid:
        return False
    return ssid in provider.trusted_networks


def _open_http_conn(
    url: str,
    *,
    allow_plaintext: bool = False,
    timeout: float = HTTP_TIMEOUT,
) -> tuple[http.client.HTTPConnection, str]:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    if scheme == "http" and not is_loopback_host(host) and not allow_plaintext:
        raise HomeBridgeError("plaintextForbidden", "plaintext http:// is disabled for this server")
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise HomeBridgeError("connectionError", f"could not resolve {host}")
    for _fam, _st, _pr, _canon, sockaddr in infos:
        validate_resolved_ip(sockaddr[0], require_loopback=False)
    if scheme == "https":
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return http.client.HTTPSConnection(host, port=port, timeout=timeout, context=ctx), f"{scheme}://{host}:{port}"
    return http.client.HTTPConnection(host, port=port, timeout=timeout), f"{scheme}://{host}:{port}"


def _recv_exact(sock: socket.socket, count: int, timeout: float) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + timeout
    while len(buf) < count:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise socket.timeout("websocket read timed out")
        sock.settimeout(rem)
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise EOFError("websocket closed")
        buf.extend(chunk)
    return bytes(buf)


class StdlibWebSocket:
    """Minimal RFC6455 client over Python stdlib socket/ssl (zero third-party packages)."""

    def __init__(self, url: str, *, allow_plaintext: bool = False, timeout: float = WS_OPEN_TIMEOUT) -> None:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme == "https":
            ws_scheme = "wss"
        elif scheme == "http":
            ws_scheme = "ws"
        else:
            ws_scheme = scheme
        if ws_scheme not in ("ws", "wss"):
            raise HomeBridgeError("invalidUrl", "unsupported WebSocket scheme")
        host = parsed.hostname or ""
        port = parsed.port or (443 if ws_scheme == "wss" else 80)
        if ws_scheme == "ws" and not is_loopback_host(host) and not allow_plaintext:
            raise HomeBridgeError("plaintextForbidden", "plaintext ws:// requires explicit allow_plaintext opt-in")

        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not infos:
            raise HomeBridgeError("connectionError", f"could not resolve {host}")

        raw_sock: socket.socket | None = None
        last_err: Exception | None = None
        for family, socktype, proto, _canon, sockaddr in infos:
            validate_resolved_ip(sockaddr[0], require_loopback=False)
            try:
                raw_sock = socket.socket(family, socktype, proto)
                raw_sock.settimeout(timeout)
                raw_sock.connect(sockaddr)
                break
            except OSError as exc:
                last_err = exc
                if raw_sock is not None:
                    raw_sock.close()
                    raw_sock = None
        if raw_sock is None:
            raise HomeBridgeError("connectionError", str(last_err or "connect failed"))

        sock: socket.socket = raw_sock
        if ws_scheme == "wss":
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            except Exception as exc:
                raw_sock.close()
                raise HomeBridgeError("tlsError", str(exc)) from exc

        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        expected_accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC_GUID).encode("ascii")).digest()).decode("ascii")
        host_hdr = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        path = parsed.path or "/api/websocket"
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "User-Agent: omarchy-home/0.1\r\n\r\n"
        ).encode("ascii")
        try:
            sock.sendall(req)
            resp_buf = bytearray()
            while b"\r\n\r\n" not in resp_buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise HomeBridgeError("connectionError", "EOF during WebSocket handshake")
                resp_buf.extend(chunk)
                if len(resp_buf) > 16384:
                    raise HomeBridgeError("protocolError", "WebSocket handshake header too large")
            header_raw, leftover = bytes(resp_buf).split(b"\r\n\r\n", 1)
            lines = header_raw.decode("iso-8859-1").split("\r\n")
            if not lines or " 101 " not in lines[0]:
                raise HomeBridgeError("connectionError", f"WebSocket upgrade rejected: {lines[0] if lines else ''}")
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            accept = headers.get("sec-websocket-accept", "")
            if not hmac.compare_digest(accept, expected_accept):
                raise HomeBridgeError("protocolError", "invalid Sec-WebSocket-Accept")
        except Exception:
            sock.close()
            raise

        self._sock = sock
        self._leftover = bytearray(leftover)
        self._send_lock = threading.Lock()
        self._closed = False

    def _read_bytes(self, count: int, timeout: float) -> bytes:
        out = bytearray()
        if self._leftover:
            take = min(count, len(self._leftover))
            out.extend(self._leftover[:take])
            del self._leftover[:take]
        if len(out) < count:
            out.extend(_recv_exact(self._sock, count - len(out), timeout))
        return bytes(out)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise HomeBridgeError("connectionError", "WebSocket is closed")
        mask_key = secrets.token_bytes(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def send_json(self, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self._send_frame(0x1, raw)

    def send_ping(self) -> None:
        self._send_frame(0x9, b"ping")

    def has_readable(self, timeout: float) -> bool:
        if self._closed:
            return False
        if self._leftover:
            return True
        if isinstance(self._sock, ssl.SSLSocket) and self._sock.pending() > 0:
            return True
        try:
            rlist, _, _ = select.select([self._sock], [], [], timeout)
            return bool(rlist)
        except (OSError, ValueError):
            return False

    def recv_json(self, timeout: float = 30.0) -> dict[str, Any] | None:
        """Read one complete JSON text message; returns None on clean close."""
        fragments = bytearray()
        reading_text = False
        while True:
            hdr = self._read_bytes(2, timeout)
            fin = bool(hdr[0] & 0x80)
            opcode = hdr[0] & 0x0F
            masked = bool(hdr[1] & 0x80)
            length = hdr[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_bytes(2, timeout))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_bytes(8, timeout))[0]
            if length > MAX_WS_MESSAGE_BYTES or (len(fragments) + length) > MAX_WS_MESSAGE_BYTES:
                raise HomeBridgeError("responseTooLarge", "Home Assistant WebSocket frame exceeded size limit")
            mask_key = self._read_bytes(4, timeout) if masked else b""
            payload = self._read_bytes(length, timeout) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                self.close()
                return None
            if opcode == 0x9:  # Ping
                self._send_frame(0xA, payload[:125])
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x1:  # Text
                fragments = bytearray(payload)
                reading_text = True
            elif opcode == 0x0 and reading_text:  # Continuation
                fragments.extend(payload)
            else:
                continue

            if fin and reading_text:
                data = json.loads(fragments.decode("utf-8"))
                return data if isinstance(data, dict) else {}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def exchange_oauth_token(
    base_url: str,
    form_fields: dict[str, str],
    *,
    allow_plaintext: bool = False,
) -> dict[str, Any]:
    conn, _origin = _open_http_conn(base_url, allow_plaintext=allow_plaintext, timeout=10.0)
    try:
        body = urlencode(form_fields).encode("ascii")
        conn.request(
            "POST",
            "/auth/token",
            body=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": "omarchy-home/0.1",
            },
        )
        resp = conn.getresponse()
        raw = resp.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise HomeBridgeError("responseTooLarge", "OAuth response too large")
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if resp.status != 200 or not isinstance(data, dict) or not data.get("access_token"):
            raise HomeBridgeError("authError", sanitize_text(data.get("error_description") or "OAuth token exchange failed", 100))
        return data
    except HomeBridgeError:
        raise
    except (OSError, ssl.SSLError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise HomeBridgeError("authError", str(exc)) from exc
    finally:
        conn.close()


def refresh_oauth_access_token(
    base_url: str,
    refresh_token: str,
    *,
    client_id: str | None = None,
    allow_plaintext: bool = False,
) -> str:
    cid = client_id or f"http://127.0.0.1:{OAUTH_CALLBACK_PORT}/"
    data = exchange_oauth_token(
        base_url,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": cid,
        },
        allow_plaintext=allow_plaintext,
    )
    return str(data["access_token"])


class _ReusableHTTPServer(http.server.HTTPServer):
    allow_reuse_address = True


def oauth_login_loopback(
    base_url: str,
    *,
    port: int = OAUTH_CALLBACK_PORT,
    allow_plaintext: bool = False,
    open_browser: bool = True,
    timeout: float = OAUTH_TIMEOUT,
    cancel_event: threading.Event | None = None,
    on_auth_url: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Run Home Assistant loopback OAuth flow, returning {refresh_token, access_token, client_id}."""
    state_nonce = secrets.token_urlsafe(24)
    result_box: dict[str, str] = {}
    done_event = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/auth/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = parse_qs(parsed.query)
            code = (qs.get("code") or [""])[0]
            got_state = (qs.get("state") or [""])[0]
            if not code or not hmac.compare_digest(got_state, state_nonce):
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Invalid authorization state. Return to Omarchy Home.")
                return
            result_box["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Signed in to Omarchy Home. You can close this tab.")
            done_event.set()

    server = _ReusableHTTPServer(("127.0.0.1", port), CallbackHandler)
    actual_port = server.server_address[1]
    client_id = f"http://127.0.0.1:{actual_port}/"
    redirect_uri = f"http://127.0.0.1:{actual_port}/auth/callback"
    auth_url = f"{base_url.rstrip('/')}/auth/authorize?" + urlencode(
        {"client_id": client_id, "redirect_uri": redirect_uri, "state": state_nonce}
    )
    server.timeout = 0.25

    def serve() -> None:
        deadline = time.monotonic() + timeout
        while not done_event.is_set() and time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                break
            server.handle_request()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        if on_auth_url is not None:
            on_auth_url(auth_url)
        elif open_browser and shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", auth_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + timeout
        while not done_event.is_set() and time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                break
            done_event.wait(0.2)
    finally:
        server.server_close()
        thread.join(timeout=2.0)

    if "code" not in result_box:
        raise HomeBridgeError("authCancelled", "Home Assistant browser sign-in cancelled or timed out")

    tok = exchange_oauth_token(
        base_url,
        {
            "grant_type": "authorization_code",
            "code": result_box["code"],
            "client_id": client_id,
        },
        allow_plaintext=allow_plaintext,
    )
    return {
        "access_token": str(tok["access_token"]),
        "refresh_token": str(tok.get("refresh_token") or ""),
        "client_id": client_id,
    }


def _ha_domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0].lower() if "." in entity_id else "sensor"


def project_ha_entity(
    provider_id: str,
    raw: dict[str, Any],
    *,
    area_name: str = "",
    unit_temp: str = "°C",
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Project one HA state object into (entity, scene, camera); exactly one is populated."""
    entity_id = str(raw.get("entity_id") or "")
    if not HA_ENTITY_RE.match(entity_id):
        return None, None, None
    ha_dom = _ha_domain(entity_id)
    raw_state = str(raw.get("state") or "")
    attrs = raw.get("attributes") if isinstance(raw.get("attributes"), dict) else {}
    name = sanitize_text(attrs.get("friendly_name") or entity_id, 80)
    reachable = raw_state not in ("unavailable", "unknown")
    features = int(attrs.get("supported_features") or 0) if isinstance(attrs.get("supported_features"), (int, float)) else 0

    if ha_dom == "scene":
        return (
            None,
            {
                "uid": f"{provider_id}:{entity_id}",
                "providerId": provider_id,
                "nativeId": entity_id,
                "hmUuid": "",
                "name": name,
                "executability": "full",
                "executableTargetCount": 0,
                "unmanagedTargetCount": 0,
                "hasPrivilegedTargets": False,
            },
            None,
        )

    if ha_dom == "camera":
        pic = attrs.get("entity_picture")
        safe_pic = pic if isinstance(pic, str) and HA_PICTURE_RE.match(pic) else ""
        return (
            None,
            None,
            {
                "uid": f"{provider_id}:{entity_id}",
                "providerId": provider_id,
                "cameraSource": "home_assistant",
                "nativeId": entity_id,
                "hmUuid": "",
                "name": name,
                "room": sanitize_text(area_name, 60),
                "reachable": reachable,
                "picturePath": safe_pic,
            },
        )

    canonical_dom = ha_dom
    caps: dict[str, Any] = {}
    st: dict[str, Any] = {}
    controllable = True
    privileged = False
    device_class = str(attrs.get("device_class") or "").lower()

    if ha_dom == "light":
        color_modes = {str(m).lower() for m in (attrs.get("supported_color_modes") or [])}
        supports_brightness = bool(
            color_modes - {"onoff", "unknown"} or (attrs.get("brightness") is not None)
        )
        supports_color = bool(color_modes & {"hs", "rgb", "rgbw", "rgbww", "xy"})
        supports_ct = "color_temp" in color_modes
        caps = {
            "supportsBrightness": supports_brightness,
            "supportsColor": supports_color,
            "supportsColorTemp": supports_ct,
        }
        if supports_ct:
            caps["minMired"] = int(attrs.get("min_mireds") or 153)
            caps["maxMired"] = int(attrs.get("max_mireds") or 500)
        st["on"] = raw_state == "on"
        if isinstance(attrs.get("brightness"), (int, float)):
            st["brightness"] = max(0, min(100, int(round(float(attrs["brightness"]) * 100.0 / 255.0))))
        if isinstance(attrs.get("color_temp"), (int, float)):
            st["colorTempMired"] = int(round(float(attrs["color_temp"])))
        hs = attrs.get("hs_color")
        if isinstance(hs, list) and len(hs) == 2:
            st["hue"] = int(round(float(hs[0])))
            st["saturation"] = int(round(float(hs[1])))
    elif ha_dom in ("switch", "input_boolean"):
        canonical_dom = "outlet" if device_class == "outlet" else "switch"
        st["on"] = raw_state == "on"
    elif ha_dom == "climate":
        hvac_modes = [str(m).lower() for m in (attrs.get("hvac_modes") or ["off"])]
        caps = {
            "minC": float(attrs.get("min_temp") or 16.0),
            "maxC": float(attrs.get("max_temp") or 30.0),
            "tempStep": float(attrs.get("target_temp_step") or 0.5),
            "hvacModes": hvac_modes,
            "supportsSwing": bool(attrs.get("swing_modes")),
            "supportsFanSpeed": bool(attrs.get("fan_modes")),
            "fanModes": [str(m) for m in (attrs.get("fan_modes") or [])],
            "powerModel": "mode_off",
        }
        st["on"] = raw_state != "off"
        st["mode"] = raw_state.lower()
        if isinstance(attrs.get("current_temperature"), (int, float)):
            st["currentTempC"] = round(float(attrs["current_temperature"]), 1)
        if isinstance(attrs.get("temperature"), (int, float)):
            st["targetTempC"] = round(float(attrs["temperature"]), 1)
        if attrs.get("fan_mode"):
            st["fanMode"] = sanitize_text(attrs["fan_mode"], 32)
        if attrs.get("swing_mode"):
            st["swing"] = str(attrs["swing_mode"]).lower() not in ("off", "none")
    elif ha_dom == "fan":
        caps = {
            "supportsSpeed": bool(features & 1) or (attrs.get("percentage") is not None),
            "supportsSwing": bool(features & 2),
            "presetModes": [str(m) for m in (attrs.get("preset_modes") or [])],
        }
        st["on"] = raw_state == "on"
        if isinstance(attrs.get("percentage"), (int, float)):
            st["speed"] = max(0, min(100, int(round(float(attrs["percentage"])))))
        st["swing"] = bool(attrs.get("oscillating", False))
        if attrs.get("preset_mode"):
            st["presetMode"] = sanitize_text(attrs["preset_mode"], 32)
    elif ha_dom == "humidifier":
        caps = {
            "minHumidity": int(attrs.get("min_humidity") or 0),
            "maxHumidity": int(attrs.get("max_humidity") or 100),
        }
        st["on"] = raw_state == "on"
        if isinstance(attrs.get("humidity"), (int, float)):
            st["targetHumidity"] = int(round(float(attrs["humidity"])))
    elif ha_dom == "cover":
        if device_class == "garage":
            canonical_dom = "garage_door"
            privileged = True
        caps = {
            "supportsPosition": bool(features & 4) or (attrs.get("current_position") is not None),
            "supportsStop": bool(features & 8),
            "deviceClass": device_class or "blind",
        }
        st["open"] = raw_state in ("open", "opening")
        st["doorState"] = raw_state.lower()
        if isinstance(attrs.get("current_position"), (int, float)):
            st["position"] = max(0, min(100, int(round(float(attrs["current_position"])))))
    elif ha_dom == "lock":
        privileged = True
        st["locked"] = raw_state == "locked"
    elif ha_dom == "alarm_control_panel":
        canonical_dom = "security_system"
        privileged = True
        caps["modes"] = ["disarmed", "armed_home", "armed_away", "armed_night"]
        st["mode"] = raw_state.lower()
    elif ha_dom == "valve":
        st["on"] = raw_state in ("open", "opening")
    elif ha_dom == "media_player":
        caps = {
            "supportsVolume": bool(features & 4) or (attrs.get("volume_level") is not None),
            "supportsMute": bool(features & 8) or (attrs.get("is_volume_muted") is not None),
            "supportsPlayback": bool(features & (1 | 16384 | 16 | 32)),
            "inputs": [sanitize_text(s, 40) for s in (attrs.get("source_list") or [])[:24]],
        }
        st["playing"] = raw_state == "playing"
        st["on"] = raw_state not in ("off", "standby", "unavailable", "unknown")
        if isinstance(attrs.get("volume_level"), (int, float)):
            st["volume"] = max(0, min(100, int(round(float(attrs["volume_level"]) * 100.0))))
        if "is_volume_muted" in attrs:
            st["muted"] = bool(attrs["is_volume_muted"])
        if attrs.get("media_title"):
            st["mediaTitle"] = sanitize_text(attrs["media_title"], 64)
        if attrs.get("source"):
            st["input"] = sanitize_text(attrs["source"], 40)
    elif ha_dom in ("script", "button", "input_button"):
        canonical_dom = "button"
        st["label"] = raw_state
    elif ha_dom in ("select", "input_select"):
        canonical_dom = "select"
        caps["modes"] = [sanitize_text(o, 40) for o in (attrs.get("options") or [])[:32]]
        st["mode"] = sanitize_text(raw_state, 40)
    elif ha_dom == "sensor":
        controllable = False
        canonical_dom = SENSOR_CLASS_TO_DOMAIN.get(device_class, "sensor")
        unit = sanitize_text(attrs.get("unit_of_measurement") or (unit_temp if canonical_dom == "temperature" else ""), 16)
        caps["unit"] = unit
        try:
            st["value"] = round(float(raw_state), 1)
        except ValueError:
            st["value"] = sanitize_text(raw_state, 48)
        st["unit"] = unit
    elif ha_dom == "binary_sensor":
        controllable = False
        st["detected"] = raw_state == "on"
        if device_class:
            caps["deviceClass"] = device_class
    else:
        controllable = False
        st["value"] = sanitize_text(raw_state, 48)

    entity = {
        "uid": f"{provider_id}:{entity_id}",
        "providerId": provider_id,
        "providerKind": "home_assistant",
        "nativeId": entity_id,
        "hmUuid": sanitize_text(attrs.get("hm_uuid") or "", 64),
        "domain": canonical_dom,
        "rawKind": ha_dom,
        "displayAs": canonical_dom,
        "name": name,
        "room": sanitize_text(area_name, 60),
        "reachable": reachable,
        "controllable": controllable,
        "readOnly": not controllable,
        "nativeHkOnly": False,
        "privileged": privileged,
        "confirmation": "confirmed",
        "pendingFields": [],
        "capabilities": caps,
        "state": st,
    }
    return entity, None, None


def build_ha_service_call(native_id: str, raw_kind: str, patch: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Map canonical UI patch into Home Assistant (domain, service, service_data)."""
    data: dict[str, Any] = {"entity_id": native_id}
    if raw_kind == "light":
        if patch.get("on") is False:
            return "light", "turn_off", data
        if "brightness" in patch:
            data["brightness_pct"] = max(0, min(100, int(round(float(patch["brightness"])))))
        if "colorTempMired" in patch:
            data["color_temp"] = int(round(float(patch["colorTempMired"])))
        if "hue" in patch and "saturation" in patch:
            data["hs_color"] = [int(round(float(patch["hue"]))), int(round(float(patch["saturation"])))]
        return "light", "turn_on", data
    if raw_kind in ("switch", "input_boolean"):
        svc = "turn_on" if patch.get("on") else "turn_off"
        return raw_kind, svc, data
    if raw_kind == "climate":
        if patch.get("on") is False or patch.get("mode") == "off":
            return "climate", "turn_off", data
        if "mode" in patch:
            data["hvac_mode"] = str(patch["mode"])
            return "climate", "set_hvac_mode", data
        if "targetTempC" in patch:
            data["temperature"] = round(float(patch["targetTempC"]), 1)
            return "climate", "set_temperature", data
        if "fanMode" in patch:
            data["fan_mode"] = str(patch["fanMode"])
            return "climate", "set_fan_mode", data
        if "swing" in patch:
            data["swing_mode"] = "on" if patch["swing"] else "off"
            return "climate", "set_swing_mode", data
        return "climate", "turn_on", data
    if raw_kind == "fan":
        if patch.get("on") is False:
            return "fan", "turn_off", data
        if "speed" in patch:
            data["percentage"] = max(0, min(100, int(round(float(patch["speed"])))))
            return "fan", "set_percentage", data
        if "swing" in patch:
            data["oscillating"] = bool(patch["swing"])
            return "fan", "oscillate", data
        if "presetMode" in patch:
            data["preset_mode"] = str(patch["presetMode"])
            return "fan", "set_preset_mode", data
        return "fan", "turn_on", data
    if raw_kind == "humidifier":
        if patch.get("on") is False:
            return "humidifier", "turn_off", data
        if "targetHumidity" in patch:
            data["humidity"] = max(0, min(100, int(round(float(patch["targetHumidity"])))))
            return "humidifier", "set_humidity", data
        return "humidifier", "turn_on", data
    if raw_kind == "cover":
        if "position" in patch:
            data["position"] = max(0, min(100, int(round(float(patch["position"])))))
            return "cover", "set_cover_position", data
        act = str(patch.get("action") or "")
        if act == "stop":
            return "cover", "stop_cover", data
        if act == "close" or patch.get("open") is False:
            return "cover", "close_cover", data
        return "cover", "open_cover", data
    if raw_kind == "lock":
        return "lock", ("lock" if patch.get("locked") else "unlock"), data
    if raw_kind == "alarm_control_panel":
        mode = str(patch.get("mode") or "disarmed")
        svc_map = {
            "disarmed": "alarm_disarm",
            "armed_home": "alarm_arm_home",
            "armed_away": "alarm_arm_away",
            "armed_night": "alarm_arm_night",
        }
        return "alarm_control_panel", svc_map.get(mode, "alarm_disarm"), data
    if raw_kind == "valve":
        return "valve", ("open_valve" if patch.get("on") else "close_valve"), data
    if raw_kind == "media_player":
        if "volume" in patch:
            data["volume_level"] = round(max(0, min(100, float(patch["volume"]))) / 100.0, 3)
            return "media_player", "volume_set", data
        if "muted" in patch:
            data["is_volume_muted"] = bool(patch["muted"])
            return "media_player", "volume_mute", data
        if "input" in patch:
            data["source"] = str(patch["input"])
            return "media_player", "select_source", data
        act = str(patch.get("action") or "")
        if act == "next":
            return "media_player", "media_next_track", data
        if act == "previous":
            return "media_player", "media_previous_track", data
        return "media_player", "media_play_pause", data
    if raw_kind == "script":
        return "script", "turn_on", data
    if raw_kind in ("button", "input_button"):
        return raw_kind, "press", data
    if raw_kind in ("select", "input_select"):
        data["option"] = str(patch.get("mode") or "")
        return raw_kind, "select_option", data
    raise HomeBridgeError("invalidPatch", f"unsupported Home Assistant domain {raw_kind}")


HA_ALERT_DEVICE_CLASSES = frozenset({"doorbell", "smoke", "moisture", "gas", "carbon_monoxide", "safety"})


def _ha_alert_for_transition(ent: dict[str, Any], prev_state: str, curr_state: str) -> dict[str, str] | None:
    """Detect live alert-worthy HA transitions (never triggers on initial bootstrap)."""
    if not prev_state or prev_state in ("unavailable", "unknown") or prev_state == curr_state:
        return None
    dom = str(ent.get("domain") or "")
    if dom == "binary_sensor" and curr_state == "on":
        dclass = str((ent.get("capabilities") or {}).get("deviceClass") or "").lower()
        if dclass in HA_ALERT_DEVICE_CLASSES:
            kind = "doorbell" if dclass == "doorbell" else "safety"
            return {"kind": kind, "deviceClass": dclass}
    if dom == "security_system" and curr_state == "triggered":
        return {"kind": "security", "deviceClass": "security"}
    return None


class HomeAssistantClient:
    """Real-time Home Assistant WebSocket + bounded REST still client."""

    def __init__(
        self,
        provider: ProviderConfig,
        token: str,
        *,
        refresh_token: str = "",
        ssid_lookup: Callable[[], str | None] = current_wifi_ssid,
    ) -> None:
        self.provider = provider
        self._token = token
        self._refresh_token = refresh_token
        self._ssid_lookup = ssid_lookup
        self._ws: StdlibWebSocket | None = None
        self._loop_active = False
        self._msg_id = 1
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._area_by_entity: dict[str, str] = {}
        self._unit_temp = "°C"
        self.active_url = provider.url
        self.using_local = False

    def _next_id(self) -> int:
        with self._lock:
            mid = self._msg_id
            self._msg_id += 1
            return mid

    def _resolve_base_url(self) -> tuple[str, bool]:
        if should_use_local_url(self.provider, self._ssid_lookup):
            return self.provider.local_url, True
        return self.provider.url, False

    def _ensure_access_token(self, base_url: str, *, force_refresh: bool = False) -> str:
        if self._refresh_token and (force_refresh or not self._token):
            self._token = refresh_oauth_access_token(
                base_url,
                self._refresh_token,
                allow_plaintext=self.provider.allow_plaintext,
            )
        if not self._token:
            raise HomeBridgeError("authError", "missing Home Assistant credential")
        return self._token

    def connect_and_bootstrap(self) -> dict[str, Any]:
        candidate_url, is_local = self._resolve_base_url()
        urls_to_try = [(candidate_url, is_local)]
        if is_local:
            urls_to_try.append((self.provider.url, False))

        last_err: Exception | None = None
        ws: StdlibWebSocket | None = None
        chosen_url = self.provider.url
        chosen_local = False
        for base_url, local_flag in urls_to_try:
            ws_url = base_url.rstrip("/") + "/api/websocket"
            try:
                ws = StdlibWebSocket(ws_url, allow_plaintext=self.provider.allow_plaintext, timeout=WS_OPEN_TIMEOUT)
                chosen_url = base_url
                chosen_local = local_flag
                break
            except HomeBridgeError as exc:
                last_err = exc
                if not local_flag:
                    raise
        if ws is None:
            raise HomeBridgeError("connectionError", str(last_err or "unable to reach Home Assistant"))

        self._ws = ws
        self.active_url = chosen_url
        self.using_local = chosen_local

        hello = ws.recv_json(timeout=10.0)
        if not hello or hello.get("type") != "auth_required":
            ws.close()
            raise HomeBridgeError("protocolError", "unexpected Home Assistant greeting")

        token = self._ensure_access_token(chosen_url)
        ws.send_json({"type": "auth", "access_token": token})
        auth_resp = ws.recv_json(timeout=10.0)
        if auth_resp and auth_resp.get("type") == "auth_invalid" and self._refresh_token:
            ws.close()
            token = self._ensure_access_token(chosen_url, force_refresh=True)
            ws = StdlibWebSocket(chosen_url.rstrip("/") + "/api/websocket", allow_plaintext=self.provider.allow_plaintext)
            self._ws = ws
            ws.recv_json(timeout=10.0)
            ws.send_json({"type": "auth", "access_token": token})
            auth_resp = ws.recv_json(timeout=10.0)
        if not auth_resp or auth_resp.get("type") != "auth_ok":
            ws.close()
            raise HomeBridgeError("authError", "Home Assistant rejected token")

        def rpc_sync(msg_type: str, extra: dict[str, Any] | None = None) -> Any:
            mid = self._next_id()
            req = {"id": mid, "type": msg_type}
            if extra:
                req.update(extra)
            ws.send_json(req)
            while True:
                msg = ws.recv_json(timeout=15.0)
                if msg is None:
                    raise HomeBridgeError("connectionError", "WebSocket closed during bootstrap")
                if msg.get("id") == mid:
                    if not msg.get("success", True):
                        return None
                    return msg.get("result")

        cfg_res = rpc_sync("get_config") or {}
        if isinstance(cfg_res, dict):
            unit_sys = cfg_res.get("unit_system") or {}
            if isinstance(unit_sys, dict) and unit_sys.get("temperature"):
                self._unit_temp = sanitize_text(unit_sys["temperature"], 8)

        areas = rpc_sync("config/area_registry/list") or []
        devices = rpc_sync("config/device_registry/list") or []
        ent_reg = rpc_sync("config/entity_registry/list") or []

        area_names = {
            str(a.get("area_id")): sanitize_text(a.get("name") or "", 60)
            for a in areas
            if isinstance(a, dict) and a.get("area_id")
        }
        device_area = {
            str(d.get("id")): str(d.get("area_id") or "")
            for d in devices
            if isinstance(d, dict) and d.get("id")
        }
        area_by_entity: dict[str, str] = {}
        for er in ent_reg:
            if not isinstance(er, dict) or not er.get("entity_id"):
                continue
            aid = str(er.get("area_id") or "") or device_area.get(str(er.get("device_id") or ""), "")
            if aid and aid in area_names:
                area_by_entity[str(er["entity_id"])] = area_names[aid]
        self._area_by_entity = area_by_entity

        raw_states = rpc_sync("get_states") or []
        entities: list[dict[str, Any]] = []
        scenes: list[dict[str, Any]] = []
        cameras: list[dict[str, Any]] = []
        for s in raw_states:
            if not isinstance(s, dict):
                continue
            eid = str(s.get("entity_id") or "")
            ent, sc, cam = project_ha_entity(
                self.provider.id,
                s,
                area_name=area_by_entity.get(eid, ""),
                unit_temp=self._unit_temp,
            )
            if ent:
                entities.append(ent)
            elif sc:
                scenes.append(sc)
            elif cam:
                cameras.append(cam)

        # Subscribe to live state_changed stream
        rpc_sync("subscribe_events", {"event_type": "state_changed"})
        return {
            "entities": entities,
            "scenes": scenes,
            "cameras": cameras,
            "rooms": sorted(set(area_names.values()), key=str.lower),
            "presence": None,
        }

    def run_event_loop(
        self,
        stop_event: threading.Event,
        on_entity_changed: Callable[[dict[str, Any]], None],
        *,
        on_camera_changed: Callable[[dict[str, Any]], None] | None = None,
        on_alert: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    ) -> None:
        ws = self._ws
        if ws is None:
            return
        self._loop_active = True
        last_ping = time.monotonic()
        try:
            while not stop_event.is_set():
                if not ws.has_readable(0.25):
                    if stop_event.is_set():
                        break
                    if time.monotonic() - last_ping >= 25.0:
                        try:
                            ws.send_ping()
                        except (OSError, HomeBridgeError):
                            break
                        last_ping = time.monotonic()
                    continue
                try:
                    msg = ws.recv_json(timeout=15.0)
                except (OSError, EOFError, ValueError, HomeBridgeError):
                    if stop_event.is_set():
                        break
                    raise
                if msg is None:
                    break
                mtype = msg.get("type")
                if mtype == "result":
                    mid = msg.get("id")
                    with self._lock:
                        waiter = self._pending.pop(mid, None)
                    if waiter is not None:
                        ev, box = waiter
                        box.update(msg)
                        ev.set()
                elif mtype == "event":
                    ev_data = (msg.get("event") or {}).get("data") or {}
                    new_state = ev_data.get("new_state")
                    old_state = ev_data.get("old_state")
                    if isinstance(new_state, dict):
                        eid = str(new_state.get("entity_id") or "")
                        ent, _sc, cam = project_ha_entity(
                            self.provider.id,
                            new_state,
                            area_name=self._area_by_entity.get(eid, ""),
                            unit_temp=self._unit_temp,
                        )
                        if ent:
                            on_entity_changed(ent)
                            if on_alert is not None:
                                prev_state = str(old_state.get("state") or "").lower() if isinstance(old_state, dict) else ""
                                curr_state = str(new_state.get("state") or "").lower()
                                alert_meta = _ha_alert_for_transition(ent, prev_state, curr_state)
                                if alert_meta is not None:
                                    on_alert(ent, alert_meta)
                        elif cam and on_camera_changed is not None:
                            on_camera_changed(cam)
        finally:
            self._loop_active = False

    def call_service(self, domain: str, service: str, service_data: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            raise HomeBridgeError("connectionError", "Home Assistant is not connected")
        mid = self._next_id()
        req = {
            "id": mid,
            "type": "call_service",
            "domain": domain,
            "service": service,
            "service_data": service_data,
        }
        if not self._loop_active:
            ws.send_json(req)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                rem = max(0.1, deadline - time.monotonic())
                msg = ws.recv_json(timeout=rem)
                if msg is None:
                    raise HomeBridgeError("connectionError", "WebSocket closed during service call")
                if msg.get("id") == mid:
                    if not msg.get("success", False):
                        err = msg.get("error") or {}
                        raise HomeBridgeError("backendError", sanitize_text(err.get("message") or "service call failed", 120))
                    return
            raise HomeBridgeError("timeout", "Home Assistant service call timed out")
        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._lock:
            self._pending[mid] = (ev, box)
        try:
            ws.send_json(req)
            if not ev.wait(10.0):
                raise HomeBridgeError("timeout", "Home Assistant service call timed out")
            if not box.get("success", False):
                err = box.get("error") or {}
                raise HomeBridgeError("backendError", sanitize_text(err.get("message") or "service call failed", 120))
        finally:
            with self._lock:
                self._pending.pop(mid, None)

    def set_entity(self, native_id: str, raw_kind: str, patch: dict[str, Any]) -> None:
        domain, service, sdata = build_ha_service_call(native_id, raw_kind, patch)
        self.call_service(domain, service, sdata)

    def activate_scene(self, scene_id: str) -> None:
        self.call_service("scene", "turn_on", {"entity_id": scene_id})

    def fetch_camera_still(self, entity_id: str, picture_path: str) -> Path:
        """Fetch one bounded JPEG/PNG still into private runtime tmpfs (panel-open only)."""
        if not HA_ENTITY_RE.match(entity_id) or not HA_PICTURE_RE.match(picture_path):
            raise HomeBridgeError("invalidUrl", "invalid Home Assistant camera proxy path")
        conn, _origin = _open_http_conn(
            self.active_url,
            allow_plaintext=self.provider.allow_plaintext,
            timeout=HTTP_TIMEOUT,
        )
        try:
            conn.request("GET", picture_path, headers={"User-Agent": "omarchy-home/0.1"})
            resp = conn.getresponse()
            if resp.status != 200:
                raise HomeBridgeError("connectionError", f"camera still HTTP {resp.status}")
            data = resp.read(MAX_SNAPSHOT_BYTES + 1)
            if len(data) > MAX_SNAPSHOT_BYTES:
                raise HomeBridgeError("responseTooLarge", "camera still exceeded 4 MiB limit")
        finally:
            conn.close()
        if not (data.startswith(JPEG_MAGIC) or data.startswith(PNG_MAGIC)):
            raise HomeBridgeError("protocolError", "camera still is not JPEG or PNG")
        ext = "jpg" if data.startswith(JPEG_MAGIC) else "png"
        digest = hashlib.sha256(f"{self.provider.id}:{entity_id}".encode("utf-8")).hexdigest()[:16]
        out_path = runtime_dir() / f"still-{digest}.{ext}"
        write_private_bytes(out_path, data, private_parent=True)
        return out_path

    def close(self) -> None:
        ws = self._ws
        self._ws = None
        if ws is not None:
            ws.close()
