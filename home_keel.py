#!/usr/bin/env python3
"""Keel Display API adapter (`role = "display"`, ADR-056 pinned LAN TLS + SSE /v1/events).

Standard library only (Python 3.11+).
INVARIANT: Non-loopback Keel connections require HTTPS; when `tls_pin_sha256` is configured,
the server's leaf DER certificate SHA-256 is verified in constant time BEFORE any HTTP byte
(including the Bearer token) is transmitted.
INVARIANT: Outgoing `POST /v1/entities/{id}/set` patches are keyed strictly on Keel's raw
`kind` (never display_as).
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import socket
import ssl
import threading
from typing import Any, Callable
from urllib.parse import quote, urlparse

from home_protocol import (
    MAX_JSON_BYTES,
    HomeBridgeError,
    ProviderConfig,
    is_loopback_host,
    normalize_tls_pin_sha256,
    sanitize_text,
    validate_resolved_ip,
)

HTTP_TIMEOUT = 8.0
MAP_TIMEOUT = 12.0
SSE_READ_TIMEOUT = 45.0
MAX_SSE_LINE_BYTES = 64 * 1024
MAX_SSE_EVENT_BYTES = 256 * 1024

KEEL_KIND_TO_DOMAIN: dict[str, str] = {
    "light": "light",
    "switch": "switch",
    "outlet": "outlet",
    "thermostat": "climate",
    "heater_cooler": "climate",
    "lock": "lock",
    "fan": "fan",
    "air_purifier": "fan",
    "humidifier_dehumidifier": "humidifier",
    "window_covering": "cover",
    "garage_door": "garage_door",
    "security_system": "security_system",
    "valve": "valve",
    "irrigation_system": "valve",
    "television": "media_player",
    "mode_selector": "select",
    "doorbell": "button",
    "stateless_switch": "button",
    "temperature_sensor": "temperature",
    "humidity_sensor": "humidity",
    "light_sensor": "illuminance",
    "air_quality_sensor": "air_quality",
    "co2_sensor": "co2",
    "battery_sensor": "sensor",
    "contact_sensor": "binary_sensor",
    "motion_sensor": "binary_sensor",
    "occupancy_sensor": "binary_sensor",
    "leak_sensor": "binary_sensor",
    "smoke_sensor": "binary_sensor",
    "co_sensor": "binary_sensor",
    "sensor": "sensor",
}


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection enforcing ADR-056 exact leaf-certificate SHA-256 pinning."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        expected_pin_sha256: str = "",
        timeout: float = HTTP_TIMEOUT,
    ) -> None:
        self._expected_pin = normalize_tls_pin_sha256(expected_pin_sha256) if expected_pin_sha256 else ""
        if self._expected_pin:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            # Verification happens immediately after handshake via exact leaf DER SHA-256 pin.
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        else:
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        super().__init__(host, port=port, timeout=timeout, context=ctx)

    def connect(self) -> None:
        infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not infos:
            raise HomeBridgeError("connectionError", f"could not resolve {self.host}")
        last_err: Exception | None = None
        raw_sock: socket.socket | None = None
        for family, socktype, proto, _canon, sockaddr in infos:
            validate_resolved_ip(sockaddr[0], require_loopback=False)
            try:
                raw_sock = socket.socket(family, socktype, proto)
                raw_sock.settimeout(self.timeout)
                raw_sock.connect(sockaddr)
                break
            except OSError as exc:
                last_err = exc
                if raw_sock is not None:
                    raw_sock.close()
                    raw_sock = None
        if raw_sock is None:
            raise HomeBridgeError("connectionError", str(last_err or "connect failed"))
        try:
            sni = None if self._expected_pin else self.host
            tls_sock = self._context.wrap_socket(raw_sock, server_hostname=sni)
        except Exception as exc:
            raw_sock.close()
            raise HomeBridgeError("tlsError", str(exc)) from exc
        if self._expected_pin:
            der = tls_sock.getpeercert(binary_form=True)
            if not der:
                tls_sock.close()
                raise HomeBridgeError("tlsPinMismatch", "server presented no leaf certificate")
            actual = hashlib.sha256(der).hexdigest().lower()
            if not hmac.compare_digest(actual, self._expected_pin):
                tls_sock.close()
                raise HomeBridgeError("tlsPinMismatch", "Keel TLS leaf certificate SHA-256 pin mismatch")
        self.sock = tls_sock


class LoopbackHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection restricted strictly to resolved loopback IPs."""

    def connect(self) -> None:
        infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not infos:
            raise HomeBridgeError("connectionError", f"could not resolve {self.host}")
        raw_sock: socket.socket | None = None
        last_err: Exception | None = None
        for family, socktype, proto, _canon, sockaddr in infos:
            validate_resolved_ip(sockaddr[0], require_loopback=True)
            try:
                raw_sock = socket.socket(family, socktype, proto)
                raw_sock.settimeout(self.timeout)
                raw_sock.connect(sockaddr)
                break
            except OSError as exc:
                last_err = exc
                if raw_sock is not None:
                    raw_sock.close()
                    raw_sock = None
        if raw_sock is None:
            raise HomeBridgeError("connectionError", str(last_err or "connect failed"))
        self.sock = raw_sock


