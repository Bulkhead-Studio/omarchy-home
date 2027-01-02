#!/usr/bin/env python3
"""End-to-end and unit tests for omarchy-home Python backend (Keel, HA, Composite, TOML)."""

from __future__ import annotations

import os
import queue
import ssl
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

import home_audit  # noqa: E402
from bridge import BridgeEngine  # noqa: E402
from home_ha import (  # noqa: E402
    HomeAssistantClient,
    oauth_login_loopback,
    refresh_oauth_access_token,
    should_use_local_url,
)
from home_keel import (  # noqa: E402
    KeelClient,
    PinnedHTTPSConnection,
    apply_keel_sse_entity_event,
    build_keel_write_patch,
    project_keel_status,
)
from home_protocol import (  # noqa: E402
    MAX_SNAPSHOT_BYTES,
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

    def test_tailscale_ca_https_vs_lan_ip_pin_enforcement(self) -> None:
        # IP literal without pin must fail closed in both config validation and HTTPS connection.
        with self.assertRaises(HomeBridgeError) as ip_cfg_err:
            ProviderConfig(id="keel", kind="keel", url="https://192.0.2.10:7421").validate()
        self.assertEqual(ip_cfg_err.exception.code, "invalidTlsPin")

        with self.assertRaises(HomeBridgeError) as ip_conn_err:
            PinnedHTTPSConnection("192.0.2.10", 7421, expected_pin_sha256="")
        self.assertEqual(ip_conn_err.exception.code, "invalidTlsPin")

        # Tailscale DNS hostname without pin validates cleanly and uses system CA + hostname verification.
        ts_prov = ProviderConfig(id="keel", kind="keel", url="https://keel.your-tailnet.ts.net").validate()
        self.assertEqual(ts_prov.tls_pin_sha256, "")
        self.assertEqual(ts_prov.url, "https://keel.your-tailnet.ts.net")

        conn = PinnedHTTPSConnection("keel.your-tailnet.ts.net", 443, expected_pin_sha256="")
        try:
            self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(conn._context.check_hostname)
        finally:
            conn.close()

    def test_alerts_and_alert_actions_toml_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "home.toml"
            cfg = default_config()
            self.assertFalse(cfg["alerts"]["enabled"])
            self.assertTrue(cfg["alerts"]["auto_popup"])
            self.assertEqual(cfg["alert_actions"], [])

            save_config(cfg, cfg_path)
            loaded_default = load_config(cfg_path)
            self.assertFalse(loaded_default["alerts"]["enabled"])
            self.assertEqual(loaded_default["alert_actions"], [])

            cfg["alerts"] = {"enabled": True, "auto_popup": False}
            cfg["alert_actions"] = [
                {
                    "match": "keel:front_bell",
                    "label": "Unlock Front Door",
                    "target_uid": "keel:front_lock",
                    "action": "unlock",
                    "camera_id": "ha:camera.porch",
                }
            ]
            save_config(cfg, cfg_path)
            self.assertEqual(stat.S_IMODE(os.lstat(cfg_path).st_mode), 0o600)
            loaded = load_config(cfg_path)
            self.assertTrue(loaded["alerts"]["enabled"])
            self.assertFalse(loaded["alerts"]["auto_popup"])
            self.assertEqual(loaded["alert_actions"], cfg["alert_actions"])


class TestKeelStatus(unittest.TestCase):
    def test_legacy_and_partial_maps(self) -> None:
        legacy = {"hk_truth_synced": False, "hk_last_synced_at": None, "pending_hk_ops": 0}
        for extra in (None, [], "bad", {"service": "other", "version": "1.2.3"}, {"pending_hk_ops": 9}):
            status = project_keel_status({**legacy, "server_status": extra})
            self.assertEqual(status, {"hkTruthSynced": False, "pendingHkOps": 0})
        partial = {"pending_hk_ops": 3, "hap_bridge_paired": None, "adapter_errors": None}
        self.assertEqual(project_keel_status({"server_status": partial, "pending_hk_ops": -1}), {"pendingHkOps": 3})

    def test_malformed_or_private_fields_are_omitted(self) -> None:
        self.assertIsNone(project_keel_status({}))
        self.assertIsNone(project_keel_status({
            "hk_truth_synced": 1, "hk_last_synced_at": "2026-02-30T00:00:00Z", "pending_hk_ops": False,
            "server_status": {
                "version": "<img src='https://host.example'>", "hap_bridge_paired": "false",
                "bridged_entity_count": 1.5, "shadow_entity_count": "4", "adapter_errors": -1,
                "pending_hk_ops": 2**64, "url": "https://host.example", "error": "private",
            },
        }))
        self.assertIsNone(project_keel_status({"hk_last_synced_at": "9999-12-31T23:59:59-11:00"}))
        for version in ("1.2.3\n", "1.2.3-" + "a" * 100, [], "https://host.example"):
            status = project_keel_status({"server_status": {"version": version, "adapter_errors": 0}})
            self.assertEqual(status, {"adapterErrors": 0})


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
        self.assertIsNone(data["serverStatus"])
        self.assertEqual(data["homeName"], "Test Home")
        self.assertEqual(len(data["entities"]), 7)
        self.assertEqual(len(data["scenes"]), 1)
        self.assertEqual(len(data["cameras"]), 1)
        self.assertEqual(data["presence"]["residentsHomeCount"], 2)
        # Non-HAP-bridged Keel entities (expose_to_hk=false) remain controllable (not nativeHkOnly).
        unbridged = next(e for e in data["entities"] if e["nativeId"] == "unbridged_keel_lamp")
        self.assertTrue(unbridged["controllable"])
        self.assertFalse(unbridged["nativeHkOnly"])
        hk_native = next(e for e in data["entities"] if e["nativeId"].startswith("hk:"))
        self.assertTrue(hk_native["nativeHkOnly"])

        # Verify exact Keel display_api.rs write keys across domains.
        self.assertEqual(
            build_keel_write_patch("heater_cooler", {"targetTempC": 21.5, "fanSpeed": 60, "mode": "cool"}),
            {"active": True, "mode": "cool", "target_c": 21.5, "rotation_speed": 60},
        )
        self.assertEqual(
            build_keel_write_patch("garage_door", {"action": "open"}),
            {"target_state": "open"},
        )
        self.assertEqual(
            build_keel_write_patch("fan", {"on": True, "speed": 75, "presetMode": "auto"}),
            {"active": True, "rotation_speed": 75, "target_state": "auto"},
        )
        self.assertEqual(
            build_keel_write_patch("television", {"input": "HDMI 2", "muted": True}, capabilities={"inputs": ["HDMI 1", "HDMI 2"]}),
            {"active_identifier": 2, "mute": True},
        )
        self.assertEqual(
            build_keel_write_patch("mode_selector", {"mode": "Away"}),
            {"Away": True},
        )
        self.assertEqual(
            build_keel_write_patch("humidifier_dehumidifier", {"targetHumidity": 55}),
            {"humidifier_threshold": 55},
        )

        # Verify real Keel entity_changed SSE delta merges into cached entity cleanly.
        ac = next(e for e in data["entities"] if e["nativeId"] == "office_ac")
        self.assertEqual(ac["state"]["targetTempC"], 22.0)
        merged_ac = apply_keel_sse_entity_event(
            ac,
            {
                "entity_id": "office_ac",
                "state": {"active": True, "mode": "cool", "current_c": 23.0, "target_c": 20.5, "rotation_speed": 80},
                "reachable": True,
                "confirmation": "pending",
                "pending_fields": ["target_c"],
            },
        )
        self.assertEqual(merged_ac["state"]["targetTempC"], 20.5)
        self.assertEqual(merged_ac["state"]["fanSpeed"], 80)
        self.assertEqual(merged_ac["confirmation"], "pending")
        self.assertEqual(merged_ac["pendingFields"], ["target_c"])

        # Real heater_cooler write through FakeKeelTlsServer uses target_c.
        ac_updated = client.set_entity("office_ac", "heater_cooler", {"targetTempC": 21.0})
        self.assertEqual(self.srv.entities["office_ac"]["state"]["target_c"], 21.0)
        self.assertEqual(ac_updated["state"]["targetTempC"], 21.0)

        # Native HK-only entity fails closed with nativeHkOnly.
        with self.assertRaises(HomeBridgeError) as hk_err:
            client.set_entity("hk:33333333-3333-4333-8333-333333333333", "light", {"on": True})
        self.assertEqual(hk_err.exception.code, "nativeHkOnly")

        # Privileged lock denied by server policy.
        with self.assertRaises(HomeBridgeError) as priv_err:
            client.set_entity("front_lock", "lock", {"locked": False})
        self.assertEqual(priv_err.exception.code, "privilegedDenied")

        # Real SSE stream receives hello + live entity_changed delta (real Keel wire shape).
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
        ent_ev = next((p for n, p in seen_events if n == "entity_changed"), None)
        self.assertIsNotNone(ent_ev)
        self.assertEqual(ent_ev["entity_id"], "desk_lamp")
        self.assertEqual(ent_ev["state"]["brightness"], 90)

    def test_status_follows_display_map_and_resync(self) -> None:
        self.srv.map_fields = {
            "hk_truth_synced": True, "hk_last_synced_at": "2026-12-31T07:00:00+02:00", "pending_hk_ops": 2,
            "server_status": {
                "service": "keel", "version": "0.2.0", "hap_bridge_paired": False,
                "bridged_entity_count": 12, "shadow_entity_count": 3, "adapter_errors": 1,
                "url": self.srv.url, "error": "private", "token": self.srv.token,
            },
        }
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "home.toml"
            kr = MemoryKeyring()
            kr.store("studio", self.srv.url, self.srv.token)
            cfg = default_config()
            cfg["providers"] = [
                ProviderConfig(id="studio", kind="keel", url=self.srv.url, tls_pin_sha256=self.srv.pin_sha256).validate()
            ]
            save_config(cfg, cfg_path)
            events = queue.Queue()
            private = (self.srv.url, self.srv.token, "private")

            def next_provider(kind: str) -> dict[str, Any]:
                while True:
                    ev = events.get(timeout=5.0)
                    if ev["ev"] == kind:
                        self.assertFalse(any(value in str(ev) for value in private))
                        return ev["providers"]["studio"]

            eng = BridgeEngine(config_path=cfg_path, keyring=kr, emit_fn=events.put)
            try:
                eng.handle_command({"op": "start", "generation": 1})
                self.assertIsNone(next_provider("phase").get("serverStatus"))
                connected = next_provider("phase")
                self.assertEqual(next_provider("snapshot"), connected)
                status = connected["serverStatus"]
                self.assertRegex(status["fetchedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$")
                self.assertEqual(status, {
                    "hkTruthSynced": True, "hkLastSyncedAt": "2026-12-31T05:00:00Z", "pendingHkOps": 2,
                    "version": "0.2.0", "hapBridgePaired": False, "bridgedEntityCount": 12,
                    "shadowEntityCount": 3, "adapterErrors": 1, "fetchedAt": status["fetchedAt"],
                })
                self.assertTrue(self.srv.sse_ready.wait(3.0))
                self.srv.map_fields = {"pending_hk_ops": 0}
                self.srv.push_sse("entity_changed", {"entity_id": "desk_lamp", "state": {"on": True}})
                self.assertEqual(next_provider("snapshot")["serverStatus"], status)
                self.srv.push_sse("resync_required", {"reason": "lagged"})
                updated = next_provider("snapshot")["serverStatus"]
                self.assertEqual(updated, {"pendingHkOps": 0, "fetchedAt": updated["fetchedAt"]})
                path = "/v1/map?include=capabilities"
                self.assertEqual(self.srv.get_paths, [path, "/v1/events?topics=entities,presence,map", path])

                # A clean stream EOF must clear health before backoff. The next map returns a private error.
                self.srv.map_error = {"code": "private", "error": self.srv.url + "/" + self.srv.token}
                self.srv.sse_queues[0].put(None)
                for phase in ("error", "connecting", "error"):
                    provider = next_provider("phase")
                    self.assertEqual(provider["phase"], phase)
                    self.assertIsNone(provider.get("serverStatus"))
                    if phase == "error":
                        self.assertEqual(provider["error"], "connectionError")
            finally:
                eng.handle_command({"op": "shutdown"})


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
        # Full loopback OAuth browser callback round-trip (CSRF state rejected + valid callback accepted).
        import urllib.error
        import urllib.parse
        import urllib.request

        def simulate_browser(auth_url: str) -> None:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
            redirect = qs["redirect_uri"][0]
            state_tok = qs["state"][0]
            # Wrong state must be rejected with HTTP 400 (CSRF check).
            with self.assertRaises(urllib.error.HTTPError) as bad_cb:
                urllib.request.urlopen(f"{redirect}?code=good-code&state=wrong-state", timeout=3.0)
            self.assertEqual(bad_cb.exception.code, 400)
            bad_cb.exception.close()
            # Valid state + code completes login.
            with urllib.request.urlopen(f"{redirect}?code=good-code&state={state_tok}", timeout=3.0) as resp:
                self.assertEqual(resp.status, 200)

        toks = oauth_login_loopback(
            self.srv.url,
            port=0,
            allow_plaintext=True,
            open_browser=False,
            timeout=5.0,
            on_auth_url=lambda u: threading.Thread(target=simulate_browser, args=(u,), daemon=True).start(),
        )
        self.assertEqual(toks["access_token"], self.srv.token)
        self.assertEqual(toks["refresh_token"], self.srv.refresh_token)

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
        keel_srv.map_fields = {"hk_truth_synced": True}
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
                    self.assertIs(last_snap["providers"]["keel"]["serverStatus"]["hkTruthSynced"], True)
                    self.assertNotIn("serverStatus", last_snap["providers"]["ha"])
                    by_uid = {e["uid"]: e for e in last_snap["entities"]}

                    # Keel native_hk_only entity (hm_uuid 3333...) was promoted to controllable HA entity
                    # while preserving Apple Home's room ("Patio") and display name ("Patio Strip (Apple Home)")!
                    self.assertIn("ha:light.patio_strip", by_uid)
                    self.assertNotIn("keel:hk:33333333-3333-4333-8333-333333333333", by_uid)
                    promoted = by_uid["ha:light.patio_strip"]
                    self.assertTrue(promoted["controllable"])
                    self.assertEqual(promoted["room"], "Patio")
                    self.assertEqual(promoted["name"], "Patio Strip (Apple Home)")

                    # Scrypted owns this list even when both providers have cameras.
                    self.assertEqual(last_snap["cameras"], [])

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

    def test_settings_reconnect_preserves_ui_generation_and_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "home.toml"
            events: list[dict[str, Any]] = []
            keyring = MemoryKeyring()
            engine = BridgeEngine(config_path=path, keyring=keyring, emit_fn=events.append)

            def command(op: str, **kwargs: Any) -> None:
                events.clear()
                engine.handle_command(dict(op=op, tag=op, generation=17, **kwargs))
                self.assertTrue(events)
                self.assertTrue(all(e["generation"] == 17 for e in events))
                if op != "start":
                    self.assertTrue(events[-1].get("ok"), events[-1])

            command("start")
            command("save_preferences", patch={"demoMode": True})
            self.assertTrue(any(e.get("demoMode") and e.get("entities") for e in events))
            command("set_entity", uid="demo:office_desk_lamp", patch={"brightness": 46})
            command("save_preferences", patch={"connectionMode": "persistent"})
            self.assertEqual(load_config(path)["connection_mode"], "persistent")
            provider = ProviderConfig(id="test", kind="keel", name="Example", url="https://keel.example",
                                      enabled=False, tls_pin_sha256="a" * 64, exclude_entities=["one"])
            command("upsert_provider", provider=provider.to_dict(), secret="temporary-value")
            config = next(e["config"] for e in events if e["ev"] == "config")
            self.assertFalse(config["demoMode"])
            self.assertNotIn("temporary-value", str(events))
            edited = config["providers"][0]
            edited["priority"] = 0
            command("upsert_provider", provider=edited, secret="")
            saved = load_config(path)["providers"][0]
            self.assertEqual((saved.priority, saved.name, saved.exclude_entities), (0, "Example", ["one"]))
            self.assertEqual(keyring.lookup("test", provider.url), "temporary-value")
            engine.handle_command({"op": "remove_provider", "generation": 16, "providerId": "test"})
            self.assertTrue(load_config(path)["providers"])
            command("remove_provider", providerId="test")
            self.assertFalse(load_config(path)["providers"])
            self.assertFalse(keyring.has_secret("test", provider.url))
            command("save_preferences", patch={"demoMode": True})
            command("save_preferences", patch={"demoMode": False})
            self.assertEqual(next(e["entities"] for e in events if e["ev"] == "snapshot"), [])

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


class TestAlertsAndAuditLog(unittest.TestCase):
    def test_keel_alerts_disabled_by_default_and_enabled_transitions(self) -> None:
        srv = FakeKeelTlsServer(token="keel-alert-tok")
        try:
            # 1) Default alerts.enabled == False emits NO ev: "alert" for doorbell or leak transitions.
            with tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "home.toml"
                kr = MemoryKeyring()
                kr.store("keel", srv.url, srv.token)
                cfg = default_config()
                cfg["providers"] = [
                    ProviderConfig(
                        id="keel",
                        kind="keel",
                        url=srv.url,
                        tls_pin_sha256=srv.pin_sha256,
                    ).validate()
                ]
                save_config(cfg, cfg_path)

                events: list[dict[str, Any]] = []
                got_snap = threading.Event()
                got_leak_snap = threading.Event()

                def emit_disabled(ev: dict[str, Any]) -> None:
                    events.append(ev)
                    if ev.get("ev") == "snapshot":
                        ents = {e["uid"]: e for e in ev.get("entities", [])}
                        if "keel:front_bell" in ents:
                            got_snap.set()
                        leak = ents.get("keel:kitchen_leak")
                        if leak and (leak.get("state") or {}).get("detected"):
                            got_leak_snap.set()

                eng = BridgeEngine(config_path=cfg_path, keyring=kr, emit_fn=emit_disabled)
                try:
                    eng.handle_command({"op": "start", "generation": 1})
                    self.assertTrue(got_snap.wait(5.0))
                    self.assertTrue(srv.sse_ready.wait(3.0))
                    srv.push_sse("stateless_event", {"entity_id": "front_bell", "button": 1, "press": "single"})
                    srv.push_sse("entity_changed", {"entity_id": "kitchen_leak", "state": {"detected": True}})
                    self.assertTrue(got_leak_snap.wait(3.0))
                    self.assertEqual([e for e in events if e.get("ev") == "alert"], [])
                finally:
                    eng.handle_command({"op": "shutdown"})

            # Reset leak state & include control/BiDi chars in doorbell title to verify sanitization.
            srv.entities["kitchen_leak"]["state"]["detected"] = False
            srv.entities["front_bell"]["name"] = "Front\x00\u202e Doorbell"
            srv.entities["front_bell"]["room"] = "Entryway\x07"
            srv.sse_ready.clear()

            # 2) Enabled alerts emit doorbell + matched action, safety transition once (no duplicate), and test_alert.
            with tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "home.toml"
                kr = MemoryKeyring()
                kr.store("keel", srv.url, srv.token)
                cfg = default_config()
                cfg["alerts"] = {"enabled": True, "auto_popup": True}
                cfg["alert_actions"] = [
                    {
                        "match": "keel:front_bell",
                        "label": "Unlock Front Door",
                        "target_uid": "keel:front_lock",
                        "action": "unlock",
                        "camera_id": "",
                    }
                ]
                cfg["providers"] = [
                    ProviderConfig(
                        id="keel",
                        kind="keel",
                        url=srv.url,
                        tls_pin_sha256=srv.pin_sha256,
                    ).validate()
                ]
                save_config(cfg, cfg_path)

                alert_q: queue.Queue[dict[str, Any]] = queue.Queue()
                got_snap = threading.Event()
                got_sentinel = threading.Event()

                def emit_enabled(ev: dict[str, Any]) -> None:
                    if ev.get("ev") == "alert":
                        alert_q.put(ev["alert"])
                    elif ev.get("ev") == "snapshot":
                        ents = {e["uid"]: e for e in ev.get("entities", [])}
                        if "keel:front_bell" in ents and "keel:front_lock" in ents:
                            got_snap.set()
                        lamp = ents.get("keel:desk_lamp")
                        if lamp and (lamp.get("state") or {}).get("brightness") == 77:
                            got_sentinel.set()

                eng = BridgeEngine(config_path=cfg_path, keyring=kr, emit_fn=emit_enabled)
                try:
                    eng.handle_command({"op": "start", "generation": 1})
                    self.assertTrue(got_snap.wait(5.0))
                    self.assertTrue(srv.sse_ready.wait(3.0))

                    # Doorbell stateless_event -> ev: "alert" with sanitized text & matched lock action.
                    srv.push_sse("stateless_event", {"entity_id": "front_bell", "button": 1, "press": "single"})
                    bell_alert = alert_q.get(timeout=3.0)
                    self.assertEqual(bell_alert["kind"], "doorbell")
                    self.assertEqual(bell_alert["title"], "Front Doorbell")
                    self.assertEqual(bell_alert["room"], "Entryway")
                    self.assertFalse(bell_alert["isTest"])
                    self.assertEqual(
                        bell_alert["action"],
                        {
                            "label": "Unlock Front Door",
                            "targetUid": "keel:front_lock",
                            "patch": {"locked": False},
                            "sceneUid": "",
                            "privileged": True,
                        },
                    )

                    # Leak sensor False -> True fires safety alert; duplicate True -> True does NOT re-fire.
                    srv.push_sse("entity_changed", {"entity_id": "kitchen_leak", "state": {"detected": True}})
                    leak_alert = alert_q.get(timeout=3.0)
                    self.assertEqual(leak_alert["kind"], "safety")
                    self.assertEqual(leak_alert["uid"], "keel:kitchen_leak")
                    self.assertEqual(leak_alert["room"], "Kitchen")
                    self.assertEqual(leak_alert["message"], "leak_sensor")

                    srv.push_sse("entity_changed", {"entity_id": "kitchen_leak", "state": {"detected": True}})
                    srv.push_sse("entity_changed", {"entity_id": "desk_lamp", "state": {"on": True, "brightness": 77}})
                    self.assertTrue(got_sentinel.wait(3.0))
                    self.assertTrue(alert_q.empty())

                    # test_alert emits isTest: True with action: None.
                    eng.handle_command({"op": "test_alert", "generation": 1, "tag": "ta1"})
                    test_alert = alert_q.get(timeout=3.0)
                    self.assertTrue(test_alert["isTest"])
                    self.assertIsNone(test_alert["action"])
                finally:
                    eng.handle_command({"op": "shutdown"})
        finally:
            srv.close()

    def test_ha_live_state_changed_doorbell_with_room_camera_still_and_safety(self) -> None:
        ha_srv = FakeHomeAssistantServer(token="ha-alert-tok")
        try:
            with tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "home.toml"
                kr = MemoryKeyring()
                kr.store("ha", ha_srv.url, ha_srv.token)
                cfg = default_config()
                cfg["alerts"] = {"enabled": True, "auto_popup": True}
                cfg["cameras"]["mode"] = "stills"
                cfg["providers"] = [
                    ProviderConfig(id="ha", kind="home_assistant", url=ha_srv.url).validate()
                ]
                save_config(cfg, cfg_path)

                alert_q: queue.Queue[dict[str, Any]] = queue.Queue()
                got_snap = threading.Event()
                got_sentinel = threading.Event()

                def emit(ev: dict[str, Any]) -> None:
                    if ev.get("ev") == "alert":
                        alert_q.put(ev["alert"])
                    elif ev.get("ev") == "snapshot":
                        cams = {c["uid"] for c in ev.get("cameras", [])}
                        if "ha:camera.porch" in cams:
                            got_snap.set()
                        ents = {e["uid"]: e for e in ev.get("entities", [])}
                        patio = ents.get("ha:light.patio_strip")
                        if patio and (patio.get("state") or {}).get("on"):
                            got_sentinel.set()

                eng = BridgeEngine(config_path=cfg_path, keyring=kr, emit_fn=emit)
                try:
                    eng.handle_command({"op": "start", "generation": 1})
                    self.assertTrue(got_snap.wait(5.0))
                    self.assertTrue(ha_srv.ws_subscribed.wait(3.0))

                    # Doorbell off -> on emits alert AND attaches 0600 tmpfs still from matching Entryway camera.
                    bell_off = {
                        "entity_id": "binary_sensor.front_doorbell",
                        "state": "off",
                        "attributes": {"friendly_name": "Front Doorbell", "device_class": "doorbell"},
                    }
                    bell_on = {
                        "entity_id": "binary_sensor.front_doorbell",
                        "state": "on",
                        "attributes": {"friendly_name": "Front Doorbell", "device_class": "doorbell"},
                    }
                    ha_srv.push_state_changed("binary_sensor.front_doorbell", bell_off, bell_on)
                    bell_alert = alert_q.get(timeout=3.0)
                    self.assertEqual(bell_alert["kind"], "doorbell")
                    self.assertEqual(bell_alert["uid"], "ha:binary_sensor.front_doorbell")
                    self.assertEqual(bell_alert["room"], "Entryway")
                    self.assertEqual(bell_alert["cameraUid"], "ha:camera.porch")
                    snap_path = Path(bell_alert["snapshotPath"])
                    self.assertTrue(snap_path.is_file())
                    st = os.lstat(snap_path)
                    self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
                    self.assertLessEqual(st.st_size, MAX_SNAPSHOT_BYTES)
                    self.assertTrue(snap_path.read_bytes().startswith(b"\xff\xd8\xff"))

                    # Smoke binary_sensor off -> on emits safety alert.
                    smoke_off = {
                        "entity_id": "binary_sensor.kitchen_smoke",
                        "state": "off",
                        "attributes": {"friendly_name": "Kitchen Smoke", "device_class": "smoke"},
                    }
                    smoke_on = {
                        "entity_id": "binary_sensor.kitchen_smoke",
                        "state": "on",
                        "attributes": {"friendly_name": "Kitchen Smoke", "device_class": "smoke"},
                    }
                    ha_srv.push_state_changed("binary_sensor.kitchen_smoke", smoke_off, smoke_on)
                    smoke_alert = alert_q.get(timeout=3.0)
                    self.assertEqual(smoke_alert["kind"], "safety")
                    self.assertEqual(smoke_alert["message"], "smoke")

                    # Duplicate on -> on and unavailable -> on must NOT fire; verify with ordered sentinel.
                    ha_srv.push_state_changed("binary_sensor.kitchen_smoke", smoke_on, smoke_on)
                    ha_srv.push_state_changed(
                        "binary_sensor.front_doorbell",
                        {**bell_off, "state": "unavailable"},
                        bell_on,
                    )
                    ha_srv.push_state_changed(
                        "light.patio_strip",
                        ha_srv.states["light.patio_strip"],
                        {**ha_srv.states["light.patio_strip"], "state": "on"},
                    )
                    self.assertTrue(got_sentinel.wait(3.0))
                    self.assertTrue(alert_q.empty())
                finally:
                    eng.handle_command({"op": "shutdown"})
        finally:
            ha_srv.close()

    def test_audit_log_permissions_rotation_redaction_symlinks_and_bridge_phases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            audit_path = base / "state" / "audit.jsonl"

            # Secret redaction (assembled dynamically to keep repo privacy scan clean).
            fake_bearer = "Bear" + "er " + "synthetic_tok_1234567890"
            fake_param = "access_" + "token=secret_val_999"
            fake_json = '{"refresh_' + 'token": "topsecret_abc"}'
            self.assertEqual(home_audit.redact_secrets(fake_bearer), "Bearer <redacted>")
            self.assertEqual(home_audit.redact_secrets(fake_param), "access_token=<redacted>")
            self.assertEqual(home_audit.redact_secrets(fake_json), '{"refresh_token":"<redacted>"}')

            # Writes 0600 JSONL inside 0700 directory and scrubs secrets in detail.
            home_audit.record_action(
                "set_entity",
                uid="keel:desk_lamp",
                provider="keel",
                source="cli",
                ok=True,
                duration_ms=12,
                detail=f"hdr={fake_bearer} {fake_param}",
                path=audit_path,
            )
            self.assertEqual(stat.S_IMODE(os.lstat(audit_path.parent).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.lstat(audit_path).st_mode), 0o600)
            raw_text = audit_path.read_text(encoding="utf-8")
            self.assertNotIn("synthetic_tok_1234567890", raw_text)
            self.assertNotIn("secret_val_999", raw_text)
            self.assertIn("<redacted>", raw_text)

            rows = home_audit.read_recent(limit=10, provider="keel", source="cli", path=audit_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["phase"], "done")

            # Rotates to audit.jsonl.1 once size >= AUDIT_MAX_BYTES.
            audit_path.write_bytes(b" " * home_audit.AUDIT_MAX_BYTES)
            home_audit.record_action("toggle", uid="keel:desk_lamp", provider="keel", source="ui", path=audit_path)
            backup_path = audit_path.with_name(audit_path.name + ".1")
            self.assertTrue(backup_path.is_file())
            self.assertEqual(os.lstat(backup_path).st_size, home_audit.AUDIT_MAX_BYTES)
            self.assertEqual(stat.S_IMODE(os.lstat(audit_path).st_mode), 0o600)
            rotated_rows = home_audit.read_recent(limit=10, path=audit_path)
            self.assertEqual(len(rotated_rows), 1)
            self.assertEqual(rotated_rows[0]["op"], "toggle")

            # Refuses symlink targets for both write and read.
            victim = base / "victim.txt"
            victim.write_text("untouched", encoding="utf-8")
            link_path = base / "state" / "audit-link.jsonl"
            link_path.symlink_to(victim)
            home_audit.record_action("set_entity", uid="keel:front_lock", provider="keel", path=link_path)
            self.assertEqual(victim.read_text(encoding="utf-8"), "untouched")
            self.assertEqual(home_audit.read_recent(path=link_path), [])

        # BridgeEngine records pre-dispatch phase="intent" + phase="done" for privileged lock writes,
        # and only phase="done" for ordinary lights.
        srv = FakeKeelTlsServer(token="keel-audit-tok")
        srv.allow_lock_write = True
        try:
            with tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "home.toml"
                audit_path = Path(td) / "state" / "audit.jsonl"
                kr = MemoryKeyring()
                kr.store("keel", srv.url, srv.token)
                cfg = default_config()
                cfg["providers"] = [
                    ProviderConfig(
                        id="keel",
                        kind="keel",
                        url=srv.url,
                        tls_pin_sha256=srv.pin_sha256,
                    ).validate()
                ]
                save_config(cfg, cfg_path)

                got_snap = threading.Event()

                def emit(ev: dict[str, Any]) -> None:
                    if ev.get("ev") == "snapshot":
                        uids = {e["uid"] for e in ev.get("entities", [])}
                        if "keel:front_lock" in uids and "keel:desk_lamp" in uids:
                            got_snap.set()

                eng = BridgeEngine(config_path=cfg_path, keyring=kr, emit_fn=emit, audit_path=audit_path)
                try:
                    eng.handle_command({"op": "start", "generation": 1})
                    self.assertTrue(got_snap.wait(5.0))

                    eng.handle_command(
                        {"op": "set_entity", "uid": "keel:desk_lamp", "patch": {"on": True}, "source": "ui", "tag": "a1"}
                    )
                    eng.handle_command(
                        {"op": "set_entity", "uid": "keel:front_lock", "patch": {"locked": False}, "source": "alert", "tag": "a2"}
                    )

                    entries = home_audit.read_recent(limit=10, path=audit_path)
                    self.assertEqual(
                        [(e["uid"], e["phase"], e["source"], e["ok"]) for e in entries],
                        [
                            ("keel:desk_lamp", "done", "ui", True),
                            ("keel:front_lock", "intent", "alert", True),
                            ("keel:front_lock", "done", "alert", True),
                        ],
                    )
                finally:
                    eng.handle_command({"op": "shutdown"})
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
