// Render through a Loader, as KeyboardPanel does. No real server or keyring.
import QtQuick
import QtTest as Test
import Quickshell
import qs.Commons as Commons
import "plugin/qml" as Plugin

ShellRoot {
  id: test
  property int step: 0
  property var body: loader.item
  property var last
  property var handoffs: []
  Commons.Translations { id: catalog; directory: Qt.resolvedUrl("plugin/i18n") }
  Plugin.HomeState {
    id: mock
    onBridgeCommand: cmd => test.last = cmd
  }
  property var inventory: []
  property var requests: []
  property bool connected: true
  property bool installed: true
  property int revision: 0
  Commons.ShellIpc {
    target: test.installed ? "studio.bulkhead.scrypted.cameras" : ""
    function inventory(): string {
      return JSON.stringify({version:1, initialized:true, configured:test.connected, revision:test.revision,
        refreshSeconds:0, allHidden:test.revision > 0 && !test.inventory.length, cameras:test.inventory})
    }
    function openPip(id: string): bool { test.handoffs.push(id); return true }
    function refresh(request: string): void {
      test.requests.push(request)
      if (request === "open") test.revision++
    }
  }
  FloatingWindow {
    implicitWidth: 440
    implicitHeight: 620
    Loader {
      id: loader
      width: 398
      sourceComponent: Plugin.HomePanel { ctrl: mock; strings: catalog; panelOpen: true }
      Test.TestEvent { id: mouse }
    }
  }
  function find(root, predicate) {
    if (!root.visible) return null
    if (predicate(root)) return root
    for (var child of root.children) {
      var match = find(child, predicate)
      if (match) return match
    }
    return null
  }
  function byText(label, root = body) {
    var result = find(root, item => item.text === label)
    if (!result) throw Error("Missing " + label)
    return result
  }
  function click(item, x) {
    if (!mouse.mouseClick(item, x ?? item.width/2, item.height/2, Qt.LeftButton, Qt.NoModifier, 1))
      throw Error("Click failed")
  }
  function check(ok, message) { if (!ok) throw Error(message) }
  function card(id) {
    const result = find(body, item => item.modelData?.id === id && item.phase !== undefined)
    if (!result) throw Error("Missing provider " + id)
    return result
  }
  function checkCameraGrid(columns) {
    check(body.cameraItems.length === inventory.length && inventory.length > 0, "missing Scrypted cameras")
    const tiles = inventory.map(cam => find(body, i => i.kind === "camera" && i.entry.nativeId === cam.id))
    check(tiles.every(Boolean), "every camera must have a tile")
    const first = tiles[0]
    const origin = first.mapToItem(body, 0, 0)
    const action = find(first, i => i.text === "Open PiP")
    check(action, "missing PiP action")
    const offset = action.mapToItem(first, 0, 0)
    for (let i = 0; i < tiles.length; i++) {
      const tile = tiles[i]
      const point = tile.mapToItem(body, 0, 0)
      const pip = find(tile, item => item.text === "Open PiP")
      const name = find(tile, item => item.text === inventory[i].name)
      check(name && pip && !pip.truncated, "missing camera name or clipped action")
      check(tile.width === first.width && tile.height === first.height, "uneven camera tiles")
      check(point.x >= 0 && point.x + tile.width <= body.width, "camera outside panel")
      check(i % columns ? point.x >= origin.x + first.width : point.x === origin.x, "wrong column")
      check(i < columns ? point.y === origin.y : point.y >= origin.y + first.height, "wrong row")
      const pos = pip.mapToItem(tile, 0, 0)
      check(pos.x === offset.x && pos.y === offset.y, "misaligned PiP action")
      check(pos.x + pip.width <= tile.width && pos.y >= name.mapToItem(tile, 0, 0).y + name.height, "overlapping PiP")
    }
    return tiles
  }

  Component.onCompleted: {
    mock.loadPreviewMock()
    mock.providers = [Object.assign({}, mock.providers[0], {tlsPinSha256:"a".repeat(64)})]
  }
  Timer {
    interval: 85
    repeat: true
    running: true
    onTriggered: {
      try {
        switch (test.step++) {
        case 0: click(byText("Office")); break
        case 1:
          check(body.inRoom, "room navigation")
          click(find(body, item => item.iconText === "\u{F0415}"))
          check(last.patch.targetTempC === 22.5, "climate step")
          click(find(body, item => item.maximum === 100 && item.minimum === 1), 35)
          check(last.patch.brightness > 0 && last.patch.brightness < 50, "brightness")
          click(find(body, item => item.iconText === "\u{F08BB}"))
          break
        case 2:
          byText("Providers")
          byText("Demo mode")
          click(byText("Always on"))
          check(last.patch.connectionMode === "persistent", "mode change")
          mock.handleBridgeEvent({protocolVersion:1, generation:mock.generation, ev:"result", tag:last.tag, ok:true})
          click(byText("Keel Home"))
          break
        case 3:
          byText("Edit provider · Keel")
          byText("Server URL")
          click(byText("Save"))
          check(last.op === "upsert_provider" && last.provider.name === "Keel Home" && last.secret === "", "provider edit")
          mock.handleBridgeEvent({protocolVersion:1, generation:mock.generation, ev:"result", tag:last.tag, ok:true})
          break
        case 4:
          byText("Add provider")
          click(byText("Back"))
          break
        case 5:
          check(body.inRoom, "return to previous room")
          body.back()
          break
        case 6:
          click(byText("Entryway"))
          break
        case 7:
          click(byText("Front Door"))
          break
        case 8:
          check(mock.pendingConfirmUid && last.op === "upsert_provider", "no premature write")
          click(byText("Confirm"))
          check(!mock.pendingConfirmUid && last.patch.locked === false, "confirmed unlock")
          check(!requests.length, "no camera requests in rooms")
          mock.cameras = []
          mock.demoMode = false
          test.inventory = ["Wireless Video Doorbell Pro", "Yard", "Yard", "Entry", "Side Gate"].map((name, i) => ({
            name, id: "cam" + i, room: ["Entryway", "Back lawn", "", "A very long room name that must elide", "Side"][i],
            online: true
          }))
          click(byText("Cameras"))
          break
        case 9: {
          check(requests.includes("open") && requests.includes("thumbnails"), "discovery and first still")
          const tiles = checkCameraGrid(2)
          click(tiles[2])
          check(handoffs.length === 1 && handoffs[0] === "cam2", "tile must hand off the selected camera once")
          loader.width = 318
          break
        }
        case 10: {
          const tiles = checkCameraGrid(1)
          click(find(tiles[0], i => i.text === "Open PiP"))
          check(handoffs.length === 2 && handoffs[1] === "cam0", "use the stable camera id")
          test.inventory = [Object.assign({}, test.inventory[1], {playback:"muted", pinned:true})]
          break
        }
        case 11:
          check(body.itemCount === 1 && body.cameraItems[0].pinned, "visible inventory is authoritative")
          click(byText("PiP muted"))
          check(handoffs.length === 2, "existing PiP must stay open")
          test.inventory = []
          break
        case 12:
          byText("All cameras are hidden in Scrypted Settings.")
          test.connected = false
          break
        case 13:
          byText("Connect to your server in Scrypted Settings.")
          test.installed = false
          break
        case 14:
          byText("Enable or update the Scrypted plugin to show cameras here.")
          mock.cameraMode = "stills"
          mock.cameras = [{name:"Yard", uid:"ha:yard", cameraSource:"home_assistant", reachable:true}]
          mock.cameraStills = {"ha:yard": {ok:true, path:Qt.resolvedUrl("plugin/assets/icon.svg").toString().slice(7), ts:1}}
          break
        case 15:
          check(!find(body, i => i.text === "Open PiP"), "HA stills have no PiP action")
          check(find(body, i => i.source?.toString().includes("icon.svg")), "missing still")
          click(byText("Yard"))
          check(handoffs.length === 2, "stills must not hand off")
          body.panelOpen = false
          break
        case 16:
          check(!find(body, i => i.source?.toString().includes("icon.svg")), "still retained on close")
          mock.noticeKey = ""
          mock.providers = [
            {id:"studio", name:"Studio", kind:"keel", enabled:true, url:"https://studio.example"},
            {id:"annex", name:"Annex", kind:"keel", enabled:true},
            {id:"ha", name:"Garden", kind:"home_assistant", enabled:true}
          ]
          mock.providerStatus = {
            studio:{phase:"connected", kind:"keel", serverStatus:{
              fetchedAt:"2026-12-31T06:00:00Z", version:"0.2.0", hkTruthSynced:true, hkLastSyncedAt:"2026-12-31T05:00:00Z",
              pendingHkOps:0, hapBridgePaired:false, bridgedEntityCount:12, shadowEntityCount:3, adapterErrors:1
            }},
            annex:{phase:"connected", kind:"keel", serverStatus:{
              fetchedAt:"2026-12-31T06:15:00Z", hkTruthSynced:false, pendingHkOps:7
            }},
            ha:{phase:"connected",kind:"home_assistant",usingLocal:true}
          }
          body.panelOpen = true
          body.openSettings()
          test.last = null
          break
        case 17:
          check(!find(card("ha"), i => i.text === "Server health"), "health without a snapshot")
          check(!find(body, i => i.text?.includes("studio.example") || i.text === "Version"), "private or expanded by default")
          click(byText("Server health", card("studio")))
          break
        case 18: {
          const studio = card("studio")
          for (const label of ["0.2.0", "Synced", "Last sync", "0", "Unpaired", "12", "3", "Adapter errors", "1"]) {
            const item = byText(label, studio)
            const pos = item.mapToItem(studio, 0, 0)
            check(!item.truncated && pos.x >= 0 && pos.x + item.width <= studio.width
                  && pos.y + item.height <= studio.height, "clipped health metric " + label)
          }
          const locale = Qt.locale(Commons.I18n.formatLocale)
          byText("As of " + new Date("2026-12-31T06:00:00Z").toLocaleString(locale, Locale.ShortFormat), studio)
          byText(new Date("2026-12-31T05:00:00Z").toLocaleString(locale, Locale.ShortFormat), studio)
          check(!find(card("annex"), i => i.text === "Synced"), "cross-provider health")
          click(byText("Server health", studio))
          break
        }
        case 19:
          click(byText("Server health", card("annex")))
          break
        case 20:
          byText("Not synced", card("annex"))
          byText("7", card("annex"))
          check(!find(body, i => ["Version","HomeKit bridge","Last sync","Adapter errors"].includes(i.text)), "unknown metrics")
          mock.providerStatus = {annex:{kind:"keel", phase:"error", serverStatus:mock.providerStatus.annex.serverStatus},
                                 ha:mock.providerStatus.ha}
          break
        case 21:
          byText("● Offline", card("annex"))
          check(!find(body, i => i.text === "Server health" || i.text === "Not synced"), "stale health")
          check(!last, "health must be read-only")
          byText("Doorbell & safety alerts")
          click(byText("Add provider"))
          break
        case 22:
          click(byText("Add Keel"))
          break
        case 23: {
          const urlInput = find(body, i => i.placeholderText === "https://keel.your-tailnet.ts.net")
          const tokInput = find(body, i => i.password === true && i.placeholderText !== undefined)
          check(urlInput && tokInput, "missing Keel URL or token field")
          urlInput.text = "https://192.0.2.10:7421"
          tokInput.revealed = true
          tokInput.text = "tok123"
          click(byText("Save"))
          byText("TLS SHA-256 pin must be 64 hex characters")
          check(!last, "LAN IP without TLS pin must not save")
          urlInput.text = "https://keel.example.ts.net"
          tokInput.revealed = true
          tokInput.text = "tok123"
          break
        }
        case 24:
          byText("Tailscale HTTPS verified automatically — no TLS pin needed.")
          click(byText("Save"))
          check(last && last.op === "upsert_provider" && last.provider.url === "https://keel.example.ts.net"
                && last.provider.tlsPinSha256 === "", "Tailscale Keel URL must save without TLS pin")
          mock.handleBridgeEvent({protocolVersion:1, generation:mock.generation, ev:"result", tag:last.tag, ok:true})
          break
        case 25:
          click(byText("Back"))
          test.last = null
          check(mock.handleBridgeEvent({
            protocolVersion: 1,
            generation: mock.generation,
            ev: "alert",
            alert: {
              id: "al-1",
              kind: "doorbell",
              uid: "demo:doorbell",
              title: 'Front <img src="https://evil.invalid/px"> Doorbell',
              room: "Entryway",
              message: "doorbell",
              ts: "2027-01-02T11:38:21Z",
              isTest: false,
              snapshotPath: Qt.resolvedUrl("plugin/assets/icon.svg").toString().slice(7),
              cameraRoom: "Entryway",
              action: {
                label: "Unlock Front Door",
                targetUid: "demo:front_door_lock",
                patch: { locked: false },
                sceneUid: "",
                privileged: true
              }
            }
          }), "alert event accepted")
          break
        case 26:
          byText("Front Doorbell")
          check(!find(body, i => typeof i.text === "string" && i.text.includes("<img")), "alert markup must be stripped")
          check(find(body, i => i.source?.toString().includes("icon.svg")), "alert snapshot image rendered")
          click(byText("Unlock Front Door"))
          break
        case 27:
          check(mock.pendingConfirmUid === "demo:front_door_lock" && !last, "privileged alert action must require confirm")
          click(byText("Confirm"))
          check(!mock.pendingConfirmUid && last && last.op === "set_entity"
                && last.patch.locked === false && last.source === "alert", "confirmed alert action dispatched")
          click(byText("Dismiss"))
          break
        case 28:
          check(!mock.activeAlert && !find(body, i => i.text === "Front Doorbell"), "alert dismissed")
          console.log("PANEL_OK")
          Qt.quit()
        }
      } catch (err) {
        console.error("step", test.step, err, err.stack)
        Qt.quit()
      }
    }
  }
}