def _normalize_keel_capabilities(raw_caps: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw_caps, dict):
        return {}
    key_map = {
        "supports_brightness": "supportsBrightness",
        "supports_color": "supportsColor",
        "supports_color_temp": "supportsColorTemp",
        "min_mired": "minMired",
        "max_mired": "maxMired",
        "adaptive_lighting": "adaptiveLighting",
        "has_in_use": "hasInUse",
        "min_c": "minC",
        "max_c": "maxC",
        "temp_step": "tempStep",
        "hvac_modes": "hvacModes",
        "supports_swing": "supportsSwing",
        "supports_fan_speed": "supportsFanSpeed",
        "fan_modes": "fanModes",
        "power_model": "powerModel",
        "supports_speed": "supportsSpeed",
        "speed_levels": "speedLevels",
        "supports_direction": "supportsDirection",
        "preset_modes": "presetModes",
        "supports_position": "supportsPosition",
        "supports_stop": "supportsStop",
        "device_class": "deviceClass",
        "valve_type": "valveType",
        "default_duration_seconds": "defaultDurationSeconds",
        "max_duration_seconds": "maxDurationSeconds",
        "zones": "zones",
        "inputs": "inputs",
        "supports_volume": "supportsVolume",
        "supports_remote_key": "supportsRemoteKey",
        "modes": "modes",
        "buttons": "buttons",
        "press_types": "pressTypes",
        "min_humidity": "minHumidity",
        "max_humidity": "maxHumidity",
        "unit": "unit",
        "child_lock": "childLock",
    }
    out: dict[str, Any] = {}
    for src, dst in key_map.items():
        if src in raw_caps and raw_caps[src] is not None:
            out[dst] = raw_caps[src]
    if out.get("unit") == "celsius":
        out["unit"] = "°C"
    return out


