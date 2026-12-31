// Render through a Loader, as KeyboardPanel does. No real server or keyring.
import QtQuick
import QtTest as Test
import Quickshell
import qs.Commons as Commons
import "plugin" as Plugin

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
    onScryptedPipRequested: name => test.handoffs.push(name)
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
  function byText(label) {
    var result = find(body, item => item.text === label)
    if (!result) throw Error("Missing " + label)
    return result
  }
  function click(item, x) {
    if (!mouse.mouseClick(item, x ?? item.width/2, item.height/2, Qt.LeftButton, Qt.NoModifier, 1))
      throw Error("Click failed")
  }
  function check(ok, message) { if (!ok) throw Error(message) }
  function checkCameraGrid(columns) {
    const tiles = mock.cameras.map(cam => find(body, i => i.kind === "camera" && i.entry.uid === cam.uid))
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
      const name = find(tile, item => item.text === mock.cameras[i].name)
      check(name && pip && !pip.truncated, "missing camera name or clipped action")
      check(tile.width === first.width && tile.height === first.height, "uneven camera tiles")
      check(point.x >= 0 && point.x + tile.width <= body.width, "camera outside panel")
      check(i % columns ? point.x >= origin.x + first.width : point.x === origin.x, "wrong column")
      check(i < columns ? point.y === origin.y : point.y >= origin.y + first.height, "wrong row")
      const pos = pip.mapToItem(tile, 0, 0)
      check(pos.x === offset.x && pos.y === offset.y, "misaligned PiP action")
      check(pos.x + pip.width <= tile.width && pos.y + pip.height <= name.mapToItem(tile, 0, 0).y, "overlapping PiP")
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
          mock.cameras = ["Wireless Video Doorbell Pro", "Yard", "Loft", "Entry", "Side Gate"].map((name, i) => ({
            name, uid: "demo:camera" + i, room: ["Entryway", "Back lawn", "", "A very long room name that must elide", "Side"][i],
            cameraSource: "keel", reachable: true
          }))
          click(byText("Cameras"))
          break
        case 9: {
          const tiles = checkCameraGrid(2)
          click(tiles[2])
          check(handoffs.length === 1 && handoffs[0] === "Loft", "tile must hand off the selected camera once")
          loader.width = 318
          break
        }
        case 10: {
          const tiles = checkCameraGrid(1)
          click(find(tiles[0], i => i.text === "Open PiP"))
          check(handoffs.length === 2 && handoffs[1] === mock.cameras[0].name, "PiP must pass the original name")
          mock.cameraMode = "stills"
          mock.cameras = [{name:"Yard", uid:"ha:yard", cameraSource:"home_assistant", reachable:true}]
          mock.cameraStills = {"ha:yard": {ok:true, path:Qt.resolvedUrl("plugin/assets/icon.svg").toString().slice(7), ts:1}}
          break
        }
        case 11:
          check(!find(body, i => i.text === "Open PiP"), "HA stills have no PiP action")
          check(find(body, i => i.source?.toString().includes("icon.svg")), "missing still")
          click(byText("Yard"))
          check(handoffs.length === 2, "stills must not hand off")
          body.panelOpen = false
          break
        case 12:
          check(!find(body, i => i.source?.toString().includes("icon.svg")), "still retained on close")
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
