#!/usr/bin/env python3
"""Agent-first CLI for omarchy-home (Keel + Home Assistant + Demo).

Standard library only (Python 3.11+).
INVARIANT: Never accept tokens via CLI arguments, and never write secrets to
config files, stdout, stderr, or audit entries.
INVARIANT: Privileged physical targets (locks, garage doors, security systems,
and privileged scenes) require explicit `--yes` and record pre-dispatch
`home_audit.record_intent(..., source="cli")` before executing.
"""

from __future__ import annotations

import argparse
import functools
import getpass
import json
import re
import shutil
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NoReturn, TextIO
from urllib.parse import urlparse

import home_audit
from home_ha import HomeAssistantClient
from home_keel import KeelClient
from home_protocol import (
    CONFIG_SCHEMA_VERSION,
    PRIVILEGED_DOMAINS,
    CompositeRegistry,
    DemoAdapter,
    HomeBridgeError,
    KeyringStore,
    ProviderConfig,
    default_audit_path,
    default_config_path,
    is_tailscale_host,
    load_config,
    sanitize_text,
    save_config,
    tailscale_status,
)

CLI_PROG = "omarchy-home"
OPTIONAL_BINARIES = ("avahi-browse", "nmcli", "tailscale", "omarchy-shell")

_BOOL_TRUE = frozenset({"1", "true", "yes", "on"})
_BOOL_FALSE = frozenset({"0", "false", "no", "off"})
_TOKEN_FLAG_RE = re.compile(r"(?i)(--(?:token|secret|password|auth(?:orization)?)(?:=|\s+))\S+")


class _CLIExit(Exception):
    def __init__(self, code: int, message: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _AmbiguousTargetError(HomeBridgeError):
    def __init__(self, target: str, candidates: list[dict[str, Any]]) -> None:
        self.target = target
        self.candidates = candidates
        uids = ", ".join(c["uid"] for c in candidates[:6])
        super().__init__(
            "ambiguousTarget",
            f"ambiguous target {target!r}; use exact UID ({uids})",
        )


class _CLIParser(argparse.ArgumentParser):
    """ArgumentParser that never calls sys.exit and writes to injected streams."""

    def __init__(self, *args: Any, out: TextIO, err: TextIO, json_mode: bool = False, **kwargs: Any) -> None:
        self._out = out
        self._err = err
        self._json_mode = json_mode
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def _print_message(self, message: str, file: Any = None) -> None:
        if not message:
            return
        target = self._out if file is sys.stdout else self._err
        target.write(message)

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        clean = _scrub_error(message or "")
        if clean and not (self._json_mode and status != 0):
            self._print_message(clean, sys.stderr if status else sys.stdout)
        raise _CLIExit(status, clean.strip())

    def error(self, message: str) -> NoReturn:
        clean = _scrub_error(message)
        if self._json_mode:
            raise _CLIExit(2, clean)
        self.exit(2, f"{self.prog}: error: {clean}\n")


def _scrub_error(text: str) -> str:
    if not text:
        return ""
    masked = _TOKEN_FLAG_RE.sub(r"\1<redacted>", text)
    return home_audit.redact_secrets(masked)


def _emit_json(out: TextIO, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, indent=2) + "\n")


def _emit_error(
    out: TextIO,
    err: TextIO,
    *,
    json_mode: bool,
    code: str,
    detail: str,
    extra: dict[str, Any] | None = None,
) -> None:
    safe_detail = _scrub_error(detail)
    if json_mode:
        payload: dict[str, Any] = {"ok": False, "error": code, "detail": safe_detail}
        if extra:
            payload.update(extra)
        _emit_json(out, payload)
        return
    err.write(f"error ({code}): {safe_detail}\n")
    if extra and isinstance(extra.get("candidates"), list):
        err.write("candidates:\n")
        for cand in extra["candidates"]:
            room = f" [{cand['room']}]" if cand.get("room") else ""
            dom = f" ({cand['domain']})" if cand.get("domain") else ""
            err.write(f"  - {cand['uid']}  {cand.get('name', '')}{room}{dom}\n")


def _parse_bool(raw: str, key: str) -> bool:
    low = raw.strip().lower()
    if low in _BOOL_TRUE:
        return True
    if low in _BOOL_FALSE:
        return False
    raise HomeBridgeError("invalidPatch", f"{key} expects true or false (got {raw!r})")


def _parse_number(
    raw: str,
    key: str,
    *,
    as_int: bool = False,
    min_val: float | None = None,
    max_val: float | None = None,
) -> int | float:
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise HomeBridgeError("invalidPatch", f"{key} expects a number (got {raw!r})") from exc
    if min_val is not None and val < min_val:
        raise HomeBridgeError("invalidPatch", f"{key} must be >= {min_val:g}")
    if max_val is not None and val > max_val:
        raise HomeBridgeError("invalidPatch", f"{key} must be <= {max_val:g}")
    if as_int:
        return int(round(val))
    return round(val, 1)


def _format_state_brief(entity: dict[str, Any]) -> str:
    if not entity.get("reachable", True):
        return "offline"
    if entity.get("nativeHkOnly"):
        return "apple-home-only"
    dom = str(entity.get("domain") or "")
    st = entity.get("state") or {}
    if dom == "light":
        if not st.get("on"):
            return "off"
        if st.get("brightness") is not None:
            return f"on ({st['brightness']}%)"
        return "on"
    if dom in ("switch", "outlet", "valve"):
        return "on" if st.get("on") else "off"
    if dom == "climate":
        if not st.get("on"):
            return "off"
        parts = []
        if st.get("mode"):
            parts.append(str(st["mode"]))
        if st.get("targetTempC") is not None:
            parts.append(f"{st['targetTempC']}°C")
        if st.get("currentTempC") is not None:
            parts.append(f"now {st['currentTempC']}°C")
        return " ".join(parts) or "on"
    if dom == "fan":
        if not st.get("on"):
            return "off"
        return f"on ({st['speed']}%)" if st.get("speed") is not None else "on"
    if dom == "humidifier":
        if not st.get("on"):
            return "off"
        return f"on ({st['targetHumidity']}%)" if st.get("targetHumidity") is not None else "on"
    if dom == "cover":
        if st.get("position") is not None:
            return f"{st['position']}%"
        return "open" if st.get("open") else "closed"
    if dom == "garage_door":
        return str(st.get("doorState") or ("open" if st.get("open") else "closed"))
    if dom == "lock":
        if st.get("jammed"):
            return "jammed"
        return "locked" if st.get("locked") else "unlocked"
    if dom == "security_system":
        return str(st.get("mode") or "disarmed")
    if dom == "media_player":
        parts = []
        if st.get("playing"):
            parts.append("playing")
        elif st.get("on"):
            parts.append("on")
        else:
            parts.append("off")
        if st.get("volume") is not None:
            parts.append(f"vol {st['volume']}%")
        if st.get("muted"):
            parts.append("muted")
        return ", ".join(parts)
    if dom == "select":
        return str(st.get("mode") or "-")
    if dom == "button":
        return "button"
    if dom == "binary_sensor":
        return "detected" if st.get("detected") else "clear"
    if st.get("value") is not None:
        unit = (entity.get("capabilities") or {}).get("unit") or st.get("unit") or ""
        return f"{st['value']} {unit}".strip()
    return "-"


