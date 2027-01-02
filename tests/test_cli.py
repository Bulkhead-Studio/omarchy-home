#!/usr/bin/env python3
"""Offline unit and fake-server tests for home_cli.py, bin/omarchy-home, and SKILL.md."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import home_audit  # noqa: E402
import home_cli  # noqa: E402
from home_protocol import (  # noqa: E402
    KeyringStore,
    ProviderConfig,
    default_config,
    load_config,
    save_config,
)
from tests.fake_servers import FakeHomeAssistantServer, FakeKeelTlsServer  # noqa: E402


class MemoryKeyring(KeyringStore):
    def __init__(self) -> None:
        super().__init__(service="omarchy-home-cli-test")
        self._data: dict[tuple[str, str, str], str] = {}

    @staticmethod
    def available() -> bool:
        return True

    def lookup(self, provider_id: str, origin: str, kind: str = "token") -> str | None:
        return self._data.get((provider_id, origin, kind))

    def store(self, provider_id: str, origin: str, secret: str, kind: str = "token") -> None:
        self._data[(provider_id, origin, kind)] = secret

    def clear_provider(self, provider_id: str, origin: str) -> None:
        for k in ("token", "oauth_refresh"):
            self._data.pop((provider_id, origin, k), None)

    def clear_all(self) -> None:
        self._data.clear()


def run_cli(
    argv: list[str],
    *,
    config_path: Path,
    keyring: KeyringStore,
    audit_path: Path,
    stdin_text: str = "",
) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    inp = io.StringIO(stdin_text)
    rc = home_cli.main(
        argv,
        config_path=config_path,
        keyring=keyring,
        audit_path=audit_path,
        stdout=out,
        stderr=err,
        stdin=inp,
    )
    return rc, out.getvalue(), err.getvalue()


class TestDemoModeCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.cfg_path = self.base / "home.toml"
        self.audit_path = self.base / "audit.jsonl"
        self.kr = MemoryKeyring()
        cfg = default_config()
        cfg["demo_mode"] = True
        cfg["cameras"]["mode"] = "scrypted-handoff"
        save_config(cfg, self.cfg_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_inventory_get_set_toggle_scene_guest_mode(self) -> None:
        rc, out, err = run_cli(
            ["inventory", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc, 0, err)
        inv = json.loads(out)
        self.assertTrue(inv["ok"])
        self.assertTrue(inv["demoMode"])
        self.assertGreaterEqual(len(inv["entities"]), 10)
        self.assertGreaterEqual(len(inv["scenes"]), 2)
        self.assertGreaterEqual(len(inv["cameras"]), 2)
        self.assertIn("Office", inv["rooms"])
        self.assertIsNotNone(inv["presence"])
        self.assertTrue(inv["examples"])
        lamp = next(e for e in inv["entities"] if e["uid"] == "demo:office_desk_lamp")
        for key in ("uid", "name", "room", "domain", "reachable", "controllable", "privileged", "state", "capabilities"):
            self.assertIn(key, lamp)

        # Room + domain filtering
        rc_f, out_f, _ = run_cli(
            ["inventory", "--room", "Office", "--domain", "light", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_f, 0)
        filt = json.loads(out_f)
        self.assertEqual([e["uid"] for e in filt["entities"]], ["demo:office_desk_lamp"])

        # Human output works cleanly
        rc_h, out_h, err_h = run_cli(
            ["inventory"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_h, 0, err_h)
        self.assertIn("demo:office_desk_lamp", out_h)

        # get by room+name
        rc_g, out_g, _ = run_cli(
            ["get", "Office Desk Lamp", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_g, 0)
        self.assertEqual(json.loads(out_g)["entity"]["uid"], "demo:office_desk_lamp")

        # set light with bare token + key=value
        rc_s, out_s, _ = run_cli(
            ["set", "demo:office_desk_lamp", "on", "brightness=42", "color_temp=280", "hue=120", "saturation=55", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_s, 0)
        set_data = json.loads(out_s)
        self.assertTrue(set_data["ok"])
        self.assertEqual(set_data["entity"]["state"]["brightness"], 42)
        self.assertEqual(set_data["entity"]["state"]["colorTempMired"], 280)

        # set climate, cover, speaker, fan, valve
        rc_ac, out_ac, _ = run_cli(
            ["set", "Office AC", "mode=cool", "temp=20.5", "fan_speed=75", "swing=true", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_ac, 0)
        ac_st = json.loads(out_ac)["entity"]["state"]
        self.assertEqual(ac_st["targetTempC"], 20.5)
        self.assertEqual(ac_st["fanSpeed"], 75)
        self.assertTrue(ac_st["swing"])

        rc_cov, out_cov, _ = run_cli(
            ["set", "demo:living_shades", "position=30", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_cov, 0)
        self.assertEqual(json.loads(out_cov)["entity"]["state"]["position"], 30)

        rc_mp, out_mp, _ = run_cli(
            ["set", "demo:living_speaker", "pause", "volume=25", "mute=true", "input=TV", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_mp, 0)
        mp_st = json.loads(out_mp)["entity"]["state"]
        self.assertFalse(mp_st["playing"])
        self.assertEqual(mp_st["volume"], 25)
        self.assertTrue(mp_st["muted"])
        self.assertEqual(mp_st["input"], "TV")

        rc_v, out_v, _ = run_cli(
            ["set", "demo:garden_drip", "open", "duration=900", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_v, 0)
        self.assertTrue(json.loads(out_v)["entity"]["state"]["on"])

        # toggle light, fan, cover, speaker
        rc_t, out_t, _ = run_cli(
            ["toggle", "demo:office_desk_lamp", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_t, 0)
        self.assertFalse(json.loads(out_t)["entity"]["state"]["on"])

        rc_tc, out_tc, _ = run_cli(
            ["toggle", "demo:living_shades", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_tc, 0)
        self.assertEqual(json.loads(out_tc)["patch"], {"action": "close"})

        # non-privileged scene
        rc_sc, out_sc, _ = run_cli(
            ["scene", "Focus Work", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_sc, 0)
        self.assertEqual(json.loads(out_sc)["scene"]["uid"], "demo:scene_focus")

        # guest-mode
        rc_gm, out_gm, _ = run_cli(
            ["guest-mode", "on", "--ttl", "60", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_gm, 0)
        gm_data = json.loads(out_gm)
        self.assertTrue(gm_data["active"])
        self.assertEqual(gm_data["ttlMinutes"], 60)

        # Read-only sensor refused
        rc_ro, out_ro, _ = run_cli(
            ["set", "demo:office_temp", "on", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_ro, 1)
        self.assertEqual(json.loads(out_ro)["error"], "readOnly")

    def test_privileged_lock_and_scene_require_yes_and_audit_intent_then_done(self) -> None:
        # Lock set without --yes fails closed with exit 2 and writes NO audit rows
        rc_no, out_no, _ = run_cli(
            ["set", "demo:front_door_lock", "unlock", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_no, 2)
        err_no = json.loads(out_no)
        self.assertFalse(err_no["ok"])
        self.assertEqual(err_no["error"], "confirmationRequired")
        self.assertTrue(err_no["requiresYes"])
        self.assertEqual(home_audit.read_recent(path=self.audit_path), [])

        # Lock toggle without --yes also fails with exit 2
        rc_tno, _, _ = run_cli(
            ["toggle", "demo:front_door_lock", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_tno, 2)

        # Privileged scene without --yes fails with exit 2
        rc_sno, out_sno, _ = run_cli(
            ["scene", "Good Night", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_sno, 2)
        self.assertEqual(json.loads(out_sno)["error"], "confirmationRequired")
        self.assertEqual(home_audit.read_recent(path=self.audit_path), [])

        # Lock unlock WITH --yes succeeds and records intent THEN done
        rc_yes, out_yes, _ = run_cli(
            ["set", "demo:front_door_lock", "unlock", "--yes", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_yes, 0)
        self.assertFalse(json.loads(out_yes)["entity"]["state"]["locked"])

        # Privileged scene WITH --yes succeeds and records intent THEN done
        rc_syes, out_syes, _ = run_cli(
            ["scene", "Good Night", "--yes", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_syes, 0)
        self.assertTrue(json.loads(out_syes)["ok"])

        rows = home_audit.read_recent(limit=20, path=self.audit_path)
        self.assertEqual(len(rows), 4)
        self.assertEqual([(r["phase"], r["op"], r["source"], r["uid"]) for r in rows], [
            ("intent", "set_entity", "cli", "demo:front_door_lock"),
            ("done", "set_entity", "cli", "demo:front_door_lock"),
            ("intent", "activate_scene", "cli", "demo:scene_good_night"),
            ("done", "activate_scene", "cli", "demo:scene_good_night"),
        ])


class TestLiveServersCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.cfg_path = self.base / "home.toml"
        self.audit_path = self.base / "audit.jsonl"
        self.kr = MemoryKeyring()

        self.keel_tok = "keel-cli-secret-99"
        self.ha_tok = "ha-cli-secret-88"
        self.keel_srv = FakeKeelTlsServer(token=self.keel_tok)
        self.keel_srv.allow_lock_write = True
        self.keel_srv.map_fields = {
            "hk_truth_synced": True,
            "server_status": {"service": "keel", "version": "0.3.0", "bridged_entity_count": 4, "adapter_errors": 0},
        }
        self.ha_srv = FakeHomeAssistantServer(token=self.ha_tok)

        self.kr.store("keel", self.keel_srv.url, self.keel_tok)
        self.kr.store("ha", self.ha_srv.url, self.ha_tok)

        cfg = default_config()
        cfg["providers"] = [
            ProviderConfig(
                id="keel",
                kind="keel",
                url=self.keel_srv.url,
                priority=10,
                tls_pin_sha256=self.keel_srv.pin_sha256,
            ).validate(),
            ProviderConfig(
                id="ha",
                kind="home_assistant",
                url=self.ha_srv.url,
                priority=20,
            ).validate(),
        ]
        save_config(cfg, self.cfg_path)

    def tearDown(self) -> None:
        self.keel_srv.close()
        self.ha_srv.close()
        self._tmp.cleanup()

    def test_hybrid_inventory_set_toggle_scene_guest_mode_and_ambiguous_refusal(self) -> None:
        # Inventory compiles Keel + HA with hm_uuid promotion
        rc, out, err = run_cli(
            ["inventory", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc, 0, err)
        self.assertNotIn(self.keel_tok, out)
        self.assertNotIn(self.ha_tok, out)
        inv = json.loads(out)
        uids = {e["uid"] for e in inv["entities"]}
        self.assertIn("keel:desk_lamp", uids)
        self.assertIn("ha:light.patio_strip", uids)
        self.assertIn("ha:media_player.living_sonos", uids)
        # Promoted HA patio light kept Keel room ("Patio")
        patio = next(e for e in inv["entities"] if e["uid"] == "ha:light.patio_strip")
        self.assertEqual(patio["room"], "Patio")
        self.assertTrue(patio["controllable"])

        # Set Keel lamp
        rc_s, out_s, _ = run_cli(
            ["set", "keel:desk_lamp", "on", "brightness=85", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_s, 0)
        self.assertTrue(self.keel_srv.entities["desk_lamp"]["state"]["on"])
        self.assertEqual(self.keel_srv.entities["desk_lamp"]["state"]["brightness"], 85)
        self.assertNotIn(self.keel_tok, out_s)

        # Toggle Keel lamp off
        rc_t, _, _ = run_cli(
            ["toggle", "keel:desk_lamp", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_t, 0)
        self.assertFalse(self.keel_srv.entities["desk_lamp"]["state"]["on"])

        # Set HA media player volume
        rc_ha, out_ha, _ = run_cli(
            ["set", "ha:media_player.living_sonos", "volume=60", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_ha, 0)
        self.assertNotIn(self.ha_tok, out_ha)
        self.assertEqual(self.ha_srv.service_calls[-1], ("media_player", "volume_set", {"entity_id": "media_player.living_sonos", "volume_level": 0.6}))

        # Toggle privileged Keel lock (refused without --yes, allowed with --yes)
        rc_lno, _, _ = run_cli(
            ["toggle", "keel:front_lock", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_lno, 2)
        self.assertTrue(self.keel_srv.entities["front_lock"]["state"]["locked"])

        rc_lyes, _, _ = run_cli(
            ["toggle", "keel:front_lock", "--yes", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_lyes, 0)
        self.assertFalse(self.keel_srv.entities["front_lock"]["state"]["locked"])

        # Live scene activation
        rc_sc, _, _ = run_cli(
            ["scene", "Focus", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_sc, 0)
        self.assertTrue(self.keel_srv.entities["desk_lamp"]["state"]["on"])

        # Live guest mode
        rc_gm, _, _ = run_cli(
            ["guest-mode", "on", "--ttl", "120", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_gm, 0)
        self.assertTrue(self.keel_srv.guest_mode_active)

        # Ambiguous name refusal
        self.keel_srv.entities["bedroom_lamp"] = {
            "id": "bedroom_lamp",
            "name": "Desk Lamp",
            "room": "Bedroom",
            "kind": "light",
            "bridged_by_keel": True,
            "hm_uuid": "99999999-9999-4999-8999-999999999999",
            "privileged": False,
            "reachable": True,
            "controllable": True,
            "confirmation": "confirmed",
            "capabilities": {"supports_brightness": True},
            "state": {"on": False, "brightness": 10},
        }
        rc_amb, out_amb, _ = run_cli(
            ["get", "Desk Lamp", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_amb, 1)
        amb = json.loads(out_amb)
        self.assertEqual(amb["error"], "ambiguousTarget")
        cand_uids = {c["uid"] for c in amb["candidates"]}
        self.assertEqual(cand_uids, {"keel:desk_lamp", "keel:bedroom_lamp"})

        # Room+name disambiguates cleanly
        rc_ok, out_ok, _ = run_cli(
            ["get", "Bedroom Desk Lamp", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_ok, 0)
        self.assertEqual(json.loads(out_ok)["entity"]["uid"], "keel:bedroom_lamp")

        # Audit filtering by provider & source
        home_audit.record_action("set_entity", uid="ha:test", provider="ha", source="ui", ok=True, path=self.audit_path)
        rc_aud, out_aud, _ = run_cli(
            ["audit", "--provider", "keel", "--source", "cli", "--limit", "10", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_aud, 0)
        aud = json.loads(out_aud)
        self.assertTrue(aud["ok"])
        self.assertGreaterEqual(aud["count"], 4)
        self.assertTrue(all(e["provider"] == "keel" and e["source"] == "cli" for e in aud["entries"]))
        self.assertNotIn(self.keel_tok, out_aud)
        self.assertNotIn(self.ha_tok, out_aud)

    def test_native_hk_only_entity_and_scene_refused(self) -> None:
        # Remove HA provider so Keel's hk:... entity is not promoted
        cfg = load_config(self.cfg_path)
        cfg["providers"] = [p for p in cfg["providers"] if p.id == "keel"]
        save_config(cfg, self.cfg_path)

        rc, out, _ = run_cli(
            ["set", "keel:hk:33333333-3333-4333-8333-333333333333", "on", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["error"], "nativeHkOnly")

        # Native HK-only scene refusal via _cmd_scene
        fake_scene = {
            "uid": "keel:hk_only_scene",
            "providerId": "keel",
            "nativeId": "hk_only_scene",
            "hmUuid": "",
            "name": "Apple Only",
            "executability": "native_hk_only",
            "hasPrivilegedTargets": False,
        }
        with mock.patch.object(home_cli, "_resolve_scene", return_value=fake_scene):
            rc_s, out_s, _ = run_cli(
                ["scene", "Apple Only", "--json"],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
            )
        self.assertEqual(rc_s, 1)
        self.assertEqual(json.loads(out_s)["error"], "nativeHkOnly")

    def test_doctor_healthy_and_failure_cases(self) -> None:
        # Healthy case
        rc, out, err = run_cli(
            ["doctor", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc, 0, err)
        self.assertNotIn(self.keel_tok, out)
        self.assertNotIn(self.ha_tok, out)
        rep = json.loads(out)
        self.assertTrue(rep["ok"])
        by_id = {c["id"]: c for c in rep["checks"]}
        self.assertEqual(by_id["config"]["status"], "ok")
        self.assertEqual(by_id["config"]["mode"], "0600")
        self.assertEqual(by_id["keyring"]["status"], "ok")
        self.assertTrue(all(p["hasCredential"] is True for p in by_id["keyring"]["providers"]))
        self.assertEqual(by_id["tailscale"]["state"], "not-needed")
        self.assertEqual(by_id["provider:keel"]["status"], "ok")
        self.assertEqual(by_id["provider:keel"]["serverStatus"]["version"], "0.3.0")
        self.assertEqual(by_id["provider:ha"]["status"], "ok")
        self.assertFalse(by_id["provider:ha"]["usingLocal"])
        self.assertEqual(by_id["audit"]["path"], str(self.audit_path))

        # Missing credential failure
        empty_kr = MemoryKeyring()
        rc_miss, out_miss, _ = run_cli(
            ["doctor", "--json"],
            config_path=self.cfg_path,
            keyring=empty_kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_miss, 1)
        miss = json.loads(out_miss)
        self.assertFalse(miss["ok"])
        miss_by_id = {c["id"]: c for c in miss["checks"]}
        self.assertEqual(miss_by_id["keyring"]["status"], "fail")
        self.assertEqual(miss_by_id["provider:keel"]["status"], "fail")
        self.assertEqual(miss_by_id["provider:keel"]["error"], "missingCredential")

        # Unreachable server failure
        cfg = load_config(self.cfg_path)
        cfg["providers"] = [
            ProviderConfig(
                id="dead",
                kind="home_assistant",
                url="http://127.0.0.1:1",
                priority=10,
            ).validate()
        ]
        save_config(cfg, self.cfg_path)
        self.kr.store("dead", "http://127.0.0.1:1", "tok-dead")
        rc_dead, out_dead, _ = run_cli(
            ["doctor", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_dead, 1)
        dead_by_id = {c["id"]: c for c in json.loads(out_dead)["checks"]}
        self.assertEqual(dead_by_id["provider:dead"]["status"], "fail")
        self.assertFalse(dead_by_id["provider:dead"]["reachable"])

        # Tailscale *.ts.net provider checks tailscale_status()
        cfg["providers"] = [
            ProviderConfig(
                id="keel_ts",
                kind="keel",
                url="https://keel.your-tailnet.ts.net",
                enabled=False,
            ).validate()
        ]
        save_config(cfg, self.cfg_path)
        with mock.patch.object(home_cli, "tailscale_status", return_value=None):
            rc_ts_fail, out_ts_fail, _ = run_cli(
                ["doctor", "--json"],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
            )
        self.assertEqual(rc_ts_fail, 1)
        ts_by_id = {c["id"]: c for c in json.loads(out_ts_fail)["checks"]}
        self.assertEqual(ts_by_id["tailscale"]["status"], "fail")

        with mock.patch.object(
            home_cli,
            "tailscale_status",
            return_value={"backendState": "Running", "running": True, "selfDns": "workstation.your-tailnet.ts.net"},
        ):
            rc_ts_ok, out_ts_ok, _ = run_cli(
                ["doctor", "--json"],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
            )
        self.assertEqual(rc_ts_ok, 0)
        ts_ok = {c["id"]: c for c in json.loads(out_ts_ok)["checks"]}
        self.assertEqual(ts_ok["tailscale"]["status"], "ok")
        self.assertEqual(ts_ok["tailscale"]["state"], "running")


class TestConnectDiscoverSkillAndWrapper(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.cfg_path = self.base / "home.toml"
        self.audit_path = self.base / "audit.jsonl"
        self.kr = MemoryKeyring()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_connect_tailscale_no_pin_and_lan_ip_requires_pin_and_live_verify(self) -> None:
        ts_secret = "ts-keel-secret-value-42"
        # 1. Keel Tailscale hostname needs NO --tls-pin
        rc_ts, out_ts, err_ts = run_cli(
            [
                "connect",
                "keel",
                "https://keel.your-tailnet.ts.net",
                "--id",
                "keel_ts",
                "--token-stdin",
                "--no-verify",
                "--json",
            ],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
            stdin_text=ts_secret + "\n",
        )
        self.assertEqual(rc_ts, 0, err_ts)
        self.assertNotIn(ts_secret, out_ts)
        self.assertNotIn(ts_secret, err_ts)
        self.assertNotIn(ts_secret, self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(self.cfg_path.lstat().st_mode), 0o600)
        self.assertEqual(self.kr.lookup("keel_ts", "https://keel.your-tailnet.ts.net", "token"), ts_secret)
        data_ts = json.loads(out_ts)
        self.assertTrue(data_ts["ok"])
        self.assertTrue(data_ts["hasCredential"])
        self.assertFalse(data_ts["verified"])

        # 2. Keel LAN IP WITHOUT --tls-pin is rejected
        rc_bad, out_bad, _ = run_cli(
            ["connect", "keel", "https://192.0.2.10:7421", "--token-stdin", "--no-verify", "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
            stdin_text="any-secret\n",
        )
        self.assertEqual(rc_bad, 2)
        self.assertEqual(json.loads(out_bad)["error"], "invalidTlsPin")

        # 3. --token CLI flag is NEVER accepted (--token val or --token=val) and secret is never echoed
        leaked_try = "never-put-secret-in-argv-999"
        for bad_argv in (
            ["connect", "keel", "https://keel.your-tailnet.ts.net", "--token", leaked_try, "--json"],
            ["connect", "keel", "https://keel.your-tailnet.ts.net", f"--token={leaked_try}", "--json"],
        ):
            rc_arg, out_arg, err_arg = run_cli(
                bad_argv,
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
            )
            self.assertEqual(rc_arg, 2)
            self.assertNotIn(leaked_try, out_arg)
            self.assertNotIn(leaked_try, err_arg)
            self.assertEqual(json.loads(out_arg)["error"], "tokenInArgvForbidden")

        # 4. Live connect + verify against FakeKeelTlsServer with pin
        srv = FakeKeelTlsServer(token="live-pin-tok-77")
        try:
            rc_live, out_live, err_live = run_cli(
                [
                    "connect",
                    "keel",
                    srv.url,
                    "--id",
                    "keel_lan",
                    "--name",
                    "Studio Keel",
                    "--tls-pin",
                    srv.pin_sha256,
                    "--token-stdin",
                    "--json",
                ],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
                stdin_text=srv.token + "\n",
            )
            self.assertEqual(rc_live, 0, err_live)
            self.assertNotIn(srv.token, out_live)
            self.assertNotIn(srv.token, self.cfg_path.read_text(encoding="utf-8"))
            live_data = json.loads(out_live)
            self.assertTrue(live_data["verified"])
            self.assertEqual(live_data["verify"]["entityCount"], len(srv.entities))
            self.assertEqual(self.kr.lookup("keel_lan", srv.url, "token"), srv.token)

            # 5. Re-connect same origin with empty stdin keeps credential & skips verify
            rc_upd, out_upd, err_upd = run_cli(
                [
                    "connect",
                    "keel",
                    srv.url,
                    "--id",
                    "keel_lan",
                    "--name",
                    "Renamed Keel",
                    "--tls-pin",
                    srv.pin_sha256,
                    "--json",
                ],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
                stdin_text="",
            )
            self.assertEqual(rc_upd, 0, err_upd)
            upd = json.loads(out_upd)
            self.assertFalse(upd["verified"])
            self.assertTrue(upd["hasCredential"])
            self.assertEqual(upd["provider"]["name"], "Renamed Keel")
            self.assertEqual(self.kr.lookup("keel_lan", srv.url, "token"), srv.token)
        finally:
            srv.close()

        # 6. Home Assistant connect with local_url + trusted_networks
        rc_ha, out_ha, err_ha = run_cli(
            [
                "connect",
                "home_assistant",
                "https://ha.example",
                "--local-url",
                "https://192.0.2.20:8123",
                "--trusted-network",
                "HomeWiFi",
                "--trusted-network",
                "HomeWiFi-5G",
                "--token-stdin",
                "--no-verify",
                "--json",
            ],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
            stdin_text="ha-llat-secret\n",
        )
        self.assertEqual(rc_ha, 0, err_ha)
        self.assertNotIn("ha-llat-secret", out_ha)
        loaded = load_config(self.cfg_path)
        ha_prov = next(p for p in loaded["providers"] if p.id == "ha")
        self.assertEqual(ha_prov.trusted_networks, ["HomeWiFi", "HomeWiFi-5G"])

    def test_discover_and_skill_show_and_install(self) -> None:
        fake_servers: list[dict[str, Any]] = [{"kind": "keel", "name": "Test Home", "url": "https://192.0.2.10:7421"}]
        with mock.patch("bridge.discover_lan_servers", return_value=fake_servers):
            rc_d, out_d, _ = run_cli(
                ["discover", "--json"],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
            )
        self.assertEqual(rc_d, 0)
        self.assertEqual(json.loads(out_d)["servers"], fake_servers)

        # skill show
        rc_sh, out_sh, _ = run_cli(
            ["skill", "show"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_sh, 0)
        self.assertIn("name: omarchy-home", out_sh)
        self.assertIn("omarchy-home inventory --json", out_sh)

        # skill install --dir <tmpdir>
        custom_dir = self.base / "custom-skill"
        rc_in, out_in, err_in = run_cli(
            ["skill", "install", "--dir", str(custom_dir), "--json"],
            config_path=self.cfg_path,
            keyring=self.kr,
            audit_path=self.audit_path,
        )
        self.assertEqual(rc_in, 0, err_in)
        installed_file = custom_dir / "SKILL.md"
        self.assertTrue(installed_file.is_file())
        self.assertIn("name: omarchy-home", installed_file.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(out_in)["installed"], str(installed_file))

        # skill install (default HOME) creates symlinks for existing agent skill dirs
        fake_home = self.base / "fake-home"
        (fake_home / ".claude" / "skills").mkdir(parents=True)
        (fake_home / ".codex" / "skills").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "skills").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HOME": str(fake_home)}):
            rc_h, out_h, err_h = run_cli(
                ["skill", "install", "--json"],
                config_path=self.cfg_path,
                keyring=self.kr,
                audit_path=self.audit_path,
            )
        self.assertEqual(rc_h, 0, err_h)
        res_h = json.loads(out_h)
        expected_dir = fake_home / ".agents" / "skills" / "omarchy-home"
        self.assertTrue((expected_dir / "SKILL.md").is_file())
        self.assertEqual(len(res_h["symlinks"]), 3)
        for rel in (
            ".claude/skills/omarchy-home",
            ".codex/skills/omarchy-home",
            ".gemini/config/skills/omarchy-home",
        ):
            link = fake_home / rel
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), expected_dir.resolve())

    def test_bin_wrapper_direct_and_symlinked_subprocess(self) -> None:
        wrapper = ROOT / "bin" / "omarchy-home"
        self.assertTrue(os.access(wrapper, os.X_OK))

        res_help = subprocess.run([str(wrapper), "help"], capture_output=True, text=True, check=False)
        self.assertEqual(res_help.returncode, 0, res_help.stderr)
        self.assertIn("inventory", res_help.stdout)
        self.assertIn("connect", res_help.stdout)

        # Invoke through a symlink from a different working directory
        link_path = self.base / "omarchy-home"
        link_path.symlink_to(wrapper)
        res_skill = subprocess.run(
            [str(link_path), "skill", "show"],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_skill.returncode, 0, res_skill.stderr)
        self.assertIn("name: omarchy-home", res_skill.stdout)


if __name__ == "__main__":
    unittest.main()
