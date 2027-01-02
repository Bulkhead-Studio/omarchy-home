#!/usr/bin/env python3
"""Bounded local JSONL command audit log for studio.bulkhead.home.

Standard library only (Python 3.11+).
INVARIANT: Never write bearer/OAuth tokens, passwords, or URLs with credentials to the audit log.
INVARIANT: Stored under $XDG_STATE_HOME/omarchy-home/audit.jsonl (dir 0700, file 0600, symlink-safe).
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from home_protocol import default_audit_path, ensure_private_dir, sanitize_text

AUDIT_MAX_BYTES = 1 * 1024 * 1024
MAX_AUDIT_READ = 500
VALID_SOURCES = frozenset({"ui", "ipc", "cli", "alert", "system"})

_SECRET_RE = re.compile(
    r'(?i)("(?:access_?token|refresh_?token|auth_?token|api_?key|token|password|secret|authorization)"\s*:\s*"[^"]+"|'
    r'(?:access_?token|refresh_?token|auth_?token|api_?key|token|password|secret|authorization)\s*[=:]\s*(?:Bearer\s+)?[^\s&"\';,]+|'
    r'Bearer\s+[A-Za-z0-9._~+/=-]{8,})'
)

_LOCK = threading.Lock()


def redact_secrets(text: str) -> str:
    """Scrub token/password patterns from any diagnostic string before writing."""
    if not text:
        return ""

    def _mask(match: re.Match[str]) -> str:
        raw = match.group(0)
        if raw.lower().startswith("bearer "):
            return "Bearer <redacted>"
        if raw.startswith('"'):
            colon = raw.find(":")
            if colon > 0:
                return raw[: colon + 1] + '"<redacted>"'
        for sep in ("=", ":"):
            idx = raw.find(sep)
            if idx > 0:
                return raw[: idx + 1] + "<redacted>"
        return "<redacted>"

    return _SECRET_RE.sub(_mask, text)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_source(source: str) -> str:
    low = (source or "ui").strip().lower()
    if low in VALID_SOURCES:
        return low
    return sanitize_text(low, 24) or "ui"


def _append_entry(entry: dict[str, Any], path: Path | None = None) -> None:
    target = path or default_audit_path()
    line = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
    with _LOCK:
        try:
            ensure_private_dir(target.parent)
            if target.is_symlink():
                return
            try:
                st = target.lstat()
                if st.st_size >= AUDIT_MAX_BYTES:
                    backup = target.with_name(target.name + ".1")
                    if not backup.is_symlink():
                        os.replace(target, backup)
            except FileNotFoundError:
                pass
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(str(target), flags, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError:
            return


def record_intent(
    op: str,
    *,
    uid: str = "",
    provider: str = "",
    source: str = "ui",
    detail: str = "",
    path: Path | None = None,
) -> None:
    """Record pre-dispatch intent before executing a privileged physical action."""
    entry: dict[str, Any] = {
        "ts": _now_iso(),
        "source": _clean_source(source),
        "phase": "intent",
        "op": sanitize_text(op, 32),
        "uid": sanitize_text(uid, 128),
        "provider": sanitize_text(provider, 48),
        "durationMs": 0,
        "ok": True,
    }
    if detail:
        entry["detail"] = sanitize_text(redact_secrets(detail), 120)
    _append_entry(entry, path=path)


def record_action(
    op: str,
    *,
    uid: str = "",
    provider: str = "",
    source: str = "ui",
    ok: bool = True,
    error_code: str = "",
    duration_ms: int = 0,
    detail: str = "",
    path: Path | None = None,
) -> None:
    """Record completion of a control command."""
    entry: dict[str, Any] = {
        "ts": _now_iso(),
        "source": _clean_source(source),
        "phase": "done",
        "op": sanitize_text(op, 32),
        "uid": sanitize_text(uid, 128),
        "provider": sanitize_text(provider, 48),
        "durationMs": max(0, int(duration_ms)),
        "ok": bool(ok),
    }
    if error_code:
        entry["error"] = sanitize_text(redact_secrets(error_code), 48)
    if detail:
        entry["detail"] = sanitize_text(redact_secrets(detail), 120)
    _append_entry(entry, path=path)


def read_recent(
    *,
    limit: int = 30,
    provider: str = "",
    source: str = "",
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Read the most recent matching audit entries (bounded)."""
    target = path or default_audit_path()
    cap = max(1, min(MAX_AUDIT_READ, int(limit or 30)))
    if not target.is_file() or target.is_symlink():
        return []
    want_prov = provider.strip().lower()
    want_src = source.strip().lower()
    rows: list[dict[str, Any]] = []
    try:
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                if want_prov and str(item.get("provider") or "").lower() != want_prov:
                    continue
                if want_src and str(item.get("source") or "").lower() != want_src:
                    continue
                rows.append(item)
    except OSError:
        return []
    return rows[-cap:]
