#!/usr/bin/env python3
"""End-to-end and unit tests for omarchy-home Python backend (Keel, HA, Composite, TOML)."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bridge import BridgeEngine  # noqa: E402
from home_ha import (  # noqa: E402
    HomeAssistantClient,
    refresh_oauth_access_token,
    should_use_local_url,
)
from home_keel import KeelClient  # noqa: E402
from home_protocol import (  # noqa: E402
    CompositeRegistry,
    HomeBridgeError,
    KeyringStore,
    ProviderConfig,
    default_config,
    load_config,
    save_config,
)
from tests.fake_servers import FakeHomeAssistantServer, FakeKeelTlsServer  # noqa: E402


class MemoryKeyring(KeyringStore):
    def __init__(self) -> None:
        super().__init__(service="omarchy-home-test")
        self._data: dict[tuple[str, str, str], str] = {}

    def lookup(self, provider_id: str, origin: str, kind: str = "token") -> str | None:
        return self._data.get((provider_id, origin, kind))

    def store(self, provider_id: str, origin: str, secret: str, kind: str = "token") -> None:
        self._data[(provider_id, origin, kind)] = secret

    def clear_provider(self, provider_id: str, origin: str) -> None:
        for k in ("token", "oauth_refresh"):
            self._data.pop((provider_id, origin, k), None)

    def clear_all(self) -> None:
        self._data.clear()


class TestConfigAndValidation(unittest.TestCase):
    def test_toml_roundtrip_and_private_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "home.toml"
            cfg = default_config()
            cfg["connection_mode"] = "persistent"
            cfg["favorites"] = ["keel:desk_lamp"]
            cfg["cameras"]["mode"] = "scrypted-handoff"
            cfg["providers"] = [
                ProviderConfig(
                    id="keel",
                    kind="keel",
                    url="https://192.0.2.10:7421",
                    priority=10,
                    tls_pin_sha256="a" * 64,
                ).validate(),
                ProviderConfig(
                    id="ha",
                    kind="home_assistant",
                    url="https://ha.example",
                    local_url="https://192.0.2.20:8123",
                    trusted_networks=["HomeWiFi", "HomeWiFi-5G"],
                    priority=20,
                    include_domains=["media_player", "camera"],
                ).validate(),
            ]
            save_config(cfg, cfg_path)
            mode = stat.S_IMODE(os.lstat(cfg_path).st_mode)
            self.assertEqual(mode, 0o600)
            raw = cfg_path.read_text(encoding="utf-8")
            self.assertNotIn("token", raw.lower())
            loaded = load_config(cfg_path)
            self.assertEqual(loaded["connection_mode"], "persistent")
            self.assertEqual(loaded["cameras"]["mode"], "scrypted-handoff")
            self.assertEqual([p.id for p in loaded["providers"]], ["keel", "ha"])
            self.assertEqual(loaded["providers"][0].tls_pin_sha256, "a" * 64)
            self.assertEqual(loaded["providers"][1].include_domains, ["media_player", "camera"])

    def test_validation_rejects_plaintext_keel_and_bad_pin(self) -> None:
        with self.assertRaises(HomeBridgeError) as ctx:
            ProviderConfig(id="keel", kind="keel", url="http://192.0.2.10:7420").validate()
        self.assertEqual(ctx.exception.code, "plaintextForbidden")

        with self.assertRaises(HomeBridgeError) as ctx2:
            ProviderConfig(id="keel", kind="keel", url="https://192.0.2.10:7421", tls_pin_sha256="deadbeef").validate()
        self.assertEqual(ctx2.exception.code, "invalidTlsPin")

        with self.assertRaises(HomeBridgeError) as ctx3:
            ProviderConfig(id="ha", kind="home_assistant", url="https://user:pass@ha.example").validate()
        self.assertEqual(ctx3.exception.code, "invalidUrl")


class TestKeelPinnedTlsAndSse(unittest.TestCase):
    def setUp(self) -> None:
        self.srv = FakeKeelTlsServer(token="keel-secret-01")

    def tearDown(self) -> None:
        self.srv.close()

    def test_pinned_tls_succeeds_and_wrong_pin_fails_before_sending_token(self) -> None:
        bad_prov = ProviderConfig(
            id="keel",
            kind="keel",
            url=self.srv.url,
            tls_pin_sha256="0" * 64,
        ).validate()
        bad_client = KeelClient(bad_prov, self.srv.token)
        with self.assertRaises(HomeBridgeError) as ctx:
            bad_client.fetch_map()
        self.assertEqual(ctx.exception.code, "tlsPinMismatch")
        # Critical security invariant: wrong pin closed socket before any HTTP request/token was sent!
        self.assertEqual(self.srv.requests_seen, 0)

        good_prov = ProviderConfig(
            id="keel",
            kind="keel",
            url=self.srv.url,
            tls_pin_sha256=self.srv.pin_sha256,
        ).validate()
        client = KeelClient(good_prov, self.srv.token)
        data = client.fetch_map()
        self.assertEqual(data["homeName"], "Test Home")
        self.assertEqual(len(data["entities"]), 3)
        self.assertEqual(len(data["scenes"]), 1)
        self.assertEqual(len(data["cameras"]), 1)
        self.assertEqual(data["presence"]["residentsHomeCount"], 2)

        # Native HK-only entity fails closed with nativeHkOnly.
        with self.assertRaises(HomeBridgeError) as hk_err:
            client.set_entity("hk:33333333-3333-4333-8333-333333333333", "light", {"on": True})
        self.assertEqual(hk_err.exception.code, "nativeHkOnly")

        # Privileged lock denied by server policy.
        with self.assertRaises(HomeBridgeError) as priv_err:
            client.set_entity("front_lock", "lock", {"locked": False})
        self.assertEqual(priv_err.exception.code, "privilegedDenied")

        # Real SSE stream receives hello + live entity_changed delta.
        stop = threading.Event()
        seen_events: list[tuple[str, dict[str, Any]]] = []
        ready = threading.Event()

        def on_ev(name: str, payload: dict[str, Any]) -> None:
            seen_events.append((name, payload))
            if name == "hello":
                ready.set()
            elif name == "entity_changed":
                stop.set()

        t = threading.Thread(target=client.stream_events, args=(stop, on_ev), daemon=True)
        t.start()
        self.assertTrue(ready.wait(3.0))
        updated = client.set_entity("desk_lamp", "light", {"on": True, "brightness": 90})
        self.assertTrue(updated["state"]["on"])
        self.assertEqual(updated["state"]["brightness"], 90)
        t.join(timeout=3.0)
        self.assertTrue(any(name == "entity_changed" for name, _ in seen_events))


class TestHomeAssistantWsOAuthSsidAndStills(unittest.TestCase):
    def setUp(self) -> None:
        self.srv = FakeHomeAssistantServer()

    def tearDown(self) -> None:
        self.srv.close()

    def test_fail_closed_trusted_network_ssid_guard(self) -> None:
        prov = ProviderConfig(
            id="ha",
            kind="home_assistant",
            url="https://ha.example",
            local_url="https://192.0.2.20:8123",
            trusted_networks=["HomeWiFi", "HomeWiFi-5G"],
        ).validate()
        self.assertFalse(should_use_local_url(prov, lambda: None))
        self.assertFalse(should_use_local_url(prov, lambda: "CafeGuest"))
        self.assertTrue(should_use_local_url(prov, lambda: "HomeWiFi-5G"))

        no_trust = ProviderConfig(
            id="ha",
            kind="home_assistant",
            url="https://ha.example",
            local_url="https://192.0.2.20:8123",
            trusted_networks=[],
        ).validate()
        self.assertFalse(should_use_local_url(no_trust, lambda: "HomeWiFi"))

    def test_ws_bootstrap_service_call_oauth_refresh_and_camera_still(self) -> None:
        prov = ProviderConfig(id="ha", kind="home_assistant", url=self.srv.url).validate()
        # OAuth refresh succeeds cleanly on loopback fake server.
        fresh = refresh_oauth_access_token(self.srv.url, self.srv.refresh_token)
        self.assertEqual(fresh, self.srv.token)

        cli = HomeAssistantClient(prov, self.srv.token)
        snap = cli.connect_and_bootstrap()
        self.assertEqual(len(snap["entities"]), 2)
        self.assertEqual(len(snap["cameras"]), 1)

        stop = threading.Event()
        changed_ev = threading.Event()
        changed_entities: list[dict[str, Any]] = []

        def on_change(ent: dict[str, Any]) -> None:
            changed_entities.append(ent)
            changed_ev.set()

        loop_thread = threading.Thread(target=cli.run_event_loop, args=(stop, on_change), daemon=True)
        loop_thread.start()
        try:
            cli.set_entity("media_player.living_sonos", "media_player", {"volume": 70})
            self.assertTrue(changed_ev.wait(3.0))
            self.assertEqual(changed_entities[-1]["state"]["volume"], 70)

            # Valid JPEG camera still written with mode 0600; invalid payload rejected.
            still_path = cli.fetch_camera_still("camera.porch", "/api/camera_proxy/camera.porch?token=tok123")
            self.assertTrue(still_path.is_file())
            self.assertEqual(stat.S_IMODE(os.lstat(still_path).st_mode), 0o600)
            still_path.unlink(missing_ok=True)

            with self.assertRaises(HomeBridgeError) as bad_img:
                cli.fetch_camera_still("camera.bad", "/api/camera_proxy/camera.bad?token=tok123")
            self.assertEqual(bad_img.exception.code, "protocolError")

            with self.assertRaises(HomeBridgeError) as bad_path:
                cli.fetch_camera_still("camera.porch", "/api/camera_proxy/../../etc/passwd")
            self.assertEqual(bad_path.exception.code, "invalidUrl")
        finally:
            stop.set()
            cli.close()
            loop_thread.join(timeout=2.0)


class TestHybridCompositeAndBridgeEngine(unittest.TestCase):
    def test_hybrid_keel_plus_ha_dedup_promotion_and_routing(self) -> None:
        keel_srv = FakeKeelTlsServer(token="k-tok")
        ha_srv = FakeHomeAssistantServer(token="h-tok")
        try:
            with tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "home.toml"
                kr = MemoryKeyring()
                kr.store("keel", keel_srv.url, keel_srv.token)
                kr.store("ha", ha_srv.url, ha_srv.token)

                cfg = default_config()
                cfg["cameras"]["mode"] = "scrypted-handoff"
                cfg["providers"] = [
                    ProviderConfig(
                        id="keel",
                        kind="keel",
                        url=keel_srv.url,
                        priority=10,
                        tls_pin_sha256=keel_srv.pin_sha256,
                    ).validate(),
                    ProviderConfig(
                        id="ha",
                        kind="home_assistant",
                        url=ha_srv.url,
                        priority=20,
                    ).validate(),
                ]
                save_config(cfg, cfg_path)

                events: list[dict[str, Any]] = []
                got_both = threading.Event()

                def emit(ev: dict[str, Any]) -> None:
                    events.append(ev)
                    if ev.get("ev") == "snapshot":
                        uids = {e["uid"] for e in ev.get("entities", [])}
                        if "keel:desk_lamp" in uids and "ha:media_player.living_sonos" in uids:
                            got_both.set()

                engine = BridgeEngine(config_path=cfg_path, keyring=kr, emit_fn=emit)
                try:
                    engine.handle_command({"op": "start", "generation": 1})
                    self.assertTrue(got_both.wait(5.0), f"events: {events}")

                    last_snap = [e for e in events if e.get("ev") == "snapshot"][-1]
                    by_uid = {e["uid"]: e for e in last_snap["entities"]}

                    # Keel native_hk_only entity (hm_uuid 3333...) was promoted to controllable HA entity
                    # while preserving Apple Home's room ("Patio") and display name ("Patio Strip (Apple Home)")!
                    self.assertIn("ha:light.patio_strip", by_uid)
                    self.assertNotIn("keel:hk:33333333-3333-4333-8333-333333333333", by_uid)
                    promoted = by_uid["ha:light.patio_strip"]
                    self.assertTrue(promoted["controllable"])
                    self.assertEqual(promoted["room"], "Patio")
                    self.assertEqual(promoted["name"], "Patio Strip (Apple Home)")

                    # Camera mode is scrypted-handoff -> only Keel camera appears (not HA camera).
                    self.assertEqual([c["name"] for c in last_snap["cameras"]], ["Front Porch"])

                    # Writes route deterministically to owning provider (Keel vs HA).
                    engine.handle_command({"op": "set_entity", "uid": "keel:desk_lamp", "patch": {"on": True}, "tag": "t1"})
                    engine.handle_command({"op": "set_entity", "uid": "ha:light.patio_strip", "patch": {"on": True, "brightness": 80}, "tag": "t2"})
                    self.assertTrue(keel_srv.entities["desk_lamp"]["state"]["on"])
                    self.assertTrue(any(d == "light" and s == "turn_on" for d, s, _ in ha_srv.service_calls))

                    # Guest Mode routes to Keel.
                    engine.handle_command({"op": "set_guest_mode", "active": True, "ttlMinutes": 120, "tag": "t3"})
                    self.assertTrue(keel_srv.guest_mode_active)
                finally:
                    engine.handle_command({"op": "shutdown"})
        finally:
            keel_srv.close()
            ha_srv.close()

    def test_demo_mode_works_offline_and_mutates_entities(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "home.toml"
            cfg = default_config()
            cfg["demo_mode"] = True
            save_config(cfg, cfg_path)
            events: list[dict[str, Any]] = []
            engine = BridgeEngine(config_path=cfg_path, keyring=MemoryKeyring(), emit_fn=events.append)
            engine.handle_command({"op": "start", "generation": 1})
            snaps = [e for e in events if e.get("ev") == "snapshot"]
            self.assertGreaterEqual(len(snaps), 1)
            self.assertGreaterEqual(len(snaps[-1]["entities"]), 8)
            engine.handle_command({"op": "set_entity", "uid": "demo:office_desk_lamp", "patch": {"on": False}, "tag": "d1"})
            snaps = [e for e in events if e.get("ev") == "snapshot"]
            lamp = next(e for e in snaps[-1]["entities"] if e["uid"] == "demo:office_desk_lamp")
            self.assertFalse(lamp["state"]["on"])
            engine.handle_command({"op": "activate_scene", "uid": "Focus Work", "tag": "d2"})
            snaps = [e for e in events if e.get("ev") == "snapshot"]
            lamp = next(e for e in snaps[-1]["entities"] if e["uid"] == "demo:office_desk_lamp")
            self.assertTrue(lamp["state"]["on"])
            self.assertEqual(lamp["state"]["brightness"], 100)
            engine.handle_command({"op": "shutdown"})

    def test_domain_filters_and_camera_mode_off(self) -> None:
        p1 = ProviderConfig(
            id="ha",
            kind="home_assistant",
            url="https://ha.example",
            include_domains=["media_player"],
        ).validate()
        reg = CompositeRegistry([p1])
        reg.update_provider_snapshot(
            "ha",
            {
                "entities": [
                    {"uid": "ha:light.a", "nativeId": "light.a", "domain": "light", "name": "A", "room": "R", "controllable": True, "state": {}},
                    {"uid": "ha:media_player.b", "nativeId": "media_player.b", "domain": "media_player", "name": "B", "room": "R", "controllable": True, "state": {}},
                ],
                "scenes": [],
                "cameras": [{"uid": "ha:camera.c", "cameraSource": "home_assistant", "name": "Cam"}],
                "rooms": ["R"],
                "presence": None,
            },
        )
        out = reg.compile(camera_mode="off")
        self.assertEqual([e["uid"] for e in out["entities"]], ["ha:media_player.b"])
        self.assertEqual(out["cameras"], [])
        out_stills = reg.compile(camera_mode="stills")
        self.assertEqual(len(out_stills["cameras"]), 1)
        time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
