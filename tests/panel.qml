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
  Commons.Translations { id: catalog; directory: Qt.resolvedUrl("plugin/i18n") }
  Plugin.HomeState {
    id: mock
    onBridgeCommand: cmd => test.last = cmd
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