class _LiveSession:
    """Short-lived multi-provider session that compiles via CompositeRegistry and closes cleanly."""

    def __init__(self, cfg_path: Path, keyring: KeyringStore) -> None:
        self.cfg_path = cfg_path
        self.keyring = keyring
        self.cfg = load_config(cfg_path)
        self.demo_mode = bool(self.cfg.get("demo_mode", False))
        self.demo = DemoAdapter() if self.demo_mode else None
        self.keel_clients: dict[str, KeelClient] = {}
        self.ha_clients: dict[str, HomeAssistantClient] = {}
        self.providers_status: dict[str, dict[str, Any]] = {}
        self.compiled: dict[str, Any] = {
            "entities": [],
            "scenes": [],
            "cameras": [],
            "rooms": [],
            "roomReadings": [],
            "presence": None,
        }
        self._active_providers: list[ProviderConfig] = []

    def __enter__(self) -> "_LiveSession":
        cam_mode = (self.cfg.get("cameras") or {}).get("mode", "off")
        if self.demo_mode and self.demo is not None:
            snap = self.demo.snapshot()
            demo_prov = ProviderConfig(id="demo", kind="keel", url="http://127.0.0.1:7420", priority=0)
            reg = CompositeRegistry([demo_prov])
            reg.update_provider_snapshot("demo", snap)
            self.compiled = reg.compile(camera_mode=cam_mode)
            self.providers_status["demo"] = {"phase": "connected", "kind": "demo", "error": ""}
            return self

        self._active_providers = [p for p in self.cfg.get("providers") or [] if p.enabled]
        if not self._active_providers:
            return self

        reg = CompositeRegistry(self.cfg["providers"], self.cfg.get("merge_rules"))

        def _connect_one(prov: ProviderConfig) -> tuple[ProviderConfig, Any, dict[str, Any] | None, dict[str, Any]]:
            t0 = time.monotonic()
            if prov.kind == "keel":
                token = self.keyring.lookup(prov.id, prov.url, "token") or ""
                if not token:
                    return (
                        prov,
                        None,
                        None,
                        {"phase": "error", "kind": "keel", "error": "missingCredential", "detail": "missing credential in keyring"},
                    )
                try:
                    cli = KeelClient(prov, token)
                    snap = cli.fetch_map()
                    lat = int((time.monotonic() - t0) * 1000)
                    return (
                        prov,
                        cli,
                        snap,
                        {
                            "phase": "connected",
                            "kind": "keel",
                            "error": "",
                            "latencyMs": lat,
                            "serverStatus": snap.get("serverStatus"),
                        },
                    )
                except HomeBridgeError as exc:
                    return (
                        prov,
                        None,
                        None,
                        {"phase": "error", "kind": "keel", "error": exc.code, "detail": _scrub_error(exc.detail)},
                    )
            else:
                token = self.keyring.lookup(prov.id, prov.url, "token") or ""
                refresh = (
                    (self.keyring.lookup(prov.id, prov.url, "oauth_refresh") or "")
                    if prov.auth_mode == "oauth"
                    else ""
                )
                if not token and not refresh:
                    return (
                        prov,
                        None,
                        None,
                        {
                            "phase": "error",
                            "kind": "home_assistant",
                            "error": "missingCredential",
                            "detail": "missing credential in keyring",
                        },
                    )
                cli = HomeAssistantClient(prov, token, refresh_token=refresh)
                try:
                    snap = cli.connect_and_bootstrap()
                    lat = int((time.monotonic() - t0) * 1000)
                    return (
                        prov,
                        cli,
                        snap,
                        {
                            "phase": "connected",
                            "kind": "home_assistant",
                            "usingLocal": cli.using_local,
                            "error": "",
                            "latencyMs": lat,
                        },
                    )
                except HomeBridgeError as exc:
                    cli.close()
                    return (
                        prov,
                        None,
                        None,
                        {
                            "phase": "error",
                            "kind": "home_assistant",
                            "error": exc.code,
                            "detail": _scrub_error(exc.detail),
                        },
                    )

        if len(self._active_providers) == 1:
            results = [_connect_one(self._active_providers[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(self._active_providers))) as pool:
                results = list(pool.map(_connect_one, self._active_providers))

        for prov, client, snap, status in results:
            self.providers_status[prov.id] = status
            if snap is not None:
                reg.update_provider_snapshot(prov.id, snap)
                if prov.kind == "keel" and isinstance(client, KeelClient):
                    self.keel_clients[prov.id] = client
                elif prov.kind == "home_assistant" and isinstance(client, HomeAssistantClient):
                    self.ha_clients[prov.id] = client

        self.compiled = reg.compile(camera_mode=cam_mode)
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()

    def close(self) -> None:
        for cli in list(self.ha_clients.values()):
            try:
                cli.close()
            except Exception:
                pass
        self.ha_clients.clear()
        self.keel_clients.clear()

    def require_connected(self) -> None:
        if self.demo_mode:
            return
        if not self._active_providers:
            raise HomeBridgeError(
                "notConfigured",
                "no enabled providers configured; run `omarchy-home connect ...` or enable demo_mode",
            )
        if not any(s.get("phase") == "connected" for s in self.providers_status.values()):
            first_err = next(
                (s for s in self.providers_status.values() if s.get("error")),
                {"error": "connectionError", "detail": "no providers connected"},
            )
            raise HomeBridgeError(
                str(first_err.get("error") or "connectionError"),
                str(first_err.get("detail") or "unable to reach any configured provider"),
            )


def _entity_candidate(ent: dict[str, Any]) -> dict[str, Any]:
    return {
        "uid": ent["uid"],
        "name": ent.get("name", ""),
        "room": ent.get("room", ""),
        "domain": ent.get("domain", ""),
    }


def _resolve_entity(entities: list[dict[str, Any]], target: str) -> dict[str, Any]:
    raw = (target or "").strip()
    if not raw:
        raise HomeBridgeError("unknownEntity", "target entity is empty")
    low = raw.lower()

    # 1. Exact UID
    for ent in entities:
        if ent.get("uid") == raw:
            return ent
    # 2. Case-insensitive UID
    ci_uid = [e for e in entities if str(e.get("uid") or "").lower() == low]
    if len(ci_uid) == 1:
        return ci_uid[0]
    if len(ci_uid) > 1:
        raise _AmbiguousTargetError(raw, [_entity_candidate(e) for e in ci_uid])

    # 3. Exact nativeId
    by_native = [e for e in entities if e.get("nativeId") == raw]
    if len(by_native) == 1:
        return by_native[0]
    if len(by_native) > 1:
        raise _AmbiguousTargetError(raw, [_entity_candidate(e) for e in by_native])

    # 4. Case-insensitive nativeId
    ci_native = [e for e in entities if str(e.get("nativeId") or "").lower() == low]
    if len(ci_native) == 1:
        return ci_native[0]
    if len(ci_native) > 1:
        raise _AmbiguousTargetError(raw, [_entity_candidate(e) for e in ci_native])

    # 5. Unique case-insensitive name or room+name
    matched: list[dict[str, Any]] = []
    for ent in entities:
        name = str(ent.get("name") or "").strip().lower()
        room = str(ent.get("room") or "").strip().lower()
        forms = {name}
        if room:
            forms.update({f"{room} {name}", f"{room}/{name}", f"{room}: {name}"})
        if low in forms:
            matched.append(ent)
    if len(matched) == 1:
        return matched[0]
    if len(matched) > 1:
        raise _AmbiguousTargetError(raw, [_entity_candidate(e) for e in matched])

    raise HomeBridgeError("unknownEntity", f"no entity matches {raw!r}; run `omarchy-home inventory --json`")


def _resolve_scene(scenes: list[dict[str, Any]], target: str) -> dict[str, Any]:
    raw = (target or "").strip()
    if not raw:
        raise HomeBridgeError("unknownScene", "scene target is empty")
    low = raw.lower()

    for sc in scenes:
        if sc.get("uid") == raw:
            return sc
    ci_uid = [s for s in scenes if str(s.get("uid") or "").lower() == low]
    if len(ci_uid) == 1:
        return ci_uid[0]
    if len(ci_uid) > 1:
        raise _AmbiguousTargetError(raw, [{"uid": s["uid"], "name": s["name"], "domain": "scene"} for s in ci_uid])

    by_id = [s for s in scenes if s.get("nativeId") == raw or (s.get("hmUuid") and s.get("hmUuid") == raw)]
    if len(by_id) == 1:
        return by_id[0]
    if len(by_id) > 1:
        raise _AmbiguousTargetError(raw, [{"uid": s["uid"], "name": s["name"], "domain": "scene"} for s in by_id])

    by_name = [s for s in scenes if str(s.get("name") or "").strip().lower() == low]
    if len(by_name) == 1:
        return by_name[0]
    if len(by_name) > 1:
        raise _AmbiguousTargetError(raw, [{"uid": s["uid"], "name": s["name"], "domain": "scene"} for s in by_name])

    raise HomeBridgeError("unknownScene", f"no scene matches {raw!r}; run `omarchy-home inventory --json`")


def _is_privileged_entity(ent: dict[str, Any]) -> bool:
    return bool(ent.get("privileged") or str(ent.get("domain") or "") in PRIVILEGED_DOMAINS)


def _check_writable_entity(ent: dict[str, Any]) -> None:
    if ent.get("nativeHkOnly"):
        raise HomeBridgeError("nativeHkOnly", f"{ent['uid']} is controlled by Apple Home only")
    if not ent.get("controllable") or ent.get("readOnly"):
        raise HomeBridgeError("readOnly", f"{ent['uid']} is read-only and cannot be modified")


def _parse_set_tokens(ent: dict[str, Any], tokens: list[str]) -> tuple[dict[str, Any], bool]:
    """Parse CLI set tokens into (canonical_patch, is_button_trigger)."""
    if not tokens:
        raise HomeBridgeError("invalidPatch", "provide at least one state token or key=value argument")
    dom = str(ent.get("domain") or "")
    raw_kind = str(ent.get("rawKind") or "")
    patch: dict[str, Any] = {}
    is_trigger = False

    for raw_tok in tokens:
        tok = raw_tok.strip()
        if not tok:
            continue
        if "=" not in tok:
            low = tok.lower()
            if low == "on":
                patch["on"] = True
            elif low == "off":
                patch["on"] = False
            elif low == "lock":
                patch["locked"] = True
            elif low == "unlock":
                patch["locked"] = False
            elif low == "open":
                if dom == "valve":
                    patch["on"] = True
                else:
                    patch["action"] = "open"
            elif low == "close":
                if dom == "valve":
                    patch["on"] = False
                else:
                    patch["action"] = "close"
            elif low == "stop":
                patch["action"] = "stop"
            elif low == "mute":
                patch["muted"] = True
            elif low == "unmute":
                patch["muted"] = False
            elif low == "play":
                if dom == "media_player" and raw_kind == "television":
                    patch["on"] = True
                else:
                    patch["playing"] = True
            elif low == "pause":
                if dom == "media_player" and raw_kind == "television":
                    patch["on"] = False
                else:
                    patch["playing"] = False
            elif low in ("next", "previous"):
                patch["action"] = low
            elif low in ("press", "trigger"):
                is_trigger = True
            else:
                raise HomeBridgeError("invalidPatch", f"unknown state token: {raw_tok!r}")
            continue

        raw_key, raw_val = tok.split("=", 1)
        key = raw_key.strip().lower().replace("-", "_")
        val = raw_val.strip()
        if not key or not val:
            raise HomeBridgeError("invalidPatch", f"invalid key=value argument: {raw_tok!r}")

        if key == "brightness":
            patch["brightness"] = _parse_number(val, key, as_int=True, min_val=0, max_val=100)
        elif key in ("temp", "target_temp", "target_temp_c"):
            patch["targetTempC"] = _parse_number(val, key, as_int=False, min_val=5.0, max_val=40.0)
        elif key in ("color_temp", "color_temp_mired", "mired"):
            patch["colorTempMired"] = _parse_number(val, key, as_int=True, min_val=100, max_val=1000)
        elif key == "hue":
            patch["hue"] = _parse_number(val, key, as_int=False, min_val=0.0, max_val=360.0)
        elif key == "saturation":
            patch["saturation"] = _parse_number(val, key, as_int=False, min_val=0.0, max_val=100.0)
        elif key == "mode":
            if dom == "fan":
                patch["presetMode"] = sanitize_text(val, 40)
            else:
                patch["mode"] = sanitize_text(val, 40)
        elif key in ("preset", "preset_mode"):
            patch["presetMode"] = sanitize_text(val, 40)
        elif key == "position":
            patch["position"] = _parse_number(val, key, as_int=True, min_val=0, max_val=100)
        elif key == "speed":
            num = _parse_number(val, key, as_int=True, min_val=0, max_val=100)
            if dom == "climate":
                patch["fanSpeed"] = num
            else:
                patch["speed"] = num
        elif key == "fan_speed":
            try:
                num = _parse_number(val, key, as_int=True, min_val=0, max_val=100)
            except HomeBridgeError:
                if dom == "climate":
                    patch["fanMode"] = sanitize_text(val, 32)
                else:
                    raise
            else:
                if dom == "fan":
                    patch["speed"] = num
                else:
                    patch["fanSpeed"] = num
        elif key == "fan_mode":
            patch["fanMode"] = sanitize_text(val, 32)
        elif key == "swing":
            patch["swing"] = _parse_bool(val, key)
        elif key == "volume":
            patch["volume"] = _parse_number(val, key, as_int=True, min_val=0, max_val=100)
        elif key in ("mute", "muted"):
            patch["muted"] = _parse_bool(val, key)
        elif key in ("input", "source"):
            patch["input"] = sanitize_text(val, 48)
        elif key in ("humidity", "target_humidity"):
            patch["targetHumidity"] = _parse_number(val, key, as_int=True, min_val=0, max_val=100)
        elif key == "duration":
            patch["duration"] = _parse_number(val, key, as_int=True, min_val=0, max_val=14400)
        else:
            raise HomeBridgeError("invalidPatch", f"unsupported property: {raw_key!r}")

    if not patch and not is_trigger:
        raise HomeBridgeError("invalidPatch", "empty state patch")
    return patch, is_trigger


def _compute_toggle_patch(ent: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return (canonical_patch, is_button_trigger) for `toggle` across supported domains."""
    dom = str(ent.get("domain") or "")
    raw_kind = str(ent.get("rawKind") or "")
    st = ent.get("state") or {}
    if dom == "button":
        return {}, True
    if dom == "lock":
        return {"locked": not bool(st.get("locked", False))}, False
    if dom in ("cover", "garage_door"):
        is_open = bool(st.get("open")) if "open" in st else (int(st.get("position") or 0) > 0)
        return {"action": "close" if is_open else "open"}, False
    if dom == "media_player":
        if raw_kind == "television":
            return {"on": not bool(st.get("on", False))}, False
        return {"playing": not bool(st.get("playing", False))}, False
    if dom in ("light", "switch", "outlet", "fan", "valve", "climate", "humidifier"):
        return {"on": not bool(st.get("on", False))}, False
    raise HomeBridgeError("invalidPatch", f"domain {dom!r} does not support toggle; use `set` instead")


def _execute_entity_action(
    session: _LiveSession,
    ent: dict[str, Any],
    patch: dict[str, Any],
    *,
    is_trigger: bool,
    yes: bool,
    audit_path: Path | None,
) -> tuple[dict[str, Any] | None, int | None, dict[str, Any] | None]:
    """Enforce privileged --yes + audit intent/done and dispatch to Demo/Keel/HA.

    Returns (updated_entity, early_exit_code, early_error_info).
    """
    op = "trigger_entity" if is_trigger else "set_entity"
    uid = ent["uid"]
    pid = ent["providerId"]
    is_priv = _is_privileged_entity(ent)
    detail = "trigger" if is_trigger else sanitize_text(json.dumps(patch, separators=(",", ":")), 120)

    if is_priv and not yes:
        return (
            None,
            2,
            {
                "code": "confirmationRequired",
                "detail": f"{uid} ({ent.get('domain')}) is privileged; re-run with --yes only if explicitly requested",
                "extra": {"uid": uid, "domain": ent.get("domain"), "privileged": True, "requiresYes": True},
            },
        )

    if is_priv:
        home_audit.record_intent(op, uid=uid, provider=pid, source="cli", detail=detail, path=audit_path)

    t0 = time.monotonic()
    updated: dict[str, Any] | None = None
    try:
        if session.demo_mode and session.demo is not None:
            updated = dict(ent) if is_trigger else session.demo.set_entity(uid, patch)
        elif ent.get("providerKind") == "keel":
            cli = session.keel_clients.get(pid)
            if not cli:
                raise HomeBridgeError("connectionError", f"Keel provider {pid!r} not connected")
            if is_trigger:
                cli.trigger_entity(ent["nativeId"])
                updated = dict(ent)
            else:
                res = cli.set_entity(ent["nativeId"], ent["rawKind"], patch, capabilities=ent.get("capabilities"))
                updated = res or dict(ent)
        else:
            cli_ha = session.ha_clients.get(pid)
            if not cli_ha:
                raise HomeBridgeError("connectionError", f"Home Assistant provider {pid!r} not connected")
            cli_ha.set_entity(ent["nativeId"], ent["rawKind"], {} if is_trigger else patch)
            updated = dict(ent)
    except HomeBridgeError as exc:
        dur = int((time.monotonic() - t0) * 1000)
        home_audit.record_action(
            op, uid=uid, provider=pid, source="cli", ok=False, error_code=exc.code, duration_ms=dur, detail=detail, path=audit_path
        )
        raise
    dur = int((time.monotonic() - t0) * 1000)
    home_audit.record_action(op, uid=uid, provider=pid, source="cli", ok=True, duration_ms=dur, detail=detail, path=audit_path)
    return updated, None, None


def _project_inventory_entity(ent: dict[str, Any]) -> dict[str, Any]:
    return {
        "uid": ent["uid"],
        "name": ent.get("name", ""),
        "room": ent.get("room", ""),
        "domain": ent.get("domain", ""),
        "rawKind": ent.get("rawKind", ""),
        "providerId": ent.get("providerId", ""),
        "providerKind": ent.get("providerKind", ""),
        "nativeId": ent.get("nativeId", ""),
        "reachable": bool(ent.get("reachable", True)),
        "controllable": bool(ent.get("controllable", False)),
        "readOnly": bool(ent.get("readOnly", False)),
        "nativeHkOnly": bool(ent.get("nativeHkOnly", False)),
        "privileged": _is_privileged_entity(ent),
        "confirmation": ent.get("confirmation", "confirmed"),
        "state": dict(ent.get("state") or {}),
        "capabilities": dict(ent.get("capabilities") or {}),
    }


def _build_examples(compiled: dict[str, Any]) -> list[str]:
    examples: list[str] = []
    entities = compiled.get("entities") or []
    scenes = compiled.get("scenes") or []
    presence = compiled.get("presence")

    light = next((e for e in entities if e.get("domain") == "light" and e.get("controllable") and not e.get("nativeHkOnly")), None)
    climate = next((e for e in entities if e.get("domain") == "climate" and e.get("controllable") and not e.get("nativeHkOnly")), None)
    other = next(
        (e for e in entities if e.get("controllable") and not e.get("nativeHkOnly") and not _is_privileged_entity(e)),
        None,
    )
    priv = next((e for e in entities if e.get("controllable") and not e.get("nativeHkOnly") and _is_privileged_entity(e)), None)

    if light:
        examples.append(f"{CLI_PROG} set {light['uid']} on brightness=75 --json")
        examples.append(f"{CLI_PROG} toggle {light['uid']} --json")
    elif other:
        examples.append(f"{CLI_PROG} toggle {other['uid']} --json")
    if climate:
        examples.append(f"{CLI_PROG} set {climate['uid']} mode=cool temp=22.0 --json")
    if priv:
        examples.append(f"{CLI_PROG} get {priv['uid']} --json")
    if scenes:
        safe_sc = next((s for s in scenes if not s.get("hasPrivilegedTargets") and s.get("executability") != "native_hk_only"), None)
        if safe_sc:
            examples.append(f'{CLI_PROG} scene "{safe_sc["name"]}" --json')
    if isinstance(presence, dict) and presence.get("canToggleGuestMode"):
        examples.append(f"{CLI_PROG} guest-mode on --ttl 120 --json")
    if not examples:
        examples.append(f"{CLI_PROG} doctor --json")
    return examples


def _cmd_inventory(args: argparse.Namespace, *, cfg_path: Path, keyring: KeyringStore, out: TextIO, err: TextIO) -> int:
    json_mode = bool(getattr(args, "json", False))
    room_filter = (args.room or "").strip()
    domain_filter = (args.domain or "").strip().lower()

    with _LiveSession(cfg_path, keyring) as session:
        if not session.demo_mode and session._active_providers:
            session.require_connected()
        compiled = session.compiled
        entities = list(compiled.get("entities") or [])
        scenes = list(compiled.get("scenes") or [])
        cameras = list(compiled.get("cameras") or [])
        rooms = list(compiled.get("rooms") or [])
        readings = list(compiled.get("roomReadings") or [])
        presence = compiled.get("presence")

        if room_filter:
            rf_low = room_filter.lower()
            exact_rooms = {r.lower() for r in rooms if r.lower() == rf_low}

            def _match_room(r: str) -> bool:
                low_r = (r or "").lower()
                return (low_r == rf_low) if exact_rooms else (rf_low in low_r)

            entities = [e for e in entities if _match_room(e.get("room") or "")]
            cameras = [c for c in cameras if _match_room(c.get("room") or "")]
            rooms = [r for r in rooms if _match_room(r)]
            readings = [rr for rr in readings if _match_room(rr.get("room") or "")]

        if domain_filter:
            entities = [e for e in entities if str(e.get("domain") or "").lower() == domain_filter]

        projected = [_project_inventory_entity(e) for e in entities]
        examples = _build_examples(
            {
                "entities": projected,
                "scenes": scenes,
                "presence": presence,
            }
        )
        payload = {
            "ok": True,
            "demoMode": session.demo_mode,
            "configured": session.demo_mode or bool(session._active_providers),
            "providers": session.providers_status,
            "rooms": rooms,
            "entities": projected,
            "scenes": scenes,
            "cameras": cameras,
            "roomReadings": readings,
            "presence": presence,
            "examples": examples,
        }

    if json_mode:
        _emit_json(out, payload)
        return 0

    if not payload["configured"]:
        out.write("No providers configured. Run `omarchy-home connect <keel|home_assistant> <url>` or enable demo_mode.\n")
        return 0

    header = "Demo Home" if payload["demoMode"] else "Omarchy Home"
    out.write(f"{header} — {len(projected)} entities, {len(scenes)} scenes, {len(rooms)} rooms\n")
    by_room: dict[str, list[dict[str, Any]]] = {}
    for ent in projected:
        by_room.setdefault(ent.get("room") or "Other", []).append(ent)
    for room_name in sorted(by_room.keys(), key=lambda r: (r == "Other", r.lower())):
        out.write(f"\n{room_name}:\n")
        for ent in by_room[room_name]:
            flags: list[str] = []
            if ent["privileged"]:
                flags.append("privileged")
            if ent["nativeHkOnly"]:
                flags.append("apple-home-only")
            elif not ent["controllable"] or ent["readOnly"]:
                flags.append("read-only")
            if not ent["reachable"]:
                flags.append("offline")
            flag_str = f" [{', '.join(flags)}]" if flags else ""
            out.write(f"  {ent['uid']}  {ent['name']} ({ent['domain']}): {_format_state_brief(ent)}{flag_str}\n")
    if scenes:
        out.write("\nScenes:\n")
        for sc in scenes:
            flags = []
            if sc.get("hasPrivilegedTargets"):
                flags.append("privileged")
            if sc.get("executability") and sc.get("executability") != "full":
                flags.append(str(sc["executability"]))
            flag_str = f" [{', '.join(flags)}]" if flags else ""
            out.write(f"  {sc['uid']}  {sc['name']}{flag_str}\n")
    if cameras:
        out.write("\nCameras:\n")
        for cam in cameras:
            room = f" ({cam['room']})" if cam.get("room") else ""
            out.write(f"  {cam['uid']}  {cam['name']}{room}\n")
    if isinstance(presence, dict):
        gm = "on" if presence.get("guestModeActive") else "off"
        out.write(
            f"\nPresence: residents_home={presence.get('residentsHomeCount', 0)} guest_mode={gm}\n"
        )
    if examples:
        out.write("\nExamples:\n")
        for ex in examples:
            out.write(f"  {ex}\n")
    return 0


def _cmd_get(args: argparse.Namespace, *, cfg_path: Path, keyring: KeyringStore, out: TextIO, err: TextIO) -> int:
    json_mode = bool(getattr(args, "json", False))
    with _LiveSession(cfg_path, keyring) as session:
        session.require_connected()
        ent = _resolve_entity(session.compiled["entities"], args.target)
        projected = _project_inventory_entity(ent)

    if json_mode:
        _emit_json(out, {"ok": True, "entity": projected})
        return 0

    out.write(f"{projected['name']} ({projected['uid']})\n")
    out.write(f"  room:         {projected['room'] or '-'}\n")
    out.write(f"  domain:       {projected['domain']} ({projected['rawKind']})\n")
    out.write(f"  state:        {_format_state_brief(projected)} {json.dumps(projected['state'])}\n")
    out.write(
        f"  flags:        reachable={projected['reachable']} controllable={projected['controllable']} privileged={projected['privileged']}\n"
    )
    if projected["capabilities"]:
        out.write(f"  capabilities: {json.dumps(projected['capabilities'])}\n")
    return 0


def _cmd_set(
    args: argparse.Namespace,
    *,
    cfg_path: Path,
    keyring: KeyringStore,
    audit_path: Path | None,
    out: TextIO,
    err: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    with _LiveSession(cfg_path, keyring) as session:
        session.require_connected()
        ent = _resolve_entity(session.compiled["entities"], args.target)
        _check_writable_entity(ent)
        patch, is_trigger = _parse_set_tokens(ent, args.values)
        updated, early_rc, early_err = _execute_entity_action(
            session, ent, patch, is_trigger=is_trigger, yes=bool(args.yes), audit_path=audit_path
        )
        if early_rc is not None and early_err is not None:
            _emit_error(
                out,
                err,
                json_mode=json_mode,
                code=early_err["code"],
                detail=early_err["detail"],
                extra=early_err.get("extra"),
            )
            return early_rc

    proj = _project_inventory_entity(updated or ent)
    if json_mode:
        _emit_json(out, {"ok": True, "uid": proj["uid"], "patch": patch, "triggered": is_trigger, "entity": proj})
        return 0
    out.write(f"ok: {proj['uid']} ({proj['name']}) -> {_format_state_brief(proj)}\n")
    return 0


def _cmd_toggle(
    args: argparse.Namespace,
    *,
    cfg_path: Path,
    keyring: KeyringStore,
    audit_path: Path | None,
    out: TextIO,
    err: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    with _LiveSession(cfg_path, keyring) as session:
        session.require_connected()
        ent = _resolve_entity(session.compiled["entities"], args.target)
        _check_writable_entity(ent)
        patch, is_trigger = _compute_toggle_patch(ent)
        updated, early_rc, early_err = _execute_entity_action(
            session, ent, patch, is_trigger=is_trigger, yes=bool(args.yes), audit_path=audit_path
        )
        if early_rc is not None and early_err is not None:
            _emit_error(
                out,
                err,
                json_mode=json_mode,
                code=early_err["code"],
                detail=early_err["detail"],
                extra=early_err.get("extra"),
            )
            return early_rc

    proj = _project_inventory_entity(updated or ent)
    if json_mode:
        _emit_json(out, {"ok": True, "uid": proj["uid"], "patch": patch, "triggered": is_trigger, "entity": proj})
        return 0
    out.write(f"ok: toggled {proj['uid']} ({proj['name']}) -> {_format_state_brief(proj)}\n")
    return 0


def _cmd_scene(
    args: argparse.Namespace,
    *,
    cfg_path: Path,
    keyring: KeyringStore,
    audit_path: Path | None,
    out: TextIO,
    err: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    with _LiveSession(cfg_path, keyring) as session:
        session.require_connected()
        sc = _resolve_scene(session.compiled["scenes"], args.target)
        if str(sc.get("executability") or "").lower() == "native_hk_only":
            raise HomeBridgeError("nativeHkOnly", f"scene {sc['name']!r} targets Apple Home-only devices")
        is_priv = bool(sc.get("hasPrivilegedTargets"))
        if is_priv and not args.yes:
            _emit_error(
                out,
                err,
                json_mode=json_mode,
                code="confirmationRequired",
                detail=f"scene {sc['name']!r} ({sc['uid']}) includes privileged targets; re-run with --yes only if explicitly requested",
                extra={"uid": sc["uid"], "name": sc["name"], "privileged": True, "requiresYes": True},
            )
            return 2

        pid = sc["providerId"]
        if is_priv:
            home_audit.record_intent(
                "activate_scene", uid=sc["uid"], provider=pid, source="cli", detail=sc["name"], path=audit_path
            )

        t0 = time.monotonic()
        try:
            if session.demo_mode and session.demo is not None:
                session.demo.activate_scene(sc["uid"])
            elif pid in session.keel_clients:
                session.keel_clients[pid].activate_scene(sc.get("hmUuid") or sc["nativeId"])
            elif pid in session.ha_clients:
                session.ha_clients[pid].activate_scene(sc["nativeId"])
            else:
                raise HomeBridgeError("connectionError", f"scene provider {pid!r} not connected")
        except HomeBridgeError as exc:
            dur = int((time.monotonic() - t0) * 1000)
            home_audit.record_action(
                "activate_scene",
                uid=sc["uid"],
                provider=pid,
                source="cli",
                ok=False,
                error_code=exc.code,
                duration_ms=dur,
                detail=sc["name"],
                path=audit_path,
            )
            raise
        dur = int((time.monotonic() - t0) * 1000)
        home_audit.record_action(
            "activate_scene",
            uid=sc["uid"],
            provider=pid,
            source="cli",
            ok=True,
            duration_ms=dur,
            detail=sc["name"],
            path=audit_path,
        )

    if json_mode:
        _emit_json(out, {"ok": True, "scene": sc})
        return 0
    out.write(f"ok: activated scene {sc['name']} ({sc['uid']})\n")
    return 0


def _cmd_guest_mode(
    args: argparse.Namespace,
    *,
    cfg_path: Path,
    keyring: KeyringStore,
    audit_path: Path | None,
    out: TextIO,
    err: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    active = _parse_bool(args.state, "guest-mode")
    ttl: int | None = None
    if args.ttl is not None:
        if args.ttl < 1 or args.ttl > 1440:
            raise HomeBridgeError("invalidPatch", "--ttl must be between 1 and 1440 minutes")
        ttl = int(args.ttl)

    detail = f"active={str(active).lower()}" + (f",ttl={ttl}m" if ttl is not None else "")
    with _LiveSession(cfg_path, keyring) as session:
        session.require_connected()
        t0 = time.monotonic()
        if session.demo_mode and session.demo is not None:
            res = session.demo.set_guest_mode(active)
            pid = "demo"
            dur = int((time.monotonic() - t0) * 1000)
            home_audit.record_action(
                "set_guest_mode", provider=pid, source="cli", ok=True, duration_ms=dur, detail=detail, path=audit_path
            )
        elif session.keel_clients:
            pid, cli = next(iter(session.keel_clients.items()))
            try:
                res = cli.set_guest_mode(active, ttl_minutes=ttl)
            except HomeBridgeError as exc:
                dur = int((time.monotonic() - t0) * 1000)
                home_audit.record_action(
                    "set_guest_mode",
                    provider=pid,
                    source="cli",
                    ok=False,
                    error_code=exc.code,
                    duration_ms=dur,
                    detail=detail,
                    path=audit_path,
                )
                raise
            dur = int((time.monotonic() - t0) * 1000)
            home_audit.record_action(
                "set_guest_mode", provider=pid, source="cli", ok=True, duration_ms=dur, detail=detail, path=audit_path
            )
        else:
            home_audit.record_action(
                "set_guest_mode", source="cli", ok=False, error_code="unsupported", detail=detail, path=audit_path
            )
            raise HomeBridgeError("unsupported", "guest mode requires a connected Keel provider")

    if json_mode:
        _emit_json(
            out,
            {"ok": True, "active": active, "ttlMinutes": ttl, "provider": pid, "result": res},
        )
        return 0
    ttl_msg = f" (ttl {ttl}m)" if ttl is not None else ""
    out.write(f"ok: guest mode {'on' if active else 'off'}{ttl_msg} [{pid}]\n")
    return 0


def _read_connect_token(
    *,
    prov: ProviderConfig,
    token_stdin: bool,
    same_origin_existing: bool,
    inp: TextIO,
) -> str:
    if token_stdin:
        return inp.read().strip()
    is_tty = bool(hasattr(inp, "isatty") and inp.isatty())
    if not is_tty:
        return inp.read().strip()
    prompt = (
        f"Token for {prov.id} ({prov.url}) [blank to keep existing]: "
        if same_origin_existing
        else f"Token for {prov.id} ({prov.url}): "
    )
    try:
        return getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt) as exc:
        raise HomeBridgeError("authCancelled", "token prompt cancelled") from exc


def _verify_provider_live(prov: ProviderConfig, token: str) -> dict[str, Any]:
    t0 = time.monotonic()
    if prov.kind == "keel":
        snap = KeelClient(prov, token).fetch_map()
        return {
            "latencyMs": int((time.monotonic() - t0) * 1000),
            "entityCount": len(snap.get("entities") or []),
            "homeName": snap.get("homeName", ""),
            "serverStatus": snap.get("serverStatus"),
        }
    cli = HomeAssistantClient(prov, token)
    try:
        snap = cli.connect_and_bootstrap()
        return {
            "latencyMs": int((time.monotonic() - t0) * 1000),
            "entityCount": len(snap.get("entities") or []),
            "usingLocal": cli.using_local,
        }
    finally:
        cli.close()


def _cmd_connect(
    args: argparse.Namespace,
    *,
    cfg_path: Path,
    keyring: KeyringStore,
    out: TextIO,
    err: TextIO,
    inp: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    kind = args.kind
    default_id = "keel" if kind == "keel" else "ha"
    default_name = "Keel" if kind == "keel" else "Home Assistant"
    default_prio = 10 if kind == "keel" else 20

    cfg = load_config(cfg_path)
    prov_id = (args.id or default_id).strip().lower()
    existing = next((p for p in cfg["providers"] if p.id == prov_id), None)

    prov = ProviderConfig(
        id=prov_id,
        kind=kind,
        url=args.url,
        enabled=True,
        priority=args.priority if args.priority is not None else (existing.priority if existing else default_prio),
        name=args.name or (existing.name if existing else default_name),
        tls_pin_sha256=args.tls_pin or "",
        local_url=args.local_url or "",
        trusted_networks=list(args.trusted_network or []),
        allow_plaintext=bool(args.allow_plaintext),
        auth_mode="token",
        include_domains=list(existing.include_domains) if existing else [],
        exclude_domains=list(existing.exclude_domains) if existing else [],
        exclude_entities=list(existing.exclude_entities) if existing else [],
    ).validate()

    same_origin_existing = bool(existing and existing.url == prov.url and keyring.has_secret(prov.id, prov.url))
    token = _read_connect_token(
        prov=prov,
        token_stdin=bool(args.token_stdin),
        same_origin_existing=same_origin_existing,
        inp=inp,
    )

    if not token and not same_origin_existing and not args.no_verify:
        raise HomeBridgeError(
            "missingToken",
            "no token provided on stdin; pipe token via --token-stdin or pass --no-verify",
        )

    verified = False
    verify_info: dict[str, Any] | None = None
    should_verify = (not args.no_verify) and bool(token)
    if should_verify:
        verify_info = _verify_provider_live(prov, token)
        verified = True

    if token:
        keyring.store(prov.id, prov.url, token, kind="token")

    providers = [p for p in cfg["providers"] if p.id != prov.id]
    providers.append(prov)
    providers.sort(key=lambda item: (item.priority, item.id))
    cfg["providers"] = providers
    cfg["demo_mode"] = False
    saved_path = save_config(cfg, cfg_path)

    payload: dict[str, Any] = {
        "ok": True,
        "provider": prov.to_dict(),
        "hasCredential": keyring.has_secret(prov.id, prov.url),
        "verified": verified,
        "configPath": str(saved_path),
    }
    if verify_info is not None:
        payload["verify"] = verify_info

    if json_mode:
        _emit_json(out, payload)
        return 0
    v_str = f"verified ({verify_info['entityCount']} entities, {verify_info['latencyMs']}ms)" if verified and verify_info else "unverified"
    out.write(f"ok: connected {prov.kind} provider '{prov.id}' -> {prov.url} ({v_str})\n")
    out.write(f"saved config: {saved_path} (mode 0600)\n")
    return 0


def _provider_uses_tailscale(prov: ProviderConfig) -> bool:
    for candidate in (prov.url, prov.local_url):
        if not candidate:
            continue
        host = urlparse(candidate).hostname or ""
        if is_tailscale_host(host):
            return True
    return False


def _cmd_doctor(
    args: argparse.Namespace,
    *,
    cfg_path: Path,
    keyring: KeyringStore,
    audit_path: Path | None,
    out: TextIO,
    err: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    checks: list[dict[str, Any]] = []
    cfg: dict[str, Any] | None = None

    # (a) Config check
    if cfg_path.is_symlink():
        checks.append(
            {
                "id": "config",
                "status": "fail",
                "path": str(cfg_path),
                "exists": True,
                "detail": "config path is a symlink",
            }
        )
    elif not cfg_path.is_file():
        cfg = load_config(cfg_path)
        checks.append(
            {
                "id": "config",
                "status": "warn",
                "path": str(cfg_path),
                "exists": False,
                "mode": None,
                "schemaVersion": CONFIG_SCHEMA_VERSION,
                "demoMode": cfg["demo_mode"],
                "connectionMode": cfg["connection_mode"],
                "alerts": cfg["alerts"],
                "detail": "config file does not exist yet (using defaults)",
            }
        )
    else:
        mode_int = stat.S_IMODE(cfg_path.lstat().st_mode)
        mode_str = f"{mode_int:04o}"
        try:
            cfg = load_config(cfg_path)
            status = "ok" if (mode_int & 0o077) == 0 else "warn"
            detail = (
                f"valid schema v{cfg['schema_version']} (mode {mode_str})"
                if status == "ok"
                else f"valid schema v{cfg['schema_version']} but mode {mode_str} should be 0600"
            )
            checks.append(
                {
                    "id": "config",
                    "status": status,
                    "path": str(cfg_path),
                    "exists": True,
                    "mode": mode_str,
                    "schemaVersion": cfg["schema_version"],
                    "demoMode": cfg["demo_mode"],
                    "connectionMode": cfg["connection_mode"],
                    "alerts": cfg["alerts"],
                    "providerCount": len(cfg["providers"]),
                    "detail": detail,
                }
            )
        except Exception as exc:
            checks.append(
                {
                    "id": "config",
                    "status": "fail",
                    "path": str(cfg_path),
                    "exists": True,
                    "mode": mode_str,
                    "detail": _scrub_error(str(exc)),
                }
            )

    # (b) Keyring & per-provider credential presence (boolean only!)
    secret_tool_ok = keyring.available()
    cred_rows: list[dict[str, Any]] = []
    missing_enabled: list[str] = []
    if cfg is not None:
        for prov in cfg.get("providers") or []:
            has_cred = bool(keyring.has_secret(prov.id, prov.url))
            cred_rows.append({"id": prov.id, "kind": prov.kind, "enabled": prov.enabled, "hasCredential": has_cred})
            if prov.enabled and not cfg.get("demo_mode") and not has_cred:
                missing_enabled.append(prov.id)
    if missing_enabled:
        kr_status = "fail"
        kr_detail = f"missing credential for enabled provider(s): {', '.join(missing_enabled)}"
    elif not secret_tool_ok and not (cfg and cfg.get("demo_mode")):
        kr_status = "warn"
        kr_detail = "secret-tool binary not found in PATH"
    else:
        kr_status = "ok"
        kr_detail = f"secret-tool {'available' if secret_tool_ok else 'unavailable'}, {len(cred_rows)} provider(s) checked"
    checks.append(
        {
            "id": "keyring",
            "status": kr_status,
            "secretToolAvailable": secret_tool_ok,
            "providers": cred_rows,
            "detail": kr_detail,
        }
    )

    # (c) Optional binaries
    bins = {name: bool(shutil.which(name)) for name in OPTIONAL_BINARIES}
    present = [k for k, v in bins.items() if v]
    checks.append(
        {
            "id": "binaries",
            "status": "ok",
            "binaries": bins,
            "detail": f"present: {', '.join(present) if present else 'none'}",
        }
    )

    # (d) Tailscale status when any provider uses *.ts.net
    ts_providers = [p.id for p in (cfg.get("providers") or []) if _provider_uses_tailscale(p)] if cfg is not None else []
    if not ts_providers:
        checks.append(
            {
                "id": "tailscale",
                "status": "ok",
                "state": "not-needed",
                "detail": "not-needed (no *.ts.net providers)",
            }
        )
    else:
        ts_info = tailscale_status()
        if ts_info is None:
            checks.append(
                {
                    "id": "tailscale",
                    "status": "fail",
                    "state": "unavailable",
                    "providers": ts_providers,
                    "detail": "tailscale daemon/CLI unavailable for *.ts.net provider(s)",
                }
            )
        elif ts_info.get("running"):
            checks.append(
                {
                    "id": "tailscale",
                    "status": "ok",
                    "state": "running",
                    "backendState": ts_info.get("backendState", ""),
                    "selfDns": ts_info.get("selfDns", ""),
                    "providers": ts_providers,
                    "detail": f"running ({ts_info.get('selfDns') or 'connected'})",
                }
            )
        else:
            checks.append(
                {
                    "id": "tailscale",
                    "status": "fail",
                    "state": "not-running",
                    "backendState": ts_info.get("backendState", ""),
                    "selfDns": ts_info.get("selfDns", ""),
                    "providers": ts_providers,
                    "detail": f"tailscale not running (state={ts_info.get('backendState') or 'unknown'})",
                }
            )

    # (e) Live reachability per enabled provider
    if cfg is not None:
        if cfg.get("demo_mode"):
            checks.append(
                {
                    "id": "provider:demo",
                    "status": "ok",
                    "providerId": "demo",
                    "kind": "demo",
                    "reachable": True,
                    "latencyMs": 0,
                    "detail": "demo mode active",
                }
            )
        else:
            enabled_provs = [p for p in cfg.get("providers") or [] if p.enabled]
            if not enabled_provs:
                checks.append(
                    {
                        "id": "providers",
                        "status": "warn",
                        "detail": "no enabled providers configured",
                    }
                )
            for prov in enabled_provs:
                t0 = time.monotonic()
                if prov.kind == "keel":
                    token = keyring.lookup(prov.id, prov.url, "token") or ""
                    if not token:
                        checks.append(
                            {
                                "id": f"provider:{prov.id}",
                                "status": "fail",
                                "providerId": prov.id,
                                "kind": "keel",
                                "url": prov.url,
                                "reachable": False,
                                "latencyMs": 0,
                                "error": "missingCredential",
                                "detail": "missing credential in keyring",
                            }
                        )
                        continue
                    try:
                        snap = KeelClient(prov, token).fetch_map()
                        lat = int((time.monotonic() - t0) * 1000)
                        checks.append(
                            {
                                "id": f"provider:{prov.id}",
                                "status": "ok",
                                "providerId": prov.id,
                                "kind": "keel",
                                "url": prov.url,
                                "reachable": True,
                                "latencyMs": lat,
                                "entityCount": len(snap.get("entities") or []),
                                "serverStatus": snap.get("serverStatus"),
                                "detail": f"reachable ({lat}ms, {len(snap.get('entities') or [])} entities)",
                            }
                        )
                    except HomeBridgeError as exc:
                        lat = int((time.monotonic() - t0) * 1000)
                        checks.append(
                            {
                                "id": f"provider:{prov.id}",
                                "status": "fail",
                                "providerId": prov.id,
                                "kind": "keel",
                                "url": prov.url,
                                "reachable": False,
                                "latencyMs": lat,
                                "error": exc.code,
                                "detail": _scrub_error(exc.detail),
                            }
                        )
                else:
                    token = keyring.lookup(prov.id, prov.url, "token") or ""
                    refresh = (
                        (keyring.lookup(prov.id, prov.url, "oauth_refresh") or "")
                        if prov.auth_mode == "oauth"
                        else ""
                    )
                    if not token and not refresh:
                        checks.append(
                            {
                                "id": f"provider:{prov.id}",
                                "status": "fail",
                                "providerId": prov.id,
                                "kind": "home_assistant",
                                "url": prov.url,
                                "reachable": False,
                                "latencyMs": 0,
                                "error": "missingCredential",
                                "detail": "missing credential in keyring",
                            }
                        )
                        continue
                    cli = HomeAssistantClient(prov, token, refresh_token=refresh)
                    try:
                        snap = cli.connect_and_bootstrap()
                        lat = int((time.monotonic() - t0) * 1000)
                        checks.append(
                            {
                                "id": f"provider:{prov.id}",
                                "status": "ok",
                                "providerId": prov.id,
                                "kind": "home_assistant",
                                "url": prov.url,
                                "reachable": True,
                                "latencyMs": lat,
                                "usingLocal": cli.using_local,
                                "entityCount": len(snap.get("entities") or []),
                                "detail": f"reachable ({lat}ms, {'local' if cli.using_local else 'primary'}, {len(snap.get('entities') or [])} entities)",
                            }
                        )
                    except HomeBridgeError as exc:
                        lat = int((time.monotonic() - t0) * 1000)
                        checks.append(
                            {
                                "id": f"provider:{prov.id}",
                                "status": "fail",
                                "providerId": prov.id,
                                "kind": "home_assistant",
                                "url": prov.url,
                                "reachable": False,
                                "latencyMs": lat,
                                "error": exc.code,
                                "detail": _scrub_error(exc.detail),
                            }
                        )
                    finally:
                        cli.close()

    # (f) Audit log path
    aud_target = audit_path or default_audit_path()
    if aud_target.is_symlink():
        checks.append(
            {
                "id": "audit",
                "status": "fail",
                "path": str(aud_target),
                "exists": True,
                "detail": "audit log path is a symlink",
            }
        )
    else:
        aud_exists = aud_target.is_file()
        checks.append(
            {
                "id": "audit",
                "status": "ok",
                "path": str(aud_target),
                "exists": aud_exists,
                "detail": f"{aud_target} ({'exists' if aud_exists else 'not created yet'})",
            }
        )

    ok = not any(c["status"] == "fail" for c in checks)
    if json_mode:
        _emit_json(out, {"ok": ok, "checks": checks})
        return 0 if ok else 1

    for c in checks:
        out.write(f"[{c['status'].upper():4s}] {c['id']}: {c['detail']}\n")
    return 0 if ok else 1


def _cmd_audit(
    args: argparse.Namespace,
    *,
    audit_path: Path | None,
    out: TextIO,
    err: TextIO,
) -> int:
    json_mode = bool(getattr(args, "json", False))
    target = audit_path or default_audit_path()
    entries = home_audit.read_recent(
        limit=args.limit,
        provider=args.provider or "",
        source=args.source or "",
        path=audit_path,
    )
    if json_mode:
        _emit_json(out, {"ok": True, "path": str(target), "count": len(entries), "entries": entries})
        return 0
    if not entries:
        out.write(f"No audit entries in {target}\n")
        return 0
    for row in entries:
        status = "ok" if row.get("ok") else f"err:{row.get('error', 'unknown')}"
        detail = f" ({row['detail']})" if row.get("detail") else ""
        out.write(
            f"{row.get('ts', '')}  {row.get('source', ''):5s}  {row.get('phase', ''):6s}  "
            f"{row.get('op', ''):14s}  {row.get('uid') or row.get('provider') or '-'}  "
            f"{status}  {row.get('durationMs', 0)}ms{detail}\n"
        )
    return 0


def _cmd_discover(args: argparse.Namespace, *, out: TextIO, err: TextIO) -> int:
    json_mode = bool(getattr(args, "json", False))
    from bridge import discover_lan_servers

    servers = discover_lan_servers()
    if json_mode:
        _emit_json(out, {"ok": True, "servers": servers})
        return 0
    if not servers:
        out.write("No LAN servers discovered.\n")
        return 0
    for srv in servers:
        out.write(f"{srv['kind']:14s}  {srv['name']}  {srv['url']}\n")
    return 0


def _skill_source_path() -> Path:
    return Path(__file__).resolve().parent / "skills" / "omarchy-home" / "SKILL.md"


def _cmd_skill(args: argparse.Namespace, *, out: TextIO, err: TextIO) -> int:
    json_mode = bool(getattr(args, "json", False))
    action = args.skill_action or "show"
    src = _skill_source_path()
    if not src.is_file():
        raise HomeBridgeError("ioError", f"bundled skill not found: {src}")

    if action == "show":
        content = src.read_text(encoding="utf-8")
        if json_mode:
            _emit_json(out, {"ok": True, "path": str(src), "content": content})
            return 0
        out.write(content)
        if not content.endswith("\n"):
            out.write("\n")
        return 0

    # action == "install"
    custom_dir = bool(args.dir)
    dest_dir = Path(args.dir).expanduser().resolve() if custom_dir else (Path.home() / ".agents" / "skills" / "omarchy-home")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "SKILL.md"
    if dest_file.is_symlink():
        raise HomeBridgeError("ioError", f"refusing to write through symlink: {dest_file}")
    dest_file.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    linked: list[str] = []
    skipped_links: list[str] = []
    if not custom_dir:
        home = Path.home()
        for parent in (
            home / ".claude" / "skills",
            home / ".codex" / "skills",
            home / ".gemini" / "config" / "skills",
        ):
            if not parent.is_dir():
                continue
            link_path = parent / "omarchy-home"
            if link_path.is_symlink():
                link_path.unlink()
                link_path.symlink_to(dest_dir)
                linked.append(str(link_path))
            elif link_path.exists():
                skipped_links.append(str(link_path))
            else:
                link_path.symlink_to(dest_dir)
                linked.append(str(link_path))

    if json_mode:
        _emit_json(
            out,
            {
                "ok": True,
                "installed": str(dest_file),
                "dir": str(dest_dir),
                "symlinks": linked,
                "skippedSymlinks": skipped_links,
            },
        )
        return 0

    out.write(f"Installed skill: {dest_file}\n")
    for lp in linked:
        out.write(f"Linked: {lp} -> {dest_dir}\n")
    for sp in skipped_links:
        out.write(f"Skipped existing non-symlink: {sp}\n")
    return 0


def _build_parser(*, out: TextIO, err: TextIO, json_mode: bool) -> _CLIParser:
    parser = _CLIParser(
        prog=CLI_PROG,
        description="Dead-simple, agent-first CLI for omarchy-home (Keel + Home Assistant).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  omarchy-home inventory --json\n"
            "  omarchy-home set keel:desk_lamp on brightness=75 --json\n"
            "  omarchy-home toggle keel:desk_lamp --json\n"
            "  omarchy-home set keel:front_lock unlock --yes --json\n"
            "  printf '%s\\n' \"$TOKEN\" | omarchy-home connect keel https://keel.your-tailnet.ts.net --token-stdin\n"
            "  omarchy-home doctor --json\n"
        ),
        out=out,
        err=err,
        json_mode=json_mode,
    )
    parser.add_argument("--json", action="store_true", default=False, help="Emit machine-readable JSON on stdout")

    sub_factory = functools.partial(_CLIParser, out=out, err=err, json_mode=json_mode)
    subs = parser.add_subparsers(dest="command", parser_class=sub_factory)

    def add_json(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit JSON output")

    p_inv = subs.add_parser("inventory", help="List compiled rooms, entities, scenes, cameras, and presence")
    p_inv.add_argument("--room", default="", help="Filter by room name")
    p_inv.add_argument("--domain", default="", help="Filter by canonical domain (light, climate, lock, ...)")
    add_json(p_inv)

    p_get = subs.add_parser("get", help="Inspect one entity by UID, nativeId, or unique name")
    p_get.add_argument("target", help="Entity UID, nativeId, or unique name / room+name")
    add_json(p_get)

    p_set = subs.add_parser("set", help="Set entity state using tokens or key=value pairs")
    p_set.add_argument("target", help="Entity UID, nativeId, or unique name / room+name")
    p_set.add_argument("values", nargs="+", help="State tokens (on, off, lock, ...) or key=value pairs")
    p_set.add_argument("--yes", action="store_true", help="Explicitly confirm privileged physical targets")
    add_json(p_set)

    p_tog = subs.add_parser("toggle", help="Toggle an entity cleanly for its domain")
    p_tog.add_argument("target", help="Entity UID, nativeId, or unique name / room+name")
    p_tog.add_argument("--yes", action="store_true", help="Explicitly confirm privileged physical targets")
    add_json(p_tog)

    p_sc = subs.add_parser("scene", help="Activate a scene by UID or case-insensitive name")
    p_sc.add_argument("target", help="Scene UID or name")
    p_sc.add_argument("--yes", action="store_true", help="Explicitly confirm scenes with privileged targets")
    add_json(p_sc)

    p_gm = subs.add_parser("guest-mode", help="Toggle Keel guest mode (or Demo mode)")
    p_gm.add_argument("state", choices=("on", "off", "true", "false"), help="Guest mode state")
    p_gm.add_argument("--ttl", type=int, default=None, help="Optional TTL in minutes (1..1440)")
    add_json(p_gm)

    p_conn = subs.add_parser("connect", help="Configure a Keel or Home Assistant provider (token via stdin/TTY only)")
    p_conn.add_argument("kind", choices=("keel", "home_assistant"), help="Provider backend kind")
    p_conn.add_argument("url", help="Server origin URL (e.g. https://keel.your-tailnet.ts.net or https://192.0.2.10:7421)")
    p_conn.add_argument("--id", default="", help="Provider ID (default: keel or ha)")
    p_conn.add_argument("--name", default="", help="Display name")
    p_conn.add_argument("--tls-pin", default="", help="64-hex ADR-056 leaf SHA-256 pin (required for Keel IP HTTPS)")
    p_conn.add_argument("--local-url", default="", help="Optional Home Assistant local_url")
    p_conn.add_argument("--trusted-network", action="append", default=[], help="Trusted Wi-Fi SSID for HA local_url (repeatable)")
    p_conn.add_argument("--allow-plaintext", action="store_true", help="Allow non-loopback http:// for Home Assistant")
    p_conn.add_argument("--priority", type=int, default=None, help="Merge priority (lower wins; default 10 Keel, 20 HA)")
    p_conn.add_argument("--token-stdin", action="store_true", help="Read bearer/access token from stdin")
    p_conn.add_argument("--no-verify", action="store_true", help="Save config without verifying live reachability")
    add_json(p_conn)

    p_doc = subs.add_parser("doctor", help="Check config, keyring, Tailscale, live reachability, and audit log")
    add_json(p_doc)

    p_aud = subs.add_parser("audit", help="Read recent entries from the local command audit log")
    p_aud.add_argument("--limit", type=int, default=30, help="Maximum entries to return (default 30)")
    p_aud.add_argument("--provider", default="", help="Filter by provider ID")
    p_aud.add_argument("--source", default="", help="Filter by source (cli, ui, ipc, alert, system)")
    add_json(p_aud)

    p_disc = subs.add_parser("discover", help="Discover LAN Keel and Home Assistant servers via Avahi")
    add_json(p_disc)

    p_sk = subs.add_parser("skill", help="Show or install the bundled SKILL.md for coding agents")
    p_sk.add_argument("skill_action", nargs="?", choices=("show", "install"), default="show", help="show (default) or install")
    p_sk.add_argument("--dir", default="", help="Custom install directory for SKILL.md")
    add_json(p_sk)

    subs.add_parser("help", help="Show concise usage summary")
    return parser


def main(
    argv: list[str],
    *,
    config_path: Path | None = None,
    keyring: KeyringStore | None = None,
    audit_path: Path | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    stdin: TextIO | None = None,
) -> int:
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    inp = stdin if stdin is not None else sys.stdin
    cfg_path = config_path or default_config_path()
    kr = keyring if keyring is not None else KeyringStore()
    json_hint = "--json" in argv

    for tok in argv:
        low_tok = tok.lower()
        if low_tok == "--token" or low_tok.startswith("--token="):
            _emit_error(
                out,
                err,
                json_mode=json_hint,
                code="tokenInArgvForbidden",
                detail="tokens must never be passed as CLI arguments; pipe via --token-stdin or enter interactively",
            )
            return 2

    parser = _build_parser(out=out, err=err, json_mode=json_hint)
    if not argv or argv[0] == "help":
        parser.print_help(out)
        return 0

    try:
        args = parser.parse_args(argv)
    except _CLIExit as exc:
        if json_hint and exc.code != 0:
            _emit_error(out, err, json_mode=True, code="usageError", detail=exc.message or "invalid arguments")
        return exc.code

    json_mode = bool(getattr(args, "json", False))
    cmd = args.command
    if not cmd or cmd == "help":
        parser.print_help(out)
        return 0

    try:
        if cmd == "inventory":
            return _cmd_inventory(args, cfg_path=cfg_path, keyring=kr, out=out, err=err)
        if cmd == "get":
            return _cmd_get(args, cfg_path=cfg_path, keyring=kr, out=out, err=err)
        if cmd == "set":
            return _cmd_set(args, cfg_path=cfg_path, keyring=kr, audit_path=audit_path, out=out, err=err)
        if cmd == "toggle":
            return _cmd_toggle(args, cfg_path=cfg_path, keyring=kr, audit_path=audit_path, out=out, err=err)
        if cmd == "scene":
            return _cmd_scene(args, cfg_path=cfg_path, keyring=kr, audit_path=audit_path, out=out, err=err)
        if cmd == "guest-mode":
            return _cmd_guest_mode(args, cfg_path=cfg_path, keyring=kr, audit_path=audit_path, out=out, err=err)
        if cmd == "connect":
            return _cmd_connect(args, cfg_path=cfg_path, keyring=kr, out=out, err=err, inp=inp)
        if cmd == "doctor":
            return _cmd_doctor(args, cfg_path=cfg_path, keyring=kr, audit_path=audit_path, out=out, err=err)
        if cmd == "audit":
            return _cmd_audit(args, audit_path=audit_path, out=out, err=err)
        if cmd == "discover":
            return _cmd_discover(args, out=out, err=err)
        if cmd == "skill":
            return _cmd_skill(args, out=out, err=err)
        _emit_error(out, err, json_mode=json_mode, code="unknownCommand", detail=f"unknown command: {cmd}")
        return 2
    except _AmbiguousTargetError as exc:
        _emit_error(
            out,
            err,
            json_mode=json_mode,
            code=exc.code,
            detail=exc.detail,
            extra={"target": exc.target, "candidates": exc.candidates},
        )
        return 1
    except HomeBridgeError as exc:
        rc = 2 if exc.code in ("invalidConfig", "invalidUrl", "invalidTlsPin", "plaintextForbidden", "invalidPatch", "missingToken") else 1
        _emit_error(out, err, json_mode=json_mode, code=exc.code, detail=exc.detail)
        return rc
    except OSError as exc:
        _emit_error(out, err, json_mode=json_mode, code="ioError", detail=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