def _normalize_keel_state(raw_kind: str, raw_state: dict[str, Any] | None) -> dict[str, Any]:
    st = raw_state if isinstance(raw_state, dict) else {}
    out: dict[str, Any] = {}
    if raw_kind in ("light", "switch", "outlet"):
        out["on"] = bool(st.get("on", False))
        if "brightness" in st and st["brightness"] is not None:
            out["brightness"] = int(round(float(st["brightness"])))
        if "hue" in st and st["hue"] is not None:
            out["hue"] = int(round(float(st["hue"])))
        if "saturation" in st and st["saturation"] is not None:
            out["saturation"] = int(round(float(st["saturation"])))
        if "color_temp_mired" in st and st["color_temp_mired"] is not None:
            out["colorTempMired"] = int(round(float(st["color_temp_mired"])))
        elif "color_temp" in st and st["color_temp"] is not None:
            out["colorTempMired"] = int(round(float(st["color_temp"])))
        if "in_use" in st:
            out["inUse"] = bool(st["in_use"])
    elif raw_kind in ("heater_cooler", "thermostat"):
        mode = str(st.get("mode") or "off").lower()
        active = bool(st.get("active", mode != "off")) if raw_kind == "heater_cooler" else (mode != "off")
        out["on"] = active
        out["mode"] = mode
        if "current_temp_c" in st and st["current_temp_c"] is not None:
            out["currentTempC"] = round(float(st["current_temp_c"]), 1)
        if "target_temp_c" in st and st["target_temp_c"] is not None:
            out["targetTempC"] = round(float(st["target_temp_c"]), 1)
        if "swing" in st:
            out["swing"] = bool(st["swing"])
        if "fan_speed" in st and st["fan_speed"] is not None:
            out["fanSpeed"] = int(round(float(st["fan_speed"])))
        if "fan_mode" in st and st["fan_mode"] is not None:
            out["fanMode"] = sanitize_text(st["fan_mode"], 32)
    elif raw_kind in ("fan", "air_purifier"):
        out["on"] = bool(st.get("active", st.get("on", False)))
        if "speed" in st and st["speed"] is not None:
            out["speed"] = int(round(float(st["speed"])))
        if "swing" in st:
            out["swing"] = bool(st["swing"])
        if "mode" in st and st["mode"] is not None:
            out["presetMode"] = sanitize_text(st["mode"], 32)
    elif raw_kind == "humidifier_dehumidifier":
        out["on"] = bool(st.get("active", st.get("on", False)))
        if "target_humidity" in st and st["target_humidity"] is not None:
            out["targetHumidity"] = int(round(float(st["target_humidity"])))
        if "current_humidity" in st and st["current_humidity"] is not None:
            out["currentHumidity"] = int(round(float(st["current_humidity"])))
    elif raw_kind == "window_covering":
        pos = st.get("current_position", st.get("position", st.get("target_position", 0)))
        pos_int = max(0, min(100, int(round(float(pos))))) if pos is not None else 0
        out["position"] = pos_int
        out["open"] = pos_int > 0
    elif raw_kind == "garage_door":
        cur = str(st.get("current_door_state", st.get("door_state", "closed"))).lower()
        out["doorState"] = cur
        out["open"] = cur in ("open", "opening")
    elif raw_kind == "lock":
        out["locked"] = bool(st.get("locked", str(st.get("state", "")).lower() == "locked"))
    elif raw_kind == "security_system":
        out["mode"] = sanitize_text(st.get("current_state", st.get("target_state", "disarmed")), 32)
    elif raw_kind in ("valve", "irrigation_system"):
        out["on"] = bool(st.get("active", st.get("in_use", st.get("on", False))))
        if "remaining_duration" in st and st["remaining_duration"] is not None:
            out["remainingDuration"] = max(0, int(round(float(st["remaining_duration"]))))
    elif raw_kind == "television":
        out["on"] = bool(st.get("active", st.get("on", False)))
        out["playing"] = out["on"]
        if "input" in st and st["input"] is not None:
            out["input"] = sanitize_text(st["input"], 48)
        if "volume" in st and st["volume"] is not None:
            out["volume"] = max(0, min(100, int(round(float(st["volume"])))))
        if "muted" in st:
            out["muted"] = bool(st["muted"])
    elif raw_kind == "mode_selector":
        out["mode"] = sanitize_text(st.get("mode", ""), 48)
    else:
        # Sensor / binary sensor
        for field_name, unit in (
            ("temperature_c", "°C"),
            ("humidity", "%"),
            ("co2_ppm", "ppm"),
            ("pm25", "µg/m³"),
            ("lux", "lx"),
            ("battery", "%"),
            ("value", ""),
        ):
            if field_name in st and st[field_name] is not None:
                out["value"] = round(float(st[field_name]), 1) if isinstance(st[field_name], (int, float)) else st[field_name]
                if unit:
                    out["unit"] = unit
                break
        for bool_field in ("detected", "open", "occupied", "motion", "contact", "leak", "smoke"):
            if bool_field in st:
                out["detected"] = bool(st[bool_field])
                break
    return out


