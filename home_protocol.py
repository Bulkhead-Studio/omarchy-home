#!/usr/bin/env python3
"""Shared canonical protocol, declarative TOML config, keyring, validation, composite
multi-backend merger, and offline Demo adapter for omarchy-home.

Standard library only (Python 3.11+).
INVARIANT: Never serialize or log bearer/OAuth tokens to config files, stdout, or errors.
INVARIANT: Deduplication across providers uses exact Apple Home `hm_uuid` (or explicit
`merge_rules`), never fuzzy display names.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROTOCOL_VERSION = 1
KEYRING_SERVICE = "omarchy-home"
CONFIG_SCHEMA_VERSION = 1

VALID_PROVIDER_KINDS = ("keel", "home_assistant")
VALID_CONNECTION_MODES = ("on-demand", "persistent")
VALID_GROUP_BY = ("favorites", "room", "domain")
VALID_CAMERA_MODES = ("off", "scrypted-handoff", "stills")
VALID_ALERT_ACTIONS = frozenset({"unlock", "lock", "open", "close", "on", "off", "trigger", "scene"})

PRIVILEGED_DOMAINS = frozenset({"lock", "garage_door", "security_system"})
ENVIRONMENTAL_DOMAINS = frozenset(
    {
        "temperature",
        "humidity",
        "co2",
        "air_quality",
        "illuminance",
        "pressure",
    }
)

MAX_ENTITIES = 2000
MAX_SCENES = 400
MAX_CAMERAS = 64
MAX_STR = 120
MAX_NAME = 80
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024

PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
DOMAIN_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class HomeBridgeError(RuntimeError):
    """Structured error carrying a machine-readable error code for QML i18n."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.detail = sanitize_text(message or code, MAX_STR)


def sanitize_text(value: Any, limit: int = MAX_NAME) -> str:
    if value is None:
        return ""
    cleaned = CONTROL_RE.sub(" ", str(value))
    cleaned = " ".join(cleaned.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)] + "…"


def normalize_tls_pin_sha256(raw: str) -> str:
    trimmed = (raw or "").strip()
    if trimmed.lower().startswith("sha256:"):
        trimmed = trimmed[7:]
    hex_only = trimmed.replace(":", "").lower()
    if len(hex_only) != 64 or not all(c in "0123456789abcdef" for c in hex_only):
        raise HomeBridgeError(
            "invalidTlsPin",
            "tls_pin_sha256 must be 64 hex characters (optional sha256: prefix)",
        )
    return hex_only


def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower().strip("[]")
    if h in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def is_ip_literal(host: str) -> bool:
    h = (host or "").strip().strip("[]")
    if not h:
        return False
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


