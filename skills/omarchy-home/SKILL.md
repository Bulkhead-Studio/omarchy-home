---
name: omarchy-home
description: Control smart-home lights, climate, fans, covers, media players, locks, scenes, and guest mode via the local omarchy-home CLI (Keel + Home Assistant).
triggers:
  - smart home
  - lights
  - lamp
  - thermostat
  - air conditioner
  - blinds
  - shades
  - lock
  - garage door
  - home scene
  - guest mode
  - home assistant
  - keel
  - omarchy-home
---

# Omarchy Home CLI

Use `omarchy-home` to inspect and control devices across Keel, Home Assistant, or Demo mode with clean `--json` output and zero background daemons.

## Rules (Follow Every Time)

1. **Always inspect live state first:** run `omarchy-home inventory --json` before controlling anything. Never guess entity UIDs, room names, or device capabilities.
2. **Use exact `uid` values:** address targets by the exact `uid` returned by `inventory --json` (e.g. `keel:desk_lamp`, `ha:media_player.living_sonos`). Ambiguous names are refused with exit code `1` and candidate UIDs.
3. **NEVER pass `--yes` on privileged targets unless explicitly asked:** locks (`lock`), garage doors (`garage_door`), security systems (`security_system`), and scenes with `hasPrivilegedTargets: true` fail closed (exit code `2`) without `--yes`. Only add `--yes` when the user explicitly asks to unlock/lock/open/close/arm/disarm that specific target in the current turn.
4. **Respect writability flags:** check `controllable`, `readOnly`, and `nativeHkOnly` in `inventory --json`. Do not attempt writes to sensors or `nativeHkOnly` (Apple Home-only) entities.
5. **Never handle secrets in argv or logs:** tokens stay in the desktop keyring (`secret-tool`) and are only piped via stdin (`--token-stdin`). Never pass a token as a CLI flag or print credential values.

## Common Commands

### Inspect live home state

```sh
omarchy-home inventory --json
omarchy-home inventory --room "Office" --domain light --json
omarchy-home get keel:desk_lamp --json
```

### Control entities (`set` and `toggle`)

Bare state tokens: `on`, `off`, `lock`, `unlock`, `open`, `close`, `stop`, `mute`, `unmute`, `play`, `pause`.

Key-value pairs: `brightness=N`, `temp=N`, `color_temp=N`, `hue=N`, `saturation=N`, `mode=M`, `position=N`, `speed=N`, `fan_speed=N`, `swing=true|false`, `volume=N`, `mute=true|false`, `input=X`, `humidity=N`, `duration=N`.

```sh
omarchy-home set keel:desk_lamp on brightness=75 color_temp=300 --json
omarchy-home set keel:office_ac mode=cool temp=22.0 fan_speed=60 swing=false --json
omarchy-home set keel:living_shades position=50 --json
omarchy-home set ha:media_player.living_sonos volume=40 mute=false --json
omarchy-home toggle keel:desk_lamp --json
```

Privileged targets (ONLY when explicitly requested by the user):

```sh
omarchy-home set keel:front_lock lock --yes --json
omarchy-home set keel:front_lock unlock --yes --json
```

### Activate scenes and guest mode

```sh
omarchy-home scene "Focus Work" --json
omarchy-home scene "Good Night" --yes --json   # only if explicitly requested (privileged)
omarchy-home guest-mode on --ttl 120 --json
omarchy-home guest-mode off --json
```

### Diagnostics, audit, discovery, and onboarding

```sh
omarchy-home doctor --json
omarchy-home audit --limit 20 --json
omarchy-home audit --provider keel --source cli --json
omarchy-home discover --json
```

Connect providers (token piped over stdin only; Tailscale Keel requires no TLS pin):

```sh
printf '%s\n' "$KEEL_TOKEN" | omarchy-home connect keel https://keel.your-tailnet.ts.net --token-stdin --json
printf '%s\n' "$KEEL_TOKEN" | omarchy-home connect keel https://192.0.2.10:7421 --tls-pin <64-hex-sha256> --token-stdin --json
printf '%s\n' "$HA_TOKEN" | omarchy-home connect home_assistant https://ha.example --token-stdin --json
```

## Exit Codes

- `0` — command succeeded (or `doctor` returned only `ok`/`warn`).
- `1` — runtime/operational error (unreachable provider, ambiguous target, read-only/`nativeHkOnly`, or `doctor` check failed).
- `2` — invalid arguments/patch or privileged target missing `--yes`.
