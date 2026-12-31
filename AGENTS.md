# Omarchy Home

Start with [README](README.md) and [decisions](DECISIONS.md). Session singleton lives in [Service.qml](qml/Service.qml), bar panel in [BarWidget.qml](qml/BarWidget.qml), optional camera integration in [ScryptedFeed.qml](qml/ScryptedFeed.qml), state controller in [HomeState.qml](qml/HomeState.qml), pure JS logic in [Model.js](qml/Model.js), and the stdlib Python backend in [bridge.py](bridge.py), [home_protocol.py](home_protocol.py), [home_keel.py](home_keel.py), and [home_ha.py](home_ha.py).

```sh
scripts/check-invariants.py --self-test
QT_QPA_PLATFORM=offscreen /usr/lib/qt6/bin/qmltestrunner -input tests
python3 -B -m unittest discover -s tests -v
omarchy plugin validate .
```

- Follow BPINP (Best Part Is No Part) — keep changes clean and minimal, and research SOTA / existing solutions outside the repo before reinventing the wheel.
- Keep default mode zero-idle (`connection_mode = "on-demand"`): no timers, sockets, or helper process when the panel is closed and no bar indicator is pinned.
- Never write tokens to `home.toml`, stdout, QML logs, IPC replies, or process argv. Keyring (`secret-tool`) + stdin only. Enforce ADR-056 leaf-cert SHA-256 pinning for Keel TLS and fail-closed `trusted_networks` SSID gating for HA `local_url`.
- Keep cameras side-by-side with `studio.bulkhead.scrypted` via optional IPC handoff and opt-in HA panel-open tmpfs stills; never decode video inside `omarchy-shell`.
- Git: work directly on `main` with linear commits (`guy@bulkhead.studio`); run `scripts/check-invariants.py` before pushing.
