#!/usr/bin/env python3
"""NDJSON stdio bridge, LAN mDNS discovery, and CLI helper for studio.bulkhead.home.

Standard library only (Python 3.11+).
INVARIANT: Secrets arrive strictly via stdin (never argv) and are stored only in the desktop
keyring via secret-tool. Every NDJSON command and event carries `protocolVersion` and
`generation` so stale events from superseded sessions cannot mutate UI state.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from home_ha import HomeAssistantClient, oauth_login_loopback
from home_keel import KeelClient, apply_keel_sse_entity_event, project_keel_entity
from home_protocol import (
    PROTOCOL_VERSION,
    CompositeRegistry,
    DemoAdapter,
    HomeBridgeError,
    KeyringStore,
    ProviderConfig,
    config_for_ui,
    default_config,
    default_config_path,
    load_config,
    runtime_dir,
    sanitize_text,
    save_config,
)

BACKOFF_INITIAL = 1.5
BACKOFF_MAX = 30.0
AVAHI_TIMEOUT = 4.0


def _unescape_avahi(text: str) -> str:
    return re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1))), text)


def _parse_avahi_txt(field: str) -> dict[str, str]:
    txt: dict[str, str] = {}
    for item in re.findall(r'"((?:[^"\\]|\\.)*)"', field):
        clean = _unescape_avahi(item)
        if "=" in clean:
            k, v = clean.split("=", 1)
            txt[k] = v
    return txt


def discover_lan_servers() -> list[dict[str, Any]]:
    """Discover Keel (`_keel._tcp`) and Home Assistant (`_home-assistant._tcp`) via Avahi."""
    if not shutil.which("avahi-browse"):
        return []
    found: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for service_type, kind in (("_keel._tcp", "keel"), ("_home-assistant._tcp", "home_assistant")):
        try:
            proc = subprocess.run(
                ["avahi-browse", "-rptk", service_type],
                capture_output=True,
                text=True,
                timeout=AVAHI_TIMEOUT,
                check=False,
            )
            output = proc.stdout or ""
        except subprocess.TimeoutExpired as exc:
            raw_out = exc.stdout or ""
            output = raw_out.decode("utf-8", "replace") if isinstance(raw_out, bytes) else raw_out
        except OSError:
            continue

        for line in output.splitlines():
            if not line.startswith("="):
                continue
            parts = line.split(";", 9)
            if len(parts) < 10:
                continue
            _eq, _iface, proto, raw_name, _stype, _dom, _host, address, port_str, txt_field = parts
            if proto not in ("IPv4", "IPv6") or not address:
                continue
            txt = _parse_avahi_txt(txt_field)
            host_fmt = f"[{address}]" if ":" in address else address
            if kind == "keel":
                tls_port = txt.get("tls_port") or port_str
                https_url = txt.get("https_url") or ""
                url = https_url if https_url.startswith("https://") else f"https://{host_fmt}:{tls_port}"
                name = sanitize_text(txt.get("home") or _unescape_avahi(raw_name), 60)
                dedup = f"keel:{txt.get('device_id') or url}"
            else:
                url = ""
                for key in ("internal_url", "base_url", "external_url"):
                    cand = (txt.get(key) or "").strip()
                    if cand.startswith(("https://", "http://")):
                        url = cand.rstrip("/")
                        break
                if not url:
                    url = f"http://{host_fmt}:{port_str}"
                name = sanitize_text(txt.get("location_name") or _unescape_avahi(raw_name), 60)
                dedup = f"ha:{txt.get('uuid') or url}"
            if dedup in seen_keys:
                continue
            seen_keys.add(dedup)
            found.append({"kind": kind, "name": name, "url": url})
    return found


def clear_runtime_stills() -> None:
    try:
        rdir = runtime_dir()
    except HomeBridgeError:
        return
    for p in rdir.glob("still-*"):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


class BridgeEngine:
    """Multi-provider event-loop engine speaking generation-fenced NDJSON over stdio."""

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        keyring: KeyringStore | None = None,
        emit_fn: Any = None,
    ) -> None:
        self.config_path = config_path or default_config_path()
        self.keyring = keyring or KeyringStore()
        self._emit_fn = emit_fn
        self._emit_lock = threading.Lock()
        self._state_lock = threading.Lock()
        # QML owns the wire generation for the lifetime of its process. A
        # settings change restarts workers inside that same generation.
        self._wire_generation = 0
        self._generation = 0
        self._stop_session = threading.Event()
        self._oauth_cancel = threading.Event()
        self._threads: list[threading.Thread] = []
        self._keel_clients: dict[str, KeelClient] = {}
        self._ha_clients: dict[str, HomeAssistantClient] = {}
        self._demo = DemoAdapter()
        self._cfg = load_config(self.config_path)
        self._composite = CompositeRegistry(self._cfg["providers"], self._cfg["merge_rules"])
        self._entity_index: dict[str, dict[str, Any]] = {}
        self._scene_index: dict[str, dict[str, Any]] = {}
        self._camera_index: dict[str, dict[str, Any]] = {}
        self._provider_phases: dict[str, dict[str, Any]] = {}

    def emit(self, event: dict[str, Any], *, generation: int | None = None) -> None:
        payload = dict(event)
        payload["protocolVersion"] = PROTOCOL_VERSION
        if generation is not None and generation != self._generation:
            return
        payload["generation"] = self._wire_generation
        if self._emit_fn is not None:
            self._emit_fn(payload)
            return
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._emit_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def _stop_workers(self) -> None:
        self._stop_session.set()
        self._oauth_cancel.set()
        for cli in list(self._ha_clients.values()):
            cli.close()
        for t in self._threads:
            t.join(timeout=2.0)
        self._threads.clear()
        self._keel_clients.clear()
        self._ha_clients.clear()
        self._provider_phases.clear()

    def _publish_compiled(self, generation: int) -> None:
        with self._state_lock:
            if generation != self._generation:
                return
            cam_mode = (self._cfg.get("cameras") or {}).get("mode", "off")
            if self._cfg.get("demo_mode"):
                snap = self._demo.snapshot()
                demo_prov = ProviderConfig(id="demo", kind="keel", url="http://127.0.0.1:7420", priority=0)
                reg = CompositeRegistry([demo_prov])
                reg.update_provider_snapshot("demo", snap)
                compiled = reg.compile(camera_mode=cam_mode)
            else:
                # Scrypted is authoritative for its own inventory. Only HA
                # stills come from the provider bridge outside demo mode.
                compiled = self._composite.compile(camera_mode="stills" if cam_mode == "stills" else "off")
            self._entity_index = {e["uid"]: e for e in compiled["entities"]}
            self._scene_index = {s["uid"]: s for s in compiled["scenes"]}
            self._camera_index = {c["uid"]: c for c in compiled["cameras"]}
            provider_status = dict(self._provider_phases)

        self.emit(
            {
                "ev": "snapshot",
                "demoMode": bool(self._cfg.get("demo_mode")),
                "entities": compiled["entities"],
                "scenes": compiled["scenes"],
                "cameras": compiled["cameras"],
                "rooms": compiled["rooms"],
                "roomReadings": compiled["roomReadings"],
                "presence": compiled["presence"],
                "providers": provider_status,
            },
            generation=generation,
        )

    def _update_phase(self, generation: int) -> None:
        with self._state_lock:
            if generation != self._generation:
                return
            if self._cfg.get("demo_mode"):
                phase, err = "connected", ""
            elif not [p for p in self._cfg["providers"] if p.enabled]:
                phase, err = "idle", ""
            else:
                states = list(self._provider_phases.values())
                if any(s.get("phase") == "connected" for s in states):
                    phase, err = "connected", ""
                elif any(s.get("phase") == "connecting" for s in states):
                    phase, err = "connecting", ""
                else:
                    phase = "error"
                    err = next((s.get("error", "") for s in states if s.get("error")), "connectionError")
            providers_copy = dict(self._provider_phases)
        self.emit({"ev": "phase", "phase": phase, "error": err, "providers": providers_copy}, generation=generation)

    def _fetch_keel_map(self, client: KeelClient, generation: int, stop_ev: threading.Event) -> bool:
        snap = client.fetch_map()
        pid = client.provider.id
        with self._state_lock:
            if stop_ev.is_set() or generation != self._generation:
                return False
            self._composite.update_provider_snapshot(pid, snap)
            self._provider_phases[pid] = {
                "phase": "connected", "kind": "keel", "error": "", "serverStatus": snap["serverStatus"],
            }
        return True

    def _run_keel_worker(self, prov: ProviderConfig, generation: int, stop_ev: threading.Event) -> None:
        token = self.keyring.lookup(prov.id, prov.url, "token") or ""
        backoff = BACKOFF_INITIAL
        cursor = ""
        last_daemon_started = ""
        while not stop_ev.is_set() and generation == self._generation:
            with self._state_lock:
                if stop_ev.is_set() or generation != self._generation:
                    return
                self._provider_phases[prov.id] = {"phase": "connecting", "kind": "keel", "error": ""}
            self._update_phase(generation)
            try:
                client = KeelClient(prov, token)
                with self._state_lock:
                    if stop_ev.is_set() or generation != self._generation:
                        return
                    self._keel_clients[prov.id] = client
                if not self._fetch_keel_map(client, generation, stop_ev):
                    return
                backoff = BACKOFF_INITIAL
                self._update_phase(generation)
                self._publish_compiled(generation)

                def on_sse(event_name: str, payload: dict[str, Any]) -> None:
                    nonlocal last_daemon_started
                    if stop_ev.is_set() or generation != self._generation:
                        return
                    if event_name == "hello":
                        started = str(payload.get("daemon_started_at") or "")
                        restarted = bool(last_daemon_started and started and started != last_daemon_started)
                        if started:
                            last_daemon_started = started
                        if not (payload.get("resync_required") or restarted):
                            return
                    elif event_name == "entity_changed":
                        with self._state_lock:
                            if stop_ev.is_set() or generation != self._generation:
                                return
                            if isinstance(payload.get("entity"), dict):
                                updated = project_keel_entity(prov.id, payload["entity"])
                            elif payload.get("entity_id"):
                                existing = self._composite.find_provider_entity(prov.id, str(payload["entity_id"]))
                                updated = apply_keel_sse_entity_event(existing, payload) if existing else None
                            else:
                                return
                            if updated:
                                self._composite.apply_entity_update(prov.id, updated)
                        if updated:
                            self._publish_compiled(generation)
                            return
                    elif event_name not in ("map_updated", "presence_changed", "presence_updated", "resync_required"):
                        return

                    # Unknown entity, changed topology/presence, or a stream gap.
                    if self._fetch_keel_map(client, generation, stop_ev):
                        self._publish_compiled(generation)

                cursor = client.stream_events(stop_ev, on_sse, last_event_id=cursor)
                if not stop_ev.is_set():
                    raise HomeBridgeError("connectionError", "Keel event stream closed")
            except HomeBridgeError as exc:
                with self._state_lock:
                    if stop_ev.is_set() or generation != self._generation:
                        return
                    self._provider_phases[prov.id] = {"phase": "error", "kind": "keel", "error": exc.code}
                self._update_phase(generation)
                if exc.code in ("authError", "tlsPinMismatch", "plaintextForbidden"):
                    return
            if stop_ev.wait(backoff):
                return
            backoff = min(BACKOFF_MAX, backoff * 2.0)

    def _run_ha_worker(self, prov: ProviderConfig, generation: int, stop_ev: threading.Event) -> None:
        token = self.keyring.lookup(prov.id, prov.url, "token") or ""
        refresh_tok = (self.keyring.lookup(prov.id, prov.url, "oauth_refresh") or "") if prov.auth_mode == "oauth" else ""
        backoff = BACKOFF_INITIAL
        while not stop_ev.is_set() and generation == self._generation:
            with self._state_lock:
                if stop_ev.is_set() or generation != self._generation:
                    return
                self._provider_phases[prov.id] = {"phase": "connecting", "kind": "home_assistant", "error": ""}
            self._update_phase(generation)
            client = HomeAssistantClient(prov, token, refresh_token=refresh_tok)
            with self._state_lock:
                if stop_ev.is_set() or generation != self._generation:
                    return
                self._ha_clients[prov.id] = client
            try:
                snap = client.connect_and_bootstrap()
                with self._state_lock:
                    if stop_ev.is_set() or generation != self._generation:
                        client.close()
                        return
                    self._composite.update_provider_snapshot(prov.id, snap)
                    self._provider_phases[prov.id] = {
                        "phase": "connected",
                        "kind": "home_assistant",
                        "usingLocal": client.using_local,
                        "error": "",
                    }
                backoff = BACKOFF_INITIAL
                self._update_phase(generation)
                self._publish_compiled(generation)

                def on_ha_change(ent: dict[str, Any]) -> None:
                    with self._state_lock:
                        if stop_ev.is_set() or generation != self._generation:
                            return
                        self._composite.apply_entity_update(prov.id, ent)
                    self._publish_compiled(generation)

                def on_ha_cam_change(cam: dict[str, Any]) -> None:
                    with self._state_lock:
                        if stop_ev.is_set() or generation != self._generation:
                            return
                        self._composite.apply_camera_update(prov.id, cam)
                    self._publish_compiled(generation)

                client.run_event_loop(stop_ev, on_ha_change, on_camera_changed=on_ha_cam_change)
            except HomeBridgeError as exc:
                with self._state_lock:
                    if stop_ev.is_set() or generation != self._generation:
                        return
                    self._provider_phases[prov.id] = {"phase": "error", "kind": "home_assistant", "error": exc.code}
                self._update_phase(generation)
                if exc.code in ("authError", "plaintextForbidden"):
                    return
            finally:
                client.close()
            if stop_ev.wait(backoff):
                return
            backoff = min(BACKOFF_MAX, backoff * 2.0)

    def start_session(self, wire_generation: int | None = None) -> None:
        self._stop_workers()
        with self._state_lock:
            if wire_generation is not None:
                self._wire_generation = wire_generation
            self._generation += 1
            generation = self._generation
            self._entity_index.clear()
            self._scene_index.clear()
            self._camera_index.clear()
            self._cfg = load_config(self.config_path)
            self._composite = CompositeRegistry(self._cfg["providers"], self._cfg["merge_rules"])
            self._stop_session = threading.Event()
            stop_ev = self._stop_session

        self.emit({"ev": "config", "config": config_for_ui(self._cfg, self.keyring)}, generation=generation)

        if self._cfg.get("demo_mode"):
            self._update_phase(generation)
            self._publish_compiled(generation)
            return

        active_providers = [p for p in self._cfg["providers"] if p.enabled]
        if not active_providers:
            self._update_phase(generation)
            self._publish_compiled(generation)
            return

        if wire_generation is None:
            # Never keep a removed provider or demo device operable while reconnecting.
            self._publish_compiled(generation)
        for prov in active_providers:
            target = self._run_keel_worker if prov.kind == "keel" else self._run_ha_worker
            t = threading.Thread(target=target, args=(prov, generation, stop_ev), daemon=True)
            self._threads.append(t)
            t.start()

    def handle_command(self, cmd: dict[str, Any]) -> bool:
        op = str(cmd.get("op") or "")
        tag = sanitize_text(cmd.get("tag") or "", 48)
        gen = int(cmd.get("generation", self._wire_generation))
        if op != "start" and gen != self._wire_generation:
            return True

        if op == "shutdown":
            self._stop_workers()
            clear_runtime_stills()
            return False

        try:
            if op == "start":
                self.start_session(gen)
            elif op == "refresh":
                self.start_session()
            elif op == "clear_stills":
                clear_runtime_stills()
            elif op == "discover":
                servers = discover_lan_servers()
                self.emit({"ev": "discovered", "tag": tag, "servers": servers})
            elif op == "set_entity":
                uid = str(cmd.get("uid") or "")
                patch = cmd.get("patch") if isinstance(cmd.get("patch"), dict) else {}
                self._do_set_entity(uid, patch)
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "trigger_entity":
                uid = str(cmd.get("uid") or "")
                self._do_trigger_entity(uid, int(cmd.get("button", 1)), str(cmd.get("press", "single")))
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "activate_scene":
                scene_uid = str(cmd.get("uid") or "")
                self._do_activate_scene(scene_uid)
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "set_guest_mode":
                active = bool(cmd.get("active", False))
                ttl = cmd.get("ttlMinutes")
                self._do_set_guest_mode(active, int(ttl) if ttl is not None else None)
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "fetch_stills":
                self._do_fetch_stills()
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "save_preferences":
                self._do_save_preferences(cmd.get("patch") or {})
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "upsert_provider":
                self._do_upsert_provider(cmd.get("provider") or {}, str(cmd.get("secret") or ""))
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "remove_provider":
                self._do_remove_provider(str(cmd.get("providerId") or ""))
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "oauth_login":
                self._do_oauth_login(cmd.get("provider") or {})
                self.emit({"ev": "result", "tag": tag, "ok": True})
            elif op == "signout_all":
                self._do_signout_all()
                self.emit({"ev": "result", "tag": tag, "ok": True})
            else:
                raise HomeBridgeError("unknownOp", f"unsupported op: {op}")
        except HomeBridgeError as exc:
            self.emit({"ev": "result", "tag": tag, "ok": False, "error": exc.code, "detail": exc.detail})
        return True

    def _do_set_entity(self, uid: str, patch: dict[str, Any]) -> None:
        with self._state_lock:
            ent = self._entity_index.get(uid)
            demo = bool(self._cfg.get("demo_mode"))
        if not ent:
            raise HomeBridgeError("unknownEntity", f"unknown entity: {uid}")
        if demo:
            self._demo.set_entity(uid, patch)
            self._publish_compiled(self._generation)
            return
        if ent.get("nativeHkOnly"):
            raise HomeBridgeError("nativeHkOnly", "entity is controlled by Apple Home only")
        pid = ent["providerId"]
        if ent["providerKind"] == "keel":
            cli = self._keel_clients.get(pid)
            if not cli:
                raise HomeBridgeError("connectionError", "Keel provider not connected")
            updated = cli.set_entity(
                ent["nativeId"],
                ent["rawKind"],
                patch,
                capabilities=ent.get("capabilities"),
            )
            if updated:
                with self._state_lock:
                    self._composite.apply_entity_update(pid, updated)
                self._publish_compiled(self._generation)
        else:
            cli = self._ha_clients.get(pid)
            if not cli:
                raise HomeBridgeError("connectionError", "Home Assistant provider not connected")
            cli.set_entity(ent["nativeId"], ent["rawKind"], patch)

    def _do_trigger_entity(self, uid: str, button: int, press: str) -> None:
        with self._state_lock:
            ent = self._entity_index.get(uid)
            demo = bool(self._cfg.get("demo_mode"))
        if not ent:
            raise HomeBridgeError("unknownEntity", f"unknown entity: {uid}")
        if demo:
            return
        pid = ent["providerId"]
        if ent["providerKind"] == "keel":
            cli = self._keel_clients.get(pid)
            if not cli:
                raise HomeBridgeError("connectionError", "Keel provider not connected")
            cli.trigger_entity(ent["nativeId"], button=button, press=press)
        else:
            cli = self._ha_clients.get(pid)
            if not cli:
                raise HomeBridgeError("connectionError", "Home Assistant provider not connected")
            cli.set_entity(ent["nativeId"], ent["rawKind"], {})

    def _do_activate_scene(self, scene_uid: str) -> None:
        with self._state_lock:
            sc = self._scene_index.get(scene_uid)
            if not sc:
                # Allow matching by scene name for IPC ergonomics
                low = scene_uid.strip().lower()
                sc = next((s for s in self._scene_index.values() if s["name"].lower() == low), None)
            demo = bool(self._cfg.get("demo_mode"))
        if not sc:
            raise HomeBridgeError("unknownScene", f"unknown scene: {scene_uid}")
        if demo:
            self._demo.activate_scene(sc["uid"])
            self._publish_compiled(self._generation)
            return
        pid = sc["providerId"]
        if pid in self._keel_clients:
            self._keel_clients[pid].activate_scene(sc["hmUuid"] or sc["nativeId"])
        elif pid in self._ha_clients:
            self._ha_clients[pid].activate_scene(sc["nativeId"])
        else:
            raise HomeBridgeError("connectionError", "scene provider not connected")

    def _do_set_guest_mode(self, active: bool, ttl_minutes: int | None) -> None:
        if self._cfg.get("demo_mode"):
            self._demo.set_guest_mode(active)
            self._publish_compiled(self._generation)
            return
        for cli in self._keel_clients.values():
            cli.set_guest_mode(active, ttl_minutes=ttl_minutes)
            return
        raise HomeBridgeError("unsupported", "guest mode requires a connected Keel provider")

    def _do_fetch_stills(self) -> None:
        if (self._cfg.get("cameras") or {}).get("mode") != "stills":
            return
        with self._state_lock:
            cams = list(self._camera_index.values())
        updated: dict[str, dict[str, Any]] = {}
        ts = int(time.time() * 1000)
        for cam in cams:
            if cam.get("cameraSource") != "home_assistant":
                continue
            cli = self._ha_clients.get(cam["providerId"])
            pic = cam.get("picturePath") or ""
            if not cli or not pic:
                continue
            try:
                path = cli.fetch_camera_still(cam["nativeId"], pic)
                updated[cam["uid"]] = {"ok": True, "path": str(path), "ts": ts}
            except HomeBridgeError as exc:
                updated[cam["uid"]] = {"ok": False, "error": exc.code}
        self.emit({"ev": "camera_stills", "updated": updated})

    def _do_save_preferences(self, patch: dict[str, Any]) -> None:
        cfg = load_config(self.config_path)
        reconnect = False
        if "connectionMode" in patch and patch["connectionMode"] in ("on-demand", "persistent"):
            cfg["connection_mode"] = patch["connectionMode"]
        if "groupBy" in patch and patch["groupBy"] in ("favorites", "room", "domain"):
            cfg["group_by"] = patch["groupBy"]
        if "demoMode" in patch:
            new_demo = bool(patch["demoMode"])
            if new_demo != cfg["demo_mode"]:
                cfg["demo_mode"] = new_demo
                reconnect = True
        if "favorites" in patch and isinstance(patch["favorites"], list):
            cfg["favorites"] = [sanitize_text(x, 128) for x in patch["favorites"] if x][:256]
        if "hiddenEntities" in patch and isinstance(patch["hiddenEntities"], list):
            cfg["hidden_entities"] = [sanitize_text(x, 128) for x in patch["hiddenEntities"] if x][:512]
        if "barPinnedEntities" in patch and isinstance(patch["barPinnedEntities"], list):
            cfg["bar_pinned_entities"] = [sanitize_text(x, 128) for x in patch["barPinnedEntities"] if x][:4]
        if "cameras" in patch and isinstance(patch["cameras"], dict):
            cam_mode = patch["cameras"].get("mode")
            if cam_mode in ("off", "scrypted-handoff", "stills"):
                cfg["cameras"]["mode"] = cam_mode
                if cam_mode != "stills":
                    clear_runtime_stills()
            if "refreshSeconds" in patch["cameras"]:
                cfg["cameras"]["refresh_seconds"] = max(2, min(60, int(patch["cameras"]["refreshSeconds"])))
        save_config(cfg, self.config_path)
        if reconnect:
            self.start_session()
        else:
            self._cfg = cfg
            self.emit({"ev": "config", "config": config_for_ui(cfg, self.keyring)})
            self._publish_compiled(self._generation)

    def _do_upsert_provider(self, raw_provider: dict[str, Any], secret: str) -> None:
        cfg = load_config(self.config_path)
        prov = ProviderConfig(
            id=str(raw_provider.get("id") or ""),
            kind=str(raw_provider.get("kind") or ""),
            url=str(raw_provider.get("url") or ""),
            enabled=bool(raw_provider.get("enabled", True)),
            priority=int(raw_provider.get("priority", 10 if raw_provider.get("kind") == "keel" else 20)),
            name=str(raw_provider.get("name") or ""),
            tls_pin_sha256=str(raw_provider.get("tlsPinSha256") or raw_provider.get("tls_pin_sha256") or ""),
            local_url=str(raw_provider.get("localUrl") or raw_provider.get("local_url") or ""),
            trusted_networks=list(raw_provider.get("trustedNetworks") or raw_provider.get("trusted_networks") or []),
            allow_plaintext=bool(raw_provider.get("allowPlaintext", raw_provider.get("allow_plaintext", False))),
            auth_mode=str(raw_provider.get("authMode") or raw_provider.get("auth_mode") or "token"),
            include_domains=list(raw_provider.get("includeDomains") or raw_provider.get("include_domains") or []),
            exclude_domains=list(raw_provider.get("excludeDomains") or raw_provider.get("exclude_domains") or []),
            exclude_entities=list(raw_provider.get("excludeEntities") or raw_provider.get("exclude_entities") or []),
        ).validate()

        if secret.strip():
            self.keyring.store(prov.id, prov.url, secret.strip(), kind="token")

        providers: list[ProviderConfig] = [p for p in cfg["providers"] if p.id != prov.id]
        providers.append(prov)
        providers.sort(key=lambda item: (item.priority, item.id))
        cfg["providers"] = providers
        cfg["demo_mode"] = False
        save_config(cfg, self.config_path)
        self.start_session()

    def _do_remove_provider(self, provider_id: str) -> None:
        cfg = load_config(self.config_path)
        target = next((p for p in cfg["providers"] if p.id == provider_id), None)
        if target:
            self.keyring.clear_provider(target.id, target.url)
            cfg["providers"] = [p for p in cfg["providers"] if p.id != provider_id]
            save_config(cfg, self.config_path)
        self.start_session()

    def _do_oauth_login(self, raw_provider: dict[str, Any]) -> None:
        self._oauth_cancel.set()
        cancel_ev = threading.Event()
        self._oauth_cancel = cancel_ev
        prov = ProviderConfig(
            id=str(raw_provider.get("id") or "ha"),
            kind="home_assistant",
            url=str(raw_provider.get("url") or ""),
            priority=int(raw_provider.get("priority", 20)),
            name=str(raw_provider.get("name") or "Home Assistant"),
            local_url=str(raw_provider.get("localUrl") or raw_provider.get("local_url") or ""),
            trusted_networks=list(raw_provider.get("trustedNetworks") or raw_provider.get("trusted_networks") or []),
            allow_plaintext=bool(raw_provider.get("allowPlaintext", raw_provider.get("allow_plaintext", False))),
            auth_mode="oauth",
            enabled=bool(raw_provider.get("enabled", True)),
            exclude_entities=list(raw_provider.get("excludeEntities") or []),
            include_domains=list(raw_provider.get("includeDomains") or raw_provider.get("include_domains") or []),
            exclude_domains=list(raw_provider.get("excludeDomains") or raw_provider.get("exclude_domains") or []),
        ).validate()
        toks = oauth_login_loopback(prov.url, allow_plaintext=prov.allow_plaintext, cancel_event=cancel_ev)
        if toks.get("refresh_token"):
            self.keyring.store(prov.id, prov.url, toks["refresh_token"], kind="oauth_refresh")
        if toks.get("access_token"):
            self.keyring.store(prov.id, prov.url, toks["access_token"], kind="token")
        self._do_upsert_provider(prov.to_dict(), "")

    def _do_signout_all(self) -> None:
        self._stop_workers()
        clear_runtime_stills()
        self.keyring.clear_all()
        cfg = default_config()
        save_config(cfg, self.config_path)
        self.start_session()


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "status"
    keyring = KeyringStore()

    if action == "status":
        cfg = load_config()
        print(json.dumps({"ok": True, "config": config_for_ui(cfg, keyring)}, separators=(",", ":")))
        return 0

    if action == "discover":
        print(json.dumps({"ok": True, "servers": discover_lan_servers()}, separators=(",", ":")))
        return 0

    if action == "signout":
        clear_runtime_stills()
        keyring.clear_all()
        save_config(default_config())
        print(json.dumps({"ok": True}, separators=(",", ":")))
        return 0

    if action == "run":
        engine = BridgeEngine(keyring=keyring)
        async_ops = {"discover", "oauth_login", "fetch_stills"}
        bg_threads: list[threading.Thread] = []
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(cmd, dict):
                continue
            if str(cmd.get("op") or "") in async_ops:
                t = threading.Thread(target=engine.handle_command, args=(cmd,), daemon=True)
                bg_threads.append(t)
                t.start()
                continue
            if not engine.handle_command(cmd):
                break
        engine._stop_workers()
        for t in bg_threads:
            t.join(timeout=1.5)
        clear_runtime_stills()
        return 0

    print(json.dumps({"ok": False, "error": f"unknown action: {action}"}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