def is_tailscale_host(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    return h.endswith(".ts.net") and len(h) > 7


def tailscale_status() -> dict[str, Any] | None:
    """Passively inspect local Tailscale daemon status (returns None when unavailable)."""
    if not shutil.which("tailscale"):
        return None
    try:
        res = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        import json as _json

        data = _json.loads(res.stdout)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    self_node = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    dns = sanitize_text(str(self_node.get("DNSName") or "").rstrip("."), 120)
    return {
        "backendState": sanitize_text(data.get("BackendState") or "", 32),
        "running": str(data.get("BackendState") or "") == "Running",
        "selfDns": dns,
    }


def validate_resolved_ip(ip_str: str, *, require_loopback: bool = False) -> None:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise HomeBridgeError("invalidUrl", f"invalid IP address: {ip_str}") from exc
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        raise HomeBridgeError("blockedHost", f"destination IP {ip} is blocked")
    if require_loopback and not ip.is_loopback:
        raise HomeBridgeError(
            "plaintextForbidden",
            "cleartext http:// is allowed only for loopback addresses",
        )


def normalize_origin(url: str) -> tuple[str, bool, bool]:
    """Validate an http(s) base URL and return (normalized_origin, is_plain_http, is_loopback)."""
    raw = (url or "").strip()
    if not raw or len(raw) > 256:
        raise HomeBridgeError("invalidUrl", "server URL is empty or too long")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise HomeBridgeError("invalidUrl", "URL must start with https:// or http://")
    if not parsed.hostname:
        raise HomeBridgeError("invalidUrl", "URL is missing a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise HomeBridgeError("invalidUrl", "URL must not contain embedded credentials")
    if parsed.query or parsed.fragment:
        raise HomeBridgeError("invalidUrl", "URL must not contain query parameters or fragments")
    if parsed.path not in ("", "/"):
        raise HomeBridgeError("invalidUrl", "URL must be a server origin without a subpath")
    try:
        port = parsed.port
    except ValueError as exc:
        raise HomeBridgeError("invalidUrl", "invalid port number") from exc
    host = parsed.hostname.lower()
    default_port = 443 if scheme == "https" else 80
    effective_port = port if port is not None else default_port
    host_fmt = f"[{host}]" if ":" in host else host
    origin = f"{scheme}://{host_fmt}:{effective_port}" if port is not None else f"{scheme}://{host_fmt}"
    return origin, (scheme == "http"), is_loopback_host(host)


def is_valid_provider_id(pid: str) -> bool:
    return bool(PROVIDER_ID_RE.match((pid or "").strip()))


def xdg_config_home() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".config"


def xdg_state_home() -> Path:
    raw = os.environ.get("XDG_STATE_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".local" / "state"


def default_config_path() -> Path:
    return xdg_config_home() / "omarchy" / "home.toml"


def default_audit_path() -> Path:
    return xdg_state_home() / "omarchy-home" / "audit.jsonl"


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if base:
        target = Path(base) / "omarchy-home"
    else:
        target = Path(tempfile.gettempdir()) / f"omarchy-home-{os.getuid()}"
    ensure_private_dir(target)
    return target


def ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise HomeBridgeError("ioError", "refusing to follow symlinked runtime directory")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.lstat()
    if st.st_uid != os.getuid():
        raise HomeBridgeError("ioError", "runtime directory is not owned by current user")
    os.chmod(path, 0o700)


def write_private_bytes(path: Path, data: bytes, *, private_parent: bool = False) -> None:
    if private_parent:
        ensure_private_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise HomeBridgeError("ioError", "refusing to write through symlink")
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _clean_str_list(raw: Any, *, limit: int = 128, max_len: int = 96) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        val = sanitize_text(item, max_len).strip()
        if not val or val in seen:
            continue
        seen.add(val)
        out.append(val)
        if len(out) >= limit:
            break
    return out


def _clean_domain_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        slug = str(item or "").strip().lower()
        if DOMAIN_SLUG_RE.match(slug) and slug not in out:
            out.append(slug)
    return out


@dataclass
class ProviderConfig:
    id: str
    kind: str
    url: str
    enabled: bool = True
    priority: int = 50
    name: str = ""
    tls_pin_sha256: str = ""
    local_url: str = ""
    trusted_networks: list[str] = field(default_factory=list)
    allow_plaintext: bool = False
    auth_mode: str = "token"  # "token" | "oauth"
    include_domains: list[str] = field(default_factory=list)
    exclude_domains: list[str] = field(default_factory=list)
    exclude_entities: list[str] = field(default_factory=list)

    def validate(self) -> "ProviderConfig":
        pid = (self.id or "").strip().lower()
        if not is_valid_provider_id(pid):
            raise HomeBridgeError("invalidConfig", f"invalid provider id: {self.id!r}")
        if self.kind not in VALID_PROVIDER_KINDS:
            raise HomeBridgeError("invalidConfig", f"unsupported provider kind: {self.kind!r}")
        origin, is_plain, is_loopback = normalize_origin(self.url)
        pin = ""
        if self.tls_pin_sha256.strip():
            pin = normalize_tls_pin_sha256(self.tls_pin_sha256)
        if self.kind == "keel" and is_plain and not is_loopback:
            raise HomeBridgeError(
                "plaintextForbidden",
                "Keel cleartext http:// is allowed only on loopback; use pinned LAN https:// (:7421) or Tailscale HTTPS (*.ts.net)",
            )
        if self.kind == "keel" and not is_plain and not pin:
            host = (urlparse(origin).hostname or "").strip().lower()
            if is_ip_literal(host):
                raise HomeBridgeError(
                    "invalidTlsPin",
                    "Keel IP https:// requires a 64-hex ADR-056 tls_pin_sha256; omit pin only for Tailscale (*.ts.net) or CA-signed HTTPS hostnames",
                )
        if self.kind == "home_assistant" and is_plain and not is_loopback and not self.allow_plaintext:
            raise HomeBridgeError(
                "plaintextForbidden",
                "Home Assistant http:// requires explicit allow_plaintext opt-in",
            )
        local_origin = ""
        if self.local_url.strip():
            local_origin, local_plain, local_loopback = normalize_origin(self.local_url)
            if self.kind == "home_assistant" and local_plain and not local_loopback and not self.allow_plaintext:
                raise HomeBridgeError(
                    "plaintextForbidden",
                    "Home Assistant local_url http:// requires explicit allow_plaintext opt-in",
                )
        priority = max(0, min(999, int(self.priority)))
        auth_mode = self.auth_mode if self.auth_mode in ("token", "oauth") else "token"
        if self.kind == "keel":
            auth_mode = "token"
        return ProviderConfig(
            id=pid,
            kind=self.kind,
            url=origin,
            enabled=bool(self.enabled),
            priority=priority,
            name=sanitize_text(self.name or pid, 60),
            tls_pin_sha256=pin,
            local_url=local_origin,
            trusted_networks=_clean_str_list(self.trusted_networks, limit=16, max_len=64),
            allow_plaintext=bool(self.allow_plaintext),
            auth_mode=auth_mode,
            include_domains=_clean_domain_list(self.include_domains),
            exclude_domains=_clean_domain_list(self.exclude_domains),
            exclude_entities=_clean_str_list(self.exclude_entities, limit=256, max_len=120),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "enabled": self.enabled,
            "priority": self.priority,
            "url": self.url,
            "tlsPinSha256": self.tls_pin_sha256,
            "localUrl": self.local_url,
            "trustedNetworks": list(self.trusted_networks),
            "allowPlaintext": self.allow_plaintext,
            "authMode": self.auth_mode,
            "includeDomains": list(self.include_domains),
            "excludeDomains": list(self.exclude_domains),
            "excludeEntities": list(self.exclude_entities),
        }


def default_config() -> dict[str, Any]:
    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "connection_mode": "on-demand",
        "group_by": "room",
        "demo_mode": False,
        "favorites": [],
        "hidden_entities": [],
        "bar_pinned_entities": [],
        "cameras": {
            "mode": "off",
            "refresh_seconds": 5,
        },
        "alerts": {
            "enabled": False,
            "auto_popup": True,
        },
        "alert_actions": [],
        "providers": [],
        "merge_rules": [],
    }


def _parse_provider_raw(item: dict[str, Any]) -> ProviderConfig:
    return ProviderConfig(
        id=str(item.get("id") or ""),
        kind=str(item.get("kind") or ""),
        url=str(item.get("url") or ""),
        enabled=bool(item.get("enabled", True)),
        priority=int(item.get("priority", 50)),
        name=str(item.get("name") or ""),
        tls_pin_sha256=str(item.get("tls_pin_sha256") or item.get("tlsPinSha256") or ""),
        local_url=str(item.get("local_url") or item.get("localUrl") or ""),
        trusted_networks=list(item.get("trusted_networks") or item.get("trustedNetworks") or []),
        allow_plaintext=bool(item.get("allow_plaintext", item.get("allowPlaintext", False))),
        auth_mode=str(item.get("auth_mode") or item.get("authMode") or "token"),
        include_domains=list(item.get("include_domains") or item.get("includeDomains") or []),
        exclude_domains=list(item.get("exclude_domains") or item.get("excludeDomains") or []),
        exclude_entities=list(item.get("exclude_entities") or item.get("excludeEntities") or []),
    ).validate()


def load_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or default_config_path()
    cfg = default_config()
    if not cfg_path.is_file():
        return cfg
    if cfg_path.is_symlink():
        raise HomeBridgeError("ioError", "refusing to follow symlinked config file")
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return cfg
    conn = str(raw.get("connection_mode", "on-demand"))
    cfg["connection_mode"] = conn if conn in VALID_CONNECTION_MODES else "on-demand"
    grp = str(raw.get("group_by", "room"))
    cfg["group_by"] = grp if grp in VALID_GROUP_BY else "room"
    cfg["demo_mode"] = bool(raw.get("demo_mode", False))
    cfg["favorites"] = _clean_str_list(raw.get("favorites", []), limit=256, max_len=128)
    cfg["hidden_entities"] = _clean_str_list(raw.get("hidden_entities", []), limit=512, max_len=128)
    cfg["bar_pinned_entities"] = _clean_str_list(raw.get("bar_pinned_entities", []), limit=4, max_len=128)

    cam_raw = raw.get("cameras", {})
    if isinstance(cam_raw, dict):
        mode = str(cam_raw.get("mode", "off"))
        cfg["cameras"]["mode"] = mode if mode in VALID_CAMERA_MODES else "off"
        refresh = int(cam_raw.get("refresh_seconds", 5))
        cfg["cameras"]["refresh_seconds"] = max(2, min(60, refresh))

    alerts_raw = raw.get("alerts", {})
    if isinstance(alerts_raw, dict):
        cfg["alerts"]["enabled"] = bool(alerts_raw.get("enabled", False))
        cfg["alerts"]["auto_popup"] = bool(alerts_raw.get("auto_popup", True))

    alert_actions: list[dict[str, str]] = []
    for a_raw in raw.get("alert_actions", []):
        if not isinstance(a_raw, dict):
            continue
        match = sanitize_text(a_raw.get("match", ""), 128).strip()
        target_uid = sanitize_text(a_raw.get("target_uid", ""), 128).strip()
        action = str(a_raw.get("action", "")).strip().lower()
        label = sanitize_text(a_raw.get("label", ""), 60).strip()
        camera_id = sanitize_text(a_raw.get("camera_id", ""), 64).strip()
        if not match or (action and action not in VALID_ALERT_ACTIONS):
            continue
        if not target_uid and not camera_id:
            continue
        alert_actions.append(
            {
                "match": match,
                "label": label,
                "target_uid": target_uid,
                "action": action,
                "camera_id": camera_id,
            }
        )
    cfg["alert_actions"] = alert_actions[:64]

    providers: list[ProviderConfig] = []
    seen_ids: set[str] = set()
    for p_raw in raw.get("providers", []):
        if not isinstance(p_raw, dict):
            continue
        p = _parse_provider_raw(p_raw)
        if p.id in seen_ids:
            raise HomeBridgeError("invalidConfig", f"duplicate provider id: {p.id}")
        seen_ids.add(p.id)
        providers.append(p)
    providers.sort(key=lambda item: (item.priority, item.id))
    cfg["providers"] = providers

    merge_rules: list[dict[str, str]] = []
    for m_raw in raw.get("merge_rules", []):
        if not isinstance(m_raw, dict):
            continue
        primary = sanitize_text(m_raw.get("primary", ""), 128)
        secondary = sanitize_text(m_raw.get("secondary", ""), 128)
        if primary and secondary and primary != secondary:
            merge_rules.append({"primary": primary, "secondary": secondary})
    cfg["merge_rules"] = merge_rules[:128]
    return cfg


def _toml_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def serialize_config_toml(cfg: dict[str, Any]) -> str:
    """Deterministic TOML serializer for ~/.config/omarchy/home.toml (zero secrets)."""
    lines: list[str] = [
        "# Omarchy Home — declarative local-first configuration (secrets stay in keyring)",
        f"schema_version = {CONFIG_SCHEMA_VERSION}",
        f"connection_mode = {_toml_str(cfg.get('connection_mode', 'on-demand'))}",
        f"group_by = {_toml_str(cfg.get('group_by', 'room'))}",
        f"demo_mode = {'true' if cfg.get('demo_mode') else 'false'}",
    ]
    if cfg.get("favorites"):
        lines.append(f"favorites = {_toml_list(cfg['favorites'])}")
    if cfg.get("hidden_entities"):
        lines.append(f"hidden_entities = {_toml_list(cfg['hidden_entities'])}")
    if cfg.get("bar_pinned_entities"):
        lines.append(f"bar_pinned_entities = {_toml_list(cfg['bar_pinned_entities'])}")

    cam = cfg.get("cameras") or {}
    lines.extend(
        [
            "",
            "[cameras]",
            f"mode = {_toml_str(cam.get('mode', 'off'))}",
            f"refresh_seconds = {int(cam.get('refresh_seconds', 5))}",
        ]
    )

    alerts = cfg.get("alerts") or {}
    if alerts.get("enabled") or alerts.get("auto_popup") is False:
        lines.extend(
            [
                "",
                "[alerts]",
                f"enabled = {'true' if alerts.get('enabled') else 'false'}",
                f"auto_popup = {'true' if alerts.get('auto_popup', True) else 'false'}",
            ]
        )

    for aa in cfg.get("alert_actions") or []:
        lines.extend(["", "[[alert_actions]]", f"match = {_toml_str(aa['match'])}"])
        if aa.get("label"):
            lines.append(f"label = {_toml_str(aa['label'])}")
        if aa.get("target_uid"):
            lines.append(f"target_uid = {_toml_str(aa['target_uid'])}")
        if aa.get("action"):
            lines.append(f"action = {_toml_str(aa['action'])}")
        if aa.get("camera_id"):
            lines.append(f"camera_id = {_toml_str(aa['camera_id'])}")

    for p in cfg.get("providers") or []:
        prov = p if isinstance(p, ProviderConfig) else _parse_provider_raw(p)
        lines.extend(
            [
                "",
                "[[providers]]",
                f"id = {_toml_str(prov.id)}",
                f"kind = {_toml_str(prov.kind)}",
                f"name = {_toml_str(prov.name)}",
                f"enabled = {'true' if prov.enabled else 'false'}",
                f"priority = {prov.priority}",
                f"url = {_toml_str(prov.url)}",
            ]
        )
        if prov.tls_pin_sha256:
            lines.append(f"tls_pin_sha256 = {_toml_str(prov.tls_pin_sha256)}")
        if prov.local_url:
            lines.append(f"local_url = {_toml_str(prov.local_url)}")
        if prov.trusted_networks:
            lines.append(f"trusted_networks = {_toml_list(prov.trusted_networks)}")
        if prov.allow_plaintext:
            lines.append("allow_plaintext = true")
        if prov.kind == "home_assistant" and prov.auth_mode != "token":
            lines.append(f"auth_mode = {_toml_str(prov.auth_mode)}")
        if prov.include_domains:
            lines.append(f"include_domains = {_toml_list(prov.include_domains)}")
        if prov.exclude_domains:
            lines.append(f"exclude_domains = {_toml_list(prov.exclude_domains)}")
        if prov.exclude_entities:
            lines.append(f"exclude_entities = {_toml_list(prov.exclude_entities)}")

    for rule in cfg.get("merge_rules") or []:
        lines.extend(
            [
                "",
                "[[merge_rules]]",
                f"primary = {_toml_str(rule['primary'])}",
                f"secondary = {_toml_str(rule['secondary'])}",
            ]
        )

    return "\n".join(lines) + "\n"


def save_config(cfg: dict[str, Any], path: Path | None = None) -> Path:
    cfg_path = path or default_config_path()
    # Validate round-trip before writing.
    text = serialize_config_toml(cfg)
    tomllib.loads(text)
    write_private_bytes(cfg_path, text.encode("utf-8"), private_parent=False)
    return cfg_path


def config_for_ui(cfg: dict[str, Any], keyring: "KeyringStore") -> dict[str, Any]:
    providers_ui = []
    for p in cfg.get("providers") or []:
        prov = p if isinstance(p, ProviderConfig) else _parse_provider_raw(p)
        d = prov.to_dict()
        d["hasCredential"] = keyring.has_secret(prov.id, prov.url)
        providers_ui.append(d)
    return {
        "schemaVersion": CONFIG_SCHEMA_VERSION,
        "connectionMode": cfg.get("connection_mode", "on-demand"),
        "groupBy": cfg.get("group_by", "room"),
        "demoMode": bool(cfg.get("demo_mode", False)),
        "favorites": list(cfg.get("favorites") or []),
        "hiddenEntities": list(cfg.get("hidden_entities") or []),
        "barPinnedEntities": list(cfg.get("bar_pinned_entities") or []),
        "cameras": {
            "mode": (cfg.get("cameras") or {}).get("mode", "off"),
            "refreshSeconds": int((cfg.get("cameras") or {}).get("refresh_seconds", 5)),
        },
        "alerts": {
            "enabled": bool((cfg.get("alerts") or {}).get("enabled", False)),
            "autoPopup": bool((cfg.get("alerts") or {}).get("auto_popup", True)),
        },
        "providers": providers_ui,
    }


class KeyringStore:
    """Desktop keyring wrapper via secret-tool (origin-scoped, stdin-only)."""

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self.service = service

    @staticmethod
    def available() -> bool:
        return bool(shutil.which("secret-tool"))

    def lookup(self, provider_id: str, origin: str, kind: str = "token") -> str | None:
        if not self.available():
            return None
        res = subprocess.run(
            [
                "secret-tool",
                "lookup",
                "service",
                self.service,
                "provider",
                provider_id,
                "origin",
                origin,
                "kind",
                kind,
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if res.returncode != 0:
            return None
        val = res.stdout.strip()
        return val or None

    def has_secret(self, provider_id: str, origin: str) -> bool:
        return bool(self.lookup(provider_id, origin, "token") or self.lookup(provider_id, origin, "oauth_refresh"))

    def store(self, provider_id: str, origin: str, secret: str, kind: str = "token") -> None:
        if not self.available():
            raise HomeBridgeError("noKeyring", "secret-tool (libsecret) is not installed")
        label = f"Omarchy Home ({provider_id} @ {origin})"
        res = subprocess.run(
            [
                "secret-tool",
                "store",
                f"--label={label}",
                "service",
                self.service,
                "provider",
                provider_id,
                "origin",
                origin,
                "kind",
                kind,
            ],
            input=secret,
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if res.returncode != 0:
            raise HomeBridgeError("keyringError", "failed to save credential in desktop keyring")

    def clear_provider(self, provider_id: str, origin: str) -> None:
        if not self.available():
            return
        for kind in ("token", "oauth_refresh"):
            subprocess.run(
                [
                    "secret-tool",
                    "clear",
                    "service",
                    self.service,
                    "provider",
                    provider_id,
                    "origin",
                    origin,
                    "kind",
                    kind,
                ],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )

    def clear_all(self) -> None:
        if not self.available():
            return
        subprocess.run(
            ["secret-tool", "clear", "service", self.service],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )


def filter_entity_for_provider(entity: dict[str, Any], provider: ProviderConfig) -> bool:
    domain = str(entity.get("domain") or "").lower()
    native_id = str(entity.get("nativeId") or "")
    uid = str(entity.get("uid") or "")
    if native_id in provider.exclude_entities or uid in provider.exclude_entities:
        return False
    if provider.include_domains and domain not in provider.include_domains:
        return False
    if provider.exclude_domains and domain in provider.exclude_domains:
        return False
    return True


def _room_readings_from_entities(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_room: dict[str, dict[str, Any]] = {}
    for ent in entities:
        dom = ent.get("domain")
        if dom not in ENVIRONMENTAL_DOMAINS:
            continue
        room = ent.get("room") or "Other"
        st = ent.get("state") or {}
        val = st.get("value")
        if val is None or not ent.get("reachable", True):
            continue
        bucket = by_room.setdefault(room, {"room": room, "readings": []})
        bucket["readings"].append(
            {
                "uid": ent["uid"],
                "domain": dom,
                "label": ent["name"],
                "value": val,
                "unit": (ent.get("capabilities") or {}).get("unit") or st.get("unit") or "",
            }
        )
    result = list(by_room.values())
    result.sort(key=lambda item: item["room"].lower())
    return result


class CompositeRegistry:
    """Priority-ordered multi-backend merger with exact hm_uuid dedup & native_hk_only promotion."""

    def __init__(self, providers: list[ProviderConfig], merge_rules: list[dict[str, str]] | None = None) -> None:
        self.providers = sorted(providers, key=lambda p: (p.priority, p.id))
        self.provider_map = {p.id: p for p in self.providers}
        self.merge_rules = list(merge_rules or [])
        self._snapshots: dict[str, dict[str, Any]] = {}

    def update_provider_snapshot(self, provider_id: str, snapshot: dict[str, Any]) -> None:
        self._snapshots[provider_id] = snapshot

    def apply_entity_update(self, provider_id: str, entity: dict[str, Any]) -> None:
        snap = self._snapshots.setdefault(
            provider_id,
            {"entities": [], "scenes": [], "cameras": [], "rooms": [], "presence": None},
        )
        ent_list = snap.setdefault("entities", [])
        uid = entity.get("uid")
        for idx, existing in enumerate(ent_list):
            if existing.get("uid") == uid:
                ent_list[idx] = entity
                return
        ent_list.append(entity)

    def apply_camera_update(self, provider_id: str, camera: dict[str, Any]) -> None:
        snap = self._snapshots.setdefault(
            provider_id,
            {"entities": [], "scenes": [], "cameras": [], "rooms": [], "presence": None},
        )
        cam_list = snap.setdefault("cameras", [])
        uid = camera.get("uid")
        for idx, existing in enumerate(cam_list):
            if existing.get("uid") == uid:
                cam_list[idx] = camera
                return
        cam_list.append(camera)

    def find_provider_entity(self, provider_id: str, native_id: str) -> dict[str, Any] | None:
        snap = self._snapshots.get(provider_id)
        if not snap:
            return None
        for ent in snap.get("entities") or []:
            if ent.get("nativeId") == native_id:
                return dict(ent)
        return None

    def remove_provider_snapshot(self, provider_id: str) -> None:
        self._snapshots.pop(provider_id, None)

    def compile(self, *, camera_mode: str = "off") -> dict[str, Any]:
        # Build explicit merge alias map: secondary_uid -> primary_uid
        secondary_to_primary = {
            r["secondary"]: r["primary"] for r in self.merge_rules if r.get("primary") and r.get("secondary")
        }

        merged_entities: list[dict[str, Any]] = []
        by_uid: dict[str, int] = {}
        by_hm_uuid: dict[str, int] = {}
        merged_scenes: list[dict[str, Any]] = []
        seen_scene_hm: set[str] = set()
        seen_scene_uid: set[str] = set()
        merged_cameras: list[dict[str, Any]] = []
        seen_cam_hm: set[str] = set()
        rooms_set: set[str] = set()
        presence: dict[str, Any] | None = None

        for prov in self.providers:
            if not prov.enabled:
                continue
            snap = self._snapshots.get(prov.id)
            if not snap:
                continue

            for room_name in snap.get("rooms") or []:
                clean_room = sanitize_text(room_name, 60)
                if clean_room:
                    rooms_set.add(clean_room)

            if presence is None and isinstance(snap.get("presence"), dict):
                presence = dict(snap["presence"])
                presence["providerId"] = prov.id

            for raw_ent in snap.get("entities") or []:
                if not filter_entity_for_provider(raw_ent, prov):
                    continue
                ent = dict(raw_ent)
                uid = str(ent["uid"])
                hm = str(ent.get("hmUuid") or "").strip().lower()

                # Check explicit merge_rule or exact hm_uuid collision against higher-priority entity.
                existing_idx: int | None = None
                if uid in secondary_to_primary and secondary_to_primary[uid] in by_uid:
                    existing_idx = by_uid[secondary_to_primary[uid]]
                elif hm and hm in by_hm_uuid:
                    existing_idx = by_hm_uuid[hm]

                if existing_idx is not None:
                    winner = merged_entities[existing_idx]
                    # Promote lower-priority controllable entity over a native_hk_only Keel placeholder
                    # while preserving Apple Home structural truth (room/name/zone/hmUuid).
                    if (not winner.get("controllable")) and ent.get("controllable"):
                        promoted = dict(ent)
                        if winner.get("room"):
                            promoted["room"] = winner["room"]
                        if winner.get("zone"):
                            promoted["zone"] = winner["zone"]
                        if winner.get("name"):
                            promoted["name"] = winner["name"]
                        if winner.get("hmUuid"):
                            promoted["hmUuid"] = winner["hmUuid"]
                        promoted["metadataSource"] = winner.get("providerId", "")
                        merged_entities[existing_idx] = promoted
                        by_uid[promoted["uid"]] = existing_idx
                    continue

                if len(merged_entities) >= MAX_ENTITIES:
                    break
                idx = len(merged_entities)
                merged_entities.append(ent)
                by_uid[uid] = idx
                if hm:
                    by_hm_uuid[hm] = idx
                if ent.get("room"):
                    rooms_set.add(ent["room"])

            for raw_scene in snap.get("scenes") or []:
                if len(merged_scenes) >= MAX_SCENES:
                    break
                sc = dict(raw_scene)
                sc_uid = str(sc.get("uid") or "")
                sc_hm = str(sc.get("hmUuid") or "").strip().lower()
                if sc_uid in seen_scene_uid or (sc_hm and sc_hm in seen_scene_hm):
                    continue
                seen_scene_uid.add(sc_uid)
                if sc_hm:
                    seen_scene_hm.add(sc_hm)
                merged_scenes.append(sc)

            for raw_cam in snap.get("cameras") or []:
                if len(merged_cameras) >= MAX_CAMERAS:
                    break
                cam = dict(raw_cam)
                cam_kind = cam.get("cameraSource") or prov.kind
                if camera_mode == "off":
                    continue
                if camera_mode == "scrypted-handoff" and cam_kind != "keel":
                    continue
                if camera_mode == "stills" and cam_kind != "home_assistant":
                    continue
                cam_hm = str(cam.get("hmUuid") or "").strip().lower()
                if cam_hm and cam_hm in seen_cam_hm:
                    continue
                if cam_hm:
                    seen_cam_hm.add(cam_hm)
                merged_cameras.append(cam)

        merged_entities.sort(key=lambda e: ((e.get("room") or "zzz").lower(), (e.get("name") or "").lower()))
        merged_scenes.sort(key=lambda s: (s.get("name") or "").lower())
        merged_cameras.sort(key=lambda c: ((c.get("room") or "zzz").lower(), (c.get("name") or "").lower()))
        rooms = sorted(rooms_set, key=str.lower)

        return {
            "entities": merged_entities,
            "scenes": merged_scenes,
            "cameras": merged_cameras,
            "rooms": rooms,
            "roomReadings": _room_readings_from_entities(merged_entities),
            "presence": presence,
        }


class DemoAdapter:
    """Offline deterministic fake house covering Keel + HA parity domains without any server."""

    PROVIDER_ID = "demo"

    def __init__(self) -> None:
        self._entities: dict[str, dict[str, Any]] = {}
        self._scenes: list[dict[str, Any]] = []
        self._cameras: list[dict[str, Any]] = []
        self._presence: dict[str, Any] = {}
        self._reset()

    def _reset(self) -> None:
        items = [
            {
                "uid": "demo:office_desk_lamp",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "office_desk_lamp",
                "hmUuid": "00000000-0000-4000-8000-000000000001",
                "domain": "light",
                "rawKind": "light",
                "displayAs": "light",
                "name": "Desk Lamp",
                "room": "Office",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {
                    "supportsBrightness": True,
                    "supportsColor": True,
                    "supportsColorTemp": True,
                    "minMired": 153,
                    "maxMired": 500,
                    "adaptiveLighting": True,
                },
                "state": {"on": True, "brightness": 78, "colorTempMired": 310, "hue": 36, "saturation": 22},
            },
            {
                "uid": "demo:office_ac",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "office_ac",
                "hmUuid": "00000000-0000-4000-8000-000000000002",
                "domain": "climate",
                "rawKind": "heater_cooler",
                "displayAs": "climate",
                "name": "Office AC",
                "room": "Office",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {
                    "minC": 16.0,
                    "maxC": 30.0,
                    "tempStep": 0.5,
                    "hvacModes": ["off", "cool", "heat", "auto"],
                    "supportsSwing": True,
                    "supportsFanSpeed": True,
                    "fanModes": ["auto", "low", "medium", "high"],
                    "powerModel": "separate_active",
                },
                "state": {
                    "on": True,
                    "mode": "cool",
                    "currentTempC": 23.4,
                    "targetTempC": 22.0,
                    "swing": False,
                    "fanSpeed": 60,
                },
            },
            {
                "uid": "demo:office_temp",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "office_temp",
                "domain": "temperature",
                "rawKind": "temperature_sensor",
                "displayAs": "temperature",
                "name": "Office Temp",
                "room": "Office",
                "reachable": True,
                "controllable": False,
                "readOnly": True,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"unit": "°C"},
                "state": {"value": 23.4, "unit": "°C"},
            },
            {
                "uid": "demo:office_humidity",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "office_humidity",
                "domain": "humidity",
                "rawKind": "humidity_sensor",
                "displayAs": "humidity",
                "name": "Office Humidity",
                "room": "Office",
                "reachable": True,
                "controllable": False,
                "readOnly": True,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"unit": "%"},
                "state": {"value": 46, "unit": "%"},
            },
            {
                "uid": "demo:living_ceiling",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "living_ceiling",
                "hmUuid": "00000000-0000-4000-8000-000000000003",
                "domain": "light",
                "rawKind": "light",
                "displayAs": "light",
                "name": "Ceiling Lights",
                "room": "Living Room",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"supportsBrightness": True, "supportsColorTemp": True, "minMired": 153, "maxMired": 454},
                "state": {"on": True, "brightness": 55, "colorTempMired": 340},
            },
            {
                "uid": "demo:living_shades",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "living_shades",
                "domain": "cover",
                "rawKind": "window_covering",
                "displayAs": "window_covering",
                "name": "Balcony Shades",
                "room": "Living Room",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"supportsPosition": True, "supportsStop": True},
                "state": {"open": True, "position": 75},
            },
            {
                "uid": "demo:living_speaker",
                "providerId": "demo",
                "providerKind": "home_assistant",
                "nativeId": "media_player.living_room",
                "domain": "media_player",
                "rawKind": "media_player",
                "displayAs": "media_player",
                "name": "Living Speaker",
                "room": "Living Room",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"supportsVolume": True, "supportsMute": True, "supportsPlayback": True, "inputs": ["AirPlay", "TV"]},
                "state": {"playing": True, "mediaTitle": "Ambient Study", "volume": 42, "muted": False, "input": "AirPlay"},
            },
            {
                "uid": "demo:front_door_lock",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "front_door_lock",
                "domain": "lock",
                "rawKind": "lock",
                "displayAs": "lock",
                "name": "Front Door",
                "room": "Entryway",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": True,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {},
                "state": {"locked": True},
            },
            {
                "uid": "demo:garden_drip",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "garden_drip",
                "domain": "valve",
                "rawKind": "valve",
                "displayAs": "valve",
                "name": "Garden Irrigation",
                "room": "Garden",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"defaultDurationSeconds": 600, "maxDurationSeconds": 3600},
                "state": {"on": False, "remainingDuration": 0},
            },
            {
                "uid": "demo:bedroom_fan",
                "providerId": "demo",
                "providerKind": "keel",
                "nativeId": "bedroom_fan",
                "domain": "fan",
                "rawKind": "fan",
                "displayAs": "fan",
                "name": "Ceiling Fan",
                "room": "Bedroom",
                "reachable": True,
                "controllable": True,
                "readOnly": False,
                "privileged": False,
                "confirmation": "confirmed",
                "pendingFields": [],
                "capabilities": {"supportsSpeed": True, "supportsSwing": True, "presetModes": ["manual", "auto"]},
                "state": {"on": False, "speed": 40, "swing": False, "presetMode": "manual"},
            },
        ]
        self._entities = {e["uid"]: e for e in items}
        self._scenes = [
            {
                "uid": "demo:scene_focus",
                "providerId": "demo",
                "nativeId": "00000000-0000-4000-8000-000000000101",
                "hmUuid": "00000000-0000-4000-8000-000000000101",
                "name": "Focus Work",
                "executability": "full",
                "executableTargetCount": 2,
                "unmanagedTargetCount": 0,
                "hasPrivilegedTargets": False,
            },
            {
                "uid": "demo:scene_good_night",
                "providerId": "demo",
                "nativeId": "00000000-0000-4000-8000-000000000102",
                "hmUuid": "00000000-0000-4000-8000-000000000102",
                "name": "Good Night",
                "executability": "partial",
                "executableTargetCount": 3,
                "unmanagedTargetCount": 1,
                "hasPrivilegedTargets": True,
            },
        ]
        self._cameras = [
            {
                "uid": "demo:cam_front_door",
                "providerId": "demo",
                "cameraSource": "keel",
                "nativeId": "cam_front_door",
                "hmUuid": "00000000-0000-4000-8000-000000000201",
                "name": "Front Door",
                "room": "Entryway",
                "reachable": True,
            },
            {
                "uid": "demo:cam_garden",
                "providerId": "demo",
                "cameraSource": "keel",
                "nativeId": "cam_garden",
                "hmUuid": "00000000-0000-4000-8000-000000000202",
                "name": "Garden",
                "room": "Garden",
                "reachable": True,
            },
        ]
        self._presence = {
            "providerId": "demo",
            "anyResidentHome": True,
            "residentsHomeCount": 2,
            "guestsPresent": False,
            "guestModeActive": False,
            "canToggleGuestMode": True,
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "entities": [dict(e) for e in self._entities.values()],
            "scenes": [dict(s) for s in self._scenes],
            "cameras": [dict(c) for c in self._cameras],
            "rooms": ["Office", "Living Room", "Entryway", "Garden", "Bedroom"],
            "presence": dict(self._presence),
        }

    def set_entity(self, uid: str, patch: dict[str, Any]) -> dict[str, Any]:
        ent = self._entities.get(uid)
        if not ent:
            raise HomeBridgeError("unknownEntity", f"unknown demo entity: {uid}")
        st = dict(ent["state"])
        dom = ent["domain"]
        if dom == "lock" and "locked" in patch:
            st["locked"] = bool(patch["locked"])
        elif dom == "cover":
            if "position" in patch:
                pos = max(0, min(100, int(patch["position"])))
                st["position"] = pos
                st["open"] = pos > 0
            elif "action" in patch:
                if patch["action"] == "open":
                    st["position"] = 100
                    st["open"] = True
                elif patch["action"] == "close":
                    st["position"] = 0
                    st["open"] = False
        elif dom == "media_player":
            if "playing" in patch:
                st["playing"] = bool(patch["playing"])
            if "volume" in patch:
                st["volume"] = max(0, min(100, int(patch["volume"])))
            if "muted" in patch:
                st["muted"] = bool(patch["muted"])
            if "input" in patch:
                st["input"] = sanitize_text(patch["input"], 40)
        elif dom == "valve":
            if "on" in patch:
                st["on"] = bool(patch["on"])
                st["remainingDuration"] = int(patch.get("duration", 600)) if st["on"] else 0
        else:
            for key in ("on", "brightness", "colorTempMired", "hue", "saturation", "mode", "targetTempC", "swing", "fanSpeed", "speed", "presetMode"):
                if key in patch:
                    st[key] = patch[key]
        ent["state"] = st
        return dict(ent)

    def activate_scene(self, scene_uid: str) -> list[dict[str, Any]]:
        updated: list[dict[str, Any]] = []
        if scene_uid == "demo:scene_focus":
            updated.append(self.set_entity("demo:office_desk_lamp", {"on": True, "brightness": 100, "colorTempMired": 250}))
            updated.append(self.set_entity("demo:office_ac", {"on": True, "mode": "cool", "targetTempC": 21.5}))
        elif scene_uid == "demo:scene_good_night":
            updated.append(self.set_entity("demo:office_desk_lamp", {"on": False}))
            updated.append(self.set_entity("demo:living_ceiling", {"on": False}))
            updated.append(self.set_entity("demo:front_door_lock", {"locked": True}))
        else:
            raise HomeBridgeError("unknownScene", f"unknown demo scene: {scene_uid}")
        return updated

    def set_guest_mode(self, active: bool) -> dict[str, Any]:
        self._presence["guestModeActive"] = bool(active)
        return dict(self._presence)