def project_keel_entity(provider_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    native_id = str(raw.get("id") or "")
    raw_kind = str(raw.get("kind") or "sensor").lower()
    domain = KEEL_KIND_TO_DOMAIN.get(raw_kind, "sensor")
    bridged = bool(raw.get("bridged_by_keel", True))
    controllable = raw.get("controllable")
    if controllable is None:
        controllable = bridged and domain not in (
            "temperature",
            "humidity",
            "illuminance",
            "air_quality",
            "co2",
            "sensor",
            "binary_sensor",
        )
    read_only = bool(raw.get("read_only", not controllable))
    return {
        "uid": f"{provider_id}:{native_id}",
        "providerId": provider_id,
        "providerKind": "keel",
        "nativeId": native_id,
        "hmUuid": sanitize_text(raw.get("hm_uuid") or "", 64),
        "domain": domain,
        "rawKind": raw_kind,
        "displayAs": sanitize_text(raw.get("display_as") or domain, 32),
        "name": sanitize_text(raw.get("name") or native_id, 80),
        "room": sanitize_text(raw.get("room") or "", 60),
        "reachable": bool(raw.get("reachable", True)),
        "controllable": bool(controllable),
        "readOnly": read_only,
        "nativeHkOnly": (not bridged) or native_id.startswith("hk:"),
        "privileged": bool(raw.get("privileged", domain in ("lock", "garage_door", "security_system"))),
        "confirmation": sanitize_text(raw.get("confirmation") or "confirmed", 24),
        "pendingFields": [sanitize_text(f, 32) for f in (raw.get("pending_fields") or []) if f],
        "capabilities": _normalize_keel_capabilities(raw.get("capabilities")),
        "state": _normalize_keel_state(raw_kind, raw.get("state")),
    }


def build_keel_write_patch(raw_kind: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Translate canonical UI patch into Keel `/v1/entities/{id}/set` patch keyed on raw_kind."""
    out: dict[str, Any] = {}
    if raw_kind in ("light", "switch", "outlet"):
        if "on" in patch:
            out["on"] = bool(patch["on"])
        if raw_kind == "light":
            if "brightness" in patch:
                out["brightness"] = max(0, min(100, int(round(float(patch["brightness"])))))
            if "colorTempMired" in patch:
                out["color_temp_mired"] = int(round(float(patch["colorTempMired"])))
            if "hue" in patch:
                out["hue"] = max(0, min(360, int(round(float(patch["hue"])))))
            if "saturation" in patch:
                out["saturation"] = max(0, min(100, int(round(float(patch["saturation"])))))
    elif raw_kind == "heater_cooler":
        if "on" in patch:
            out["active"] = bool(patch["on"])
        if "mode" in patch:
            mode = str(patch["mode"]).lower()
            if mode == "off":
                out["active"] = False
            else:
                out["active"] = True
                out["mode"] = mode
        if "targetTempC" in patch:
            out["target_temp_c"] = round(float(patch["targetTempC"]), 1)
        if "swing" in patch:
            out["swing"] = bool(patch["swing"])
        if "fanSpeed" in patch:
            out["fan_speed"] = max(0, min(100, int(round(float(patch["fanSpeed"])))))
        if "fanMode" in patch:
            out["fan_mode"] = str(patch["fanMode"])
    elif raw_kind == "thermostat":
        if "on" in patch and not patch["on"]:
            out["mode"] = "off"
        elif "mode" in patch:
            out["mode"] = str(patch["mode"]).lower()
        if "targetTempC" in patch:
            out["target_temp_c"] = round(float(patch["targetTempC"]), 1)
    elif raw_kind in ("fan", "air_purifier"):
        if "on" in patch:
            out["active"] = bool(patch["on"])
        if "speed" in patch:
            out["speed"] = max(0, min(100, int(round(float(patch["speed"])))))
        if "swing" in patch:
            out["swing"] = bool(patch["swing"])
        if "presetMode" in patch:
            out["mode"] = str(patch["presetMode"])
    elif raw_kind == "humidifier_dehumidifier":
        if "on" in patch:
            out["active"] = bool(patch["on"])
        if "targetHumidity" in patch:
            out["target_humidity"] = max(0, min(100, int(round(float(patch["targetHumidity"])))))
    elif raw_kind == "window_covering":
        if "position" in patch:
            out["target_position"] = max(0, min(100, int(round(float(patch["position"])))))
        elif patch.get("action") == "open":
            out["target_position"] = 100
        elif patch.get("action") == "close":
            out["target_position"] = 0
    elif raw_kind == "garage_door":
        if patch.get("action") == "open" or patch.get("open") is True:
            out["target_door_state"] = "open"
        elif patch.get("action") == "close" or patch.get("open") is False:
            out["target_door_state"] = "closed"
    elif raw_kind == "lock":
        if "locked" in patch:
            out["locked"] = bool(patch["locked"])
    elif raw_kind == "security_system":
        if "mode" in patch:
            out["target_state"] = str(patch["mode"])
    elif raw_kind in ("valve", "irrigation_system"):
        if "on" in patch:
            out["active"] = bool(patch["on"])
        if "duration" in patch:
            out["set_duration"] = max(60, int(patch["duration"]))
    elif raw_kind == "television":
        if "on" in patch:
            out["active"] = bool(patch["on"])
        if "input" in patch:
            out["input"] = str(patch["input"])
        if "volume" in patch:
            out["volume"] = max(0, min(100, int(round(float(patch["volume"])))))
    elif raw_kind == "mode_selector":
        if "mode" in patch:
            out["mode"] = str(patch["mode"])
    if not out:
        raise HomeBridgeError("invalidPatch", f"unsupported patch for Keel kind {raw_kind}")
    return out


class KeelClient:
    """HTTP + SSE client for one Keel daemon using `role = "display"` credentials."""

    def __init__(self, provider: ProviderConfig, token: str) -> None:
        self.provider = provider
        self._token = token
        parsed = urlparse(provider.url)
        self._scheme = parsed.scheme.lower()
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        if self._scheme == "http" and not is_loopback_host(self._host):
            raise HomeBridgeError("plaintextForbidden", "Keel cleartext http:// is loopback-only")

    def _open_conn(self, timeout: float = HTTP_TIMEOUT) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return PinnedHTTPSConnection(
                self._host,
                port=self._port,
                expected_pin_sha256=self.provider.tls_pin_sha256,
                timeout=timeout,
            )
        return LoopbackHTTPConnection(self._host, port=self._port, timeout=timeout)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {
            "Accept": "application/json",
            "User-Agent": "omarchy-home/0.1",
        }
        if self._token:
            hdrs["Authorization"] = f"Bearer {self._token}"
        if extra:
            hdrs.update(extra)
        return hdrs

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float = HTTP_TIMEOUT,
    ) -> tuple[int, dict[str, Any]]:
        conn = self._open_conn(timeout=timeout)
        try:
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
            hdrs = self._headers({"Content-Type": "application/json"} if payload is not None else None)
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read(MAX_JSON_BYTES + 1)
            if len(raw) > MAX_JSON_BYTES:
                raise HomeBridgeError("responseTooLarge", "Keel response exceeded byte limit")
            status = resp.status
        except HomeBridgeError:
            raise
        except ssl.SSLError as exc:
            raise HomeBridgeError("tlsError", str(exc)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise HomeBridgeError("connectionError", str(exc)) from exc
        finally:
            conn.close()

        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HomeBridgeError("protocolError", "invalid JSON from Keel") from exc

        if status == 401:
            raise HomeBridgeError("authError", "Keel rejected display Bearer token")
        if status == 403:
            raise HomeBridgeError("privilegedDenied", data.get("error") or "denied by Keel policy")
        if status == 422 and data.get("code") == "native_hk_only":
            raise HomeBridgeError("nativeHkOnly", data.get("error") or "native Apple Home only")
        if status >= 400:
            raise HomeBridgeError(
                sanitize_text(data.get("code") or "backendError", 40),
                sanitize_text(data.get("error") or f"HTTP {status}", 120),
            )
        return status, data if isinstance(data, dict) else {}

    def fetch_map(self) -> dict[str, Any]:
        _status, data = self._request_json("GET", "/v1/map?include=capabilities", timeout=MAP_TIMEOUT)
        entities = [project_keel_entity(self.provider.id, e) for e in (data.get("entities") or []) if isinstance(e, dict)]

        scenes: list[dict[str, Any]] = []
        raw_scenes = data.get("scene_details") or []
        if raw_scenes:
            for sc in raw_scenes:
                if not isinstance(sc, dict):
                    continue
                hm_uuid = sanitize_text(sc.get("hm_uuid") or "", 64)
                name = sanitize_text(sc.get("name") or "", 80)
                if not name:
                    continue
                scenes.append(
                    {
                        "uid": f"{self.provider.id}:{hm_uuid or name}",
                        "providerId": self.provider.id,
                        "nativeId": hm_uuid or name,
                        "hmUuid": hm_uuid,
                        "name": name,
                        "executability": sanitize_text(sc.get("executability") or "full", 24),
                        "executableTargetCount": int(sc.get("executable_target_count") or 0),
                        "unmanagedTargetCount": int(sc.get("unmanaged_target_count") or 0),
                        "hasPrivilegedTargets": bool(sc.get("has_privileged_targets", False)),
                    }
                )
        else:
            for name in data.get("scenes") or []:
                clean = sanitize_text(name, 80)
                if clean:
                    scenes.append(
                        {
                            "uid": f"{self.provider.id}:{clean}",
                            "providerId": self.provider.id,
                            "nativeId": clean,
                            "hmUuid": "",
                            "name": clean,
                            "executability": "full",
                            "executableTargetCount": 0,
                            "unmanagedTargetCount": 0,
                            "hasPrivilegedTargets": False,
                        }
                    )

        cameras: list[dict[str, Any]] = []
        for cam in data.get("cameras") or []:
            if not isinstance(cam, dict):
                continue
            cid = sanitize_text(cam.get("id") or cam.get("hm_uuid") or "", 64)
            cname = sanitize_text(cam.get("name") or cid, 80)
            if not cname:
                continue
            cameras.append(
                {
                    "uid": f"{self.provider.id}:{cid}",
                    "providerId": self.provider.id,
                    "cameraSource": "keel",
                    "nativeId": cid,
                    "hmUuid": sanitize_text(cam.get("hm_uuid") or "", 64),
                    "name": cname,
                    "room": sanitize_text(cam.get("room") or "", 60),
                    "reachable": bool(cam.get("reachable", True)),
                }
            )

        presence = None
        if isinstance(data.get("presence"), dict):
            p = data["presence"]
            presence = {
                "providerId": self.provider.id,
                "anyResidentHome": bool(p.get("any_resident_home", False)),
                "residentsHomeCount": int(p.get("residents_home_count", 0)),
                "guestsPresent": bool(p.get("guests_present", False)),
                "guestModeActive": bool(p.get("guest_mode_active", False)),
                "canToggleGuestMode": True,
            }

        rooms = [sanitize_text(r, 60) for r in (data.get("rooms") or []) if r]
        return {
            "homeName": sanitize_text(data.get("home_name") or self.provider.name, 80),
            "mapRevision": data.get("map_revision"),
            "shadowOnly": bool(data.get("shadow_only", False)),
            "entities": entities,
            "scenes": scenes,
            "cameras": cameras,
            "rooms": rooms,
            "presence": presence,
        }

    def set_entity(self, native_id: str, raw_kind: str, patch: dict[str, Any]) -> dict[str, Any]:
        keel_patch = build_keel_write_patch(raw_kind, patch)
        path = f"/v1/entities/{quote(native_id, safe='')}/set"
        _status, data = self._request_json("POST", path, body={"patch": keel_patch, "wait_ms": 600})
        if isinstance(data.get("entity"), dict):
            ent = project_keel_entity(self.provider.id, data["entity"])
            if data.get("confirmation"):
                ent["confirmation"] = sanitize_text(data["confirmation"], 24)
            return ent
        return {}

    def trigger_entity(self, native_id: str, button: int = 1, press: str = "single") -> None:
        path = f"/v1/entities/{quote(native_id, safe='')}/trigger"
        self._request_json("POST", path, body={"button": int(button), "press": str(press)})

    def activate_scene(self, scene_ref: str) -> dict[str, Any]:
        path = f"/v1/scenes/{quote(scene_ref, safe='')}/activate"
        _status, data = self._request_json("POST", path, body={})
        return data

    def set_guest_mode(self, active: bool, ttl_minutes: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"active": bool(active)}
        if ttl_minutes is not None:
            body["ttl_minutes"] = max(1, min(1440, int(ttl_minutes)))
        _status, data = self._request_json("POST", "/v1/presence/guest-mode", body=body)
        return data

    def stream_events(
        self,
        stop_event: threading.Event,
        on_event: Callable[[str, dict[str, Any]], None],
        *,
        last_event_id: str = "",
    ) -> str:
        """Consume `GET /v1/events?topics=entities,presence,map` until closed or stop_event."""
        conn = self._open_conn(timeout=SSE_READ_TIMEOUT)
        cursor = last_event_id
        try:
            extra = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
            if cursor:
                extra["Last-Event-ID"] = cursor
            conn.request("GET", "/v1/events?topics=entities,presence,map", headers=self._headers(extra))
            resp = conn.getresponse()
            if resp.status == 401:
                raise HomeBridgeError("authError", "Keel SSE rejected display Bearer token")
            if resp.status != 200:
                raise HomeBridgeError("connectionError", f"Keel SSE HTTP {resp.status}")

            event_name = ""
            data_chunks: list[str] = []
            data_bytes = 0
            while not stop_event.is_set():
                raw_line = resp.fp.readline(MAX_SSE_LINE_BYTES + 1)
                if not raw_line:
                    break
                if len(raw_line) > MAX_SSE_LINE_BYTES:
                    raise HomeBridgeError("protocolError", "Keel SSE line exceeded limit")
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    if data_chunks:
                        payload_str = "\n".join(data_chunks)
                        data_chunks.clear()
                        data_bytes = 0
                        try:
                            payload = json.loads(payload_str)
                        except json.JSONDecodeError:
                            event_name = ""
                            continue
                        if isinstance(payload, dict):
                            if event_name == "hello" and payload.get("cursor"):
                                cursor = str(payload["cursor"])
                            on_event(event_name or "message", payload)
                    event_name = ""
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("id:"):
                    cursor = line[3:].strip()
                elif line.startswith("data:"):
                    chunk = line[5:].lstrip(" ")
                    data_bytes += len(chunk.encode("utf-8"))
                    if data_bytes > MAX_SSE_EVENT_BYTES:
                        raise HomeBridgeError("protocolError", "Keel SSE event exceeded byte limit")
                    data_chunks.append(chunk)
        except socket.timeout as exc:
            if not stop_event.is_set():
                raise HomeBridgeError("connectionError", "Keel SSE stream timed out") from exc
        except HomeBridgeError:
            raise
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            if not stop_event.is_set():
                raise HomeBridgeError("connectionError", str(exc)) from exc
        finally:
            conn.close()
        return cursor
