<p align="center">
  <img src="assets/omarchy-home-banner.svg" width="820" alt="Omarchy Home — Declarative, local-first Keel and Home Assistant control in the Omarchy bar" />
</p>

<p align="center">
  <a href="https://omarchy.org/"><img src="https://img.shields.io/badge/Omarchy-4.0+-e8b86d?style=flat-square&labelColor=101116" alt="Omarchy 4+" /></a>
  <a href="scripts/check-invariants.py"><img src="https://img.shields.io/badge/Checks-Self--Tested-3f9972?style=flat-square&labelColor=101116" alt="Self-tested invariants" /></a>
  <a href="SECURITY.md"><img src="https://img.shields.io/badge/Security-SECURITY.md-3f9972?style=flat-square&labelColor=101116" alt="Security policy" /></a>
  <a href="DECISIONS.md"><img src="https://img.shields.io/badge/Decisions-DECISIONS.md-efe9df?style=flat-square&labelColor=101116" alt="Design decisions" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-efe9df?style=flat-square&labelColor=101116" alt="MIT License" /></a>
</p>

---

Declarative, local-first smart-home control for the **Omarchy 4** bar supporting **[Keel](https://github.com/Bulkhead-Studio/keel)** (full Apple Home topology parity on Linux without macOS), **Home Assistant**, and **hybrid multi-backend setups** behind one calm, keyboard-first Quickshell panel.

With **[Omarchy Scrypted](https://github.com/Bulkhead-Studio/omarchy-scrypted)** 0.2.0 or later, the **Cameras** tab shows the same visible cameras, pin order, thumbnails and Picture-in-Picture (PiP) status as Scrypted. Manage pins, visibility and thumbnail refresh in Scrypted. Home Assistant users can also choose the separate **Stills** mode.

## Start here

| Goal | Action |
| --- | --- |
| Try immediately | Click the Home bar icon, open **Settings** (`S`), and enable **Demo mode** to explore rooms, scenes, climate, locks, valves, media, and presence with no server. |
| Connect Keel | Add a Keel `[[clients]]` (`role = "display"`) entry on your daemon, then use **Tailscale HTTPS** (`https://keel.your-tailnet.ts.net` — zero TLS pin needed) or LAN HTTPS (`https://192.0.2.10:7421`) with its 64-hex ADR-056 TLS leaf pin and display bearer token. |
| Connect Home Assistant | Click **Discover** (or enter `https://ha.your-tailnet.ts.net` / your HTTPS URL), sign in via **1-click browser OAuth** (or paste a Long-Lived Access Token), and optionally configure a `local_url` guarded by `trusted_networks` Wi-Fi SSIDs. |
| Run hybrid (Keel + HA) | Declare multiple `[[providers]]` in `~/.config/omarchy/home.toml` with `priority`, `include_domains`/`exclude_domains`, and `hm_uuid` deduplication. |
| Control via CLI / agents | Run [bin/omarchy-home](bin/omarchy-home) (`inventory --json`, `set`, `toggle`, `scene`, `doctor`, `audit`, `connect`) or install the agent skill (`bin/omarchy-home skill install`). |
| Doorbell & safety alerts | Enable `[alerts]` in Settings or `home.toml` for live doorbell, leak, smoke, CO, and security-alarm banners with optional `[[alert_actions]]` and room camera stills. |
| Browse Rooms | Select a room to adjust brightness and temperature directly. Click a power icon to toggle, the tile body for details, or **All** for the complete list. Right-click a device to star it. Starred lights and thermostats take priority for direct controls. |
| Edit a connection | Open **Settings** and select the provider. Leave the token blank to keep its saved credential at the same server address. **Add provider** opens a separate form. |
| Check server health | In **Settings → Providers**, expand **Server health** under a connected provider. Each snapshot shows when Home fetched it. Select the provider name to edit its connection. |
| Navigate by keyboard | Arrow keys move through tiles. `j` and `k` step between items. `Tab` switches tabs, `Enter` activates, `Space` toggles, `E` expands controls, `F` stars a device, `/` searches, `S` opens Settings, `R` refreshes and `Esc` goes back or closes. |
| Open a camera | Choose **Scrypted** in Settings, then click a tile in **Cameras** or select it with the arrows and press `Enter`. Home uses the camera ID, so two cameras can share a name. An open PiP stays open and its tile shows whether it is playing, muted or paused. |

![Sample Home room controls](preview.png)

### Tailscale HTTPS (zero-pin setup)

Expose Keel or Home Assistant over `tailscale serve` and point Omarchy Home at `https://keel.your-tailnet.ts.net` or `https://ha.your-tailnet.ts.net`. CA-signed DNS hostnames (`*.ts.net` or public CA) verify against the system CA store with strict hostname checking and require **no** `tls_pin_sha256`. Direct LAN IP HTTPS for Keel (`https://192.0.2.10:7421`) continues to enforce a 64-hex ADR-056 leaf pin.

### Opt-in Doorbell & Safety Alerts

Live alerts are disabled by default (`[alerts] enabled = false`), keeping zero-idle `on-demand` mode untouched. When enabled, [bridge.py](bridge.py) reuses the active Keel SSE or Home Assistant WebSocket connection to surface doorbell presses, leak/smoke/CO/gas/moisture transitions, and triggered security alarms in [AlertBanner.qml](qml/controls/AlertBanner.qml). Add optional `[[alert_actions]]` rules to attach a one-click action (privileged locks/doors still require two-step confirmation and refuse execution while locked) and automatically pair a matching room camera still when `cameras.mode = "stills"`.

### Server health

Home shows only the readings a provider supplies. Keel reports Apple Home sync, the last sync time when available, and pending changes. Newer Keel servers can also report their version, HomeKit bridge pairing, bridged and shadow entity counts, and adapter errors. Home Assistant keeps its own connection indicator and needs no Keel setup.

**As of** marks the last map fetch in local time. Device events alone do not update this timestamp. To request a fresh map, go back to **Rooms** and press `R`. The section disappears when the provider disconnects or has no readings. It uses the existing display connection and adds no polling, credentials, or bar icon.

## Install

```sh
omarchy plugin add https://github.com/Bulkhead-Studio/omarchy-home.git --enable
```

[Bulkhead Studio](https://github.com/Bulkhead-Studio) maintains Omarchy Home under permanent plugin ID `studio.bulkhead.home`.

### Dependencies

Nothing is downloaded, compiled, or installed into `systemd` when the plugin is added.

| Dependency | Needed for |
| --- | --- |
| Omarchy 4 (`schemaVersion: 1`) | Quickshell plugin host (`service` + `bar-widget`) and theme/motion tokens |
| Python 3.11+ | Pure standard-library backend (TOML, pinned-TLS Keel HTTP+SSE, RFC6455 HA WebSocket, OAuth) |
| `secret-tool` (`libsecret`) | Storing bearer and OAuth refresh tokens in the desktop keyring |
| `avahi-browse` (`avahi`) | Optional: LAN mDNS discovery for `_keel._tcp` and `_home-assistant._tcp` |
| `nmcli` (`NetworkManager`) | Optional: fail-closed Wi-Fi SSID verification before trying an HA `local_url` |
| `studio.bulkhead.scrypted` | Optional. Version 0.2.0 or later provides the Scrypted camera grid and floating `mpv` windows. |

## Declarative Configuration

Settings live in `~/.config/omarchy/home.toml` (mode `0600`, zero secrets). You can manage providers and favorites from the panel UI or edit `home.toml` directly:

```toml
schema_version = 1
connection_mode = "on-demand" # "on-demand" (0 idle cost) | "persistent"
group_by = "room"             # "favorites" | "room" | "domain"

[cameras]
mode = "off"                  # "off" | "scrypted-handoff" | "stills"

[alerts]
enabled = false               # opt-in live doorbell & safety alerts
auto_popup = true

[[alert_actions]]
match = "keel:front_bell"     # exact entity UID or native ID
label = "Unlock Front Door"
target_uid = "keel:front_lock"
action = "unlock"             # unlock | lock | open | close | on | off | trigger | scene

[[providers]]
id = "keel"
kind = "keel"
priority = 10
url = "https://keel.your-tailnet.ts.net" # or LAN IP https://192.0.2.10:7421 + tls_pin_sha256

[[providers]]
id = "ha"
kind = "home_assistant"
priority = 20
url = "https://ha.your-tailnet.ts.net"
local_url = "https://192.0.2.20:8123"
trusted_networks = ["HomeWiFi", "HomeWiFi-5G"]
include_domains = ["media_player", "camera"]
```

## Agent CLI, `SKILL.md`, and Audit Log

Omarchy Home ships a pure-stdlib CLI ([bin/omarchy-home](bin/omarchy-home), backed by [home_cli.py](home_cli.py)) and an agent skill ([SKILL.md](skills/omarchy-home/SKILL.md)) sharing your declarative `home.toml` and `secret-tool` keyring:

```sh
bin/omarchy-home inventory --json
bin/omarchy-home set keel:desk_lamp on brightness=80
bin/omarchy-home toggle keel:desk_lamp
bin/omarchy-home scene "Good Night" --yes
bin/omarchy-home doctor
bin/omarchy-home audit --limit 20
bin/omarchy-home connect keel https://keel.your-tailnet.ts.net
bin/omarchy-home skill install
```

`connect` reads tokens strictly from stdin (never argv), and privileged entities (`lock`, `garage_door`, `security_system`) require `--yes`. Every UI, IPC, alert, and CLI write is recorded in a bounded, secret-redacted local audit log at `${XDG_STATE_HOME:-$HOME/.local/state}/omarchy-home/audit.jsonl` (mode `0600`, rotates at 1 MiB, pre-dispatch `intent` before privileged writes; see [home_audit.py](home_audit.py)).

## Hotkeys and IPC

Bind any room action, scene, or entity toggle to a Hyprland shortcut via `omarchy-shell`:

```sh
omarchy-shell studio.bulkhead.home toggle
omarchy-shell studio.bulkhead.home toggleEntity keel:desk_lamp
omarchy-shell studio.bulkhead.home activateScene "Good Night"
omarchy-shell studio.bulkhead.home setGuestMode true 240
omarchy-shell studio.bulkhead.home status
```

## Update

```sh
omarchy plugin update studio.bulkhead.home
```

## Remove

1. Open **Settings** in the panel and click **Sign out all** to clear stored tokens from your keyring and remove temporary runtime state.
2. Remove the plugin:

   ```sh
   omarchy plugin remove studio.bulkhead.home
   ```

To clean up manually if removed without signing out:

```sh
secret-tool clear service omarchy-home
rm -rf "${XDG_RUNTIME_DIR:-/tmp}/omarchy-home"
rm -rf "${XDG_STATE_HOME:-$HOME/.local/state}/omarchy-home"
rm -f ~/.config/omarchy/home.toml
```

See [design decisions](DECISIONS.md) and [security](SECURITY.md).

## License

Omarchy Home is released under the [MIT license](LICENSE). Independent open-source project; not affiliated with Home Assistant, Apple, or Scrypted.
