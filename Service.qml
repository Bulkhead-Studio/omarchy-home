// Session-wide singleton service for studio.bulkhead.home.
// Owns the single bridge.py process (on-demand zero-idle by default, persistent when pinned),
// canonical HomeState, optional HA panel-open still refresh, and side-by-side Scrypted IPC handoff.
import QtQuick
import Quickshell
import Quickshell.Io
import "Model.js" as Model

QtObject {
  id: root

  readonly property string bridgeHelper: decodeURIComponent(
    Qt.resolvedUrl("bridge.py").toString().replace(/^file:\/\//, "")
  )

  property HomeState ctrl: HomeState {
    id: homeCtrl
    onBridgeStartRequested: function(gen) {
      root._startBridge(gen)
    }
    onBridgeStopRequested: {
      root._stopBridge()
    }
    onBridgeCommand: function(cmd) {
      root._sendToBridge(cmd)
    }
    onScryptedPipRequested: function(cameraName) {
      Quickshell.execDetached(["omarchy-shell", "studio.bulkhead.scrypted", "openPip", cameraName])
    }
  }

  property var _queuedCommands: []

  property Process _statusProc: Process {
    command: ["timeout", "-k", "1", "8", "python3", "-B", root.bridgeHelper, "status"]
    stdout: StdioCollector { id: statusOut }
    onExited: {
      var parsed = null
      try { parsed = JSON.parse(statusOut.text) } catch (err) { parsed = null }
      if (parsed && parsed.ok && parsed.config) {
        homeCtrl.applyConfigPayload(parsed.config)
      } else {
        homeCtrl.initialized = true
      }
    }
  }

  property Process _bridgeProc: Process {
    stdinEnabled: true
    stdout: SplitParser {
      onRead: function(line) {
        var trimmed = String(line || "").trim()
        if (!trimmed) return
        var ev = null
        try { ev = JSON.parse(trimmed) } catch (err) { return }
        homeCtrl.handleBridgeEvent(ev)
      }
    }
    onStarted: {
      var startCmd = {
        protocolVersion: Model.PROTOCOL_VERSION,
        generation: homeCtrl.generation,
        op: "start"
      }
      _bridgeProc.write(JSON.stringify(startCmd) + "\n")
      for (var i = 0; i < root._queuedCommands.length; i++) {
        _bridgeProc.write(JSON.stringify(root._queuedCommands[i]) + "\n")
      }
      root._queuedCommands = []
    }
    onExited: {
      homeCtrl.bridgeRunning = false
      homeCtrl.settingsTag = ""
      homeCtrl.discoverTag = ""
      if (homeCtrl.openPanels > 0 || homeCtrl.needsPersistentBridge) {
        homeCtrl.phase = "error"
        if (!homeCtrl.errorCode) homeCtrl.errorCode = "errorConnection"
      } else {
        homeCtrl.phase = "idle"
      }
    }
  }

  // Zero-idle grace timer: shuts down bridge.py 60s after the last panel closes when on-demand.
  property Timer _idleTimer: Timer {
    interval: 60000
    repeat: false
    running: homeCtrl.bridgeRunning && homeCtrl.openPanels === 0 && !homeCtrl.needsPersistentBridge
    onTriggered: homeCtrl.stopIfIdle()
  }

  // Panel-open-only HA camera still refresher (never runs when closed or when cameras.mode != "stills").
  property Timer _stillTimer: Timer {
    interval: Math.max(2000, homeCtrl.cameraRefreshSeconds * 1000)
    repeat: true
    running: homeCtrl.openPanels > 0 && homeCtrl.cameraMode === "stills" && homeCtrl.configured
    onTriggered: homeCtrl.sendCommand({ op: "fetch_stills" })
  }

  property Timer _noticeTimer: Timer {
    interval: 3500
    repeat: false
    running: homeCtrl.noticeKey !== ""
    onTriggered: {
      homeCtrl.noticeKey = ""
      homeCtrl.noticeArg = ""
    }
  }

  function _startBridge(gen) {
    if (_bridgeProc.running) {
      _bridgeProc.write(JSON.stringify({
        protocolVersion: Model.PROTOCOL_VERSION,
        generation: gen,
        op: "start"
      }) + "\n")
      return
    }
    _bridgeProc.command = ["python3", "-B", root.bridgeHelper, "run"]
    _bridgeProc.running = true
  }

  function _stopBridge() {
    root._queuedCommands = []
    if (!_bridgeProc.running) return
    try {
      _bridgeProc.write(JSON.stringify({
        protocolVersion: Model.PROTOCOL_VERSION,
        generation: homeCtrl.generation,
        op: "shutdown"
      }) + "\n")
    } catch (err) {}
    _bridgeProc.running = false
  }

  function _sendToBridge(cmd) {
    if (_bridgeProc.running) {
      _bridgeProc.write(JSON.stringify(cmd) + "\n")
    } else {
      root._queuedCommands = root._queuedCommands.concat([cmd])
      if (!homeCtrl.bridgeRunning) homeCtrl.ensureBridgeStarted()
    }
  }

  function syncSessionLocked(locked) {
    homeCtrl.sessionLocked = Boolean(locked)
  }

  Component.onCompleted: {
    _statusProc.running = true
  }
}
