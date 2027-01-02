// Pure QML state machine for studio.bulkhead.home (headless-testable via qmltestrunner).
// Enforces NDJSON protocol/generation fencing, privileged confirmation, sessionLocked gating,
// on-demand zero-idle lifecycle, and side-by-side Scrypted IPC handoff.
import QtQuick
import "Model.js" as Model

QtObject {
  id: root

  // idle | connecting | connected | error
  property string phase: "idle"
  property string errorCode: ""
  property string errorDetail: ""
  property int generation: 0
  property bool initialized: false
  property bool bridgeRunning: false
  property int openPanels: 0
  property bool sessionLocked: false

  property string connectionMode: "on-demand"
  property string groupBy: "room"
  property bool demoMode: false
  property string cameraMode: "off"
  property int cameraRefreshSeconds: 5
  property bool alertsEnabled: false
  property bool alertsAutoPopup: true
  property var activeAlert: null
  property int alertSeq: 0
  signal alertArrived(var alert)

  property var providers: []
  property var providerStatus: ({})
  // Only topology survives the end of a session.
  onBridgeRunningChanged: if (!bridgeRunning) providerStatus = ({})
  property var discoveredServers: []
  property var entities: []
  property var scenes: []
  property var cameras: []
  property var rooms: []
  property var roomReadings: []
  property var presence: null
  property var favorites: []
  property var hiddenEntities: []
  property var barPinnedEntities: []
  property var cameraStills: ({})
  property int stillEpoch: 0

  property string pendingConfirmUid: ""
  property var pendingPatch: null
  property string pendingSource: "ui"
  property string settingsTag: ""
  property string discoverTag: ""
  signal settingsFinished(string operation, bool success)
  property string noticeKey: ""
  property string noticeArg: ""
  property int _tagSeq: 0
  property var _deferredIpc: []

  readonly property bool configured: demoMode || (Array.isArray(providers) && providers.length > 0)
  readonly property bool connected: phase === "connected"
  readonly property int activeCount: Model.countActiveEntities(entities)
  readonly property bool needsPersistentBridge: connectionMode === "persistent"
    || alertsEnabled
    || (Array.isArray(barPinnedEntities) && barPinnedEntities.length > 0)
  readonly property bool showCamerasTab: cameraMode === "scrypted-handoff" || (cameraMode === "stills" && cameras.length > 0)

  signal bridgeStartRequested(int generation)
  signal bridgeStopRequested()
  signal bridgeCommand(var cmd)

  function _nextTag(prefix) {
    _tagSeq++
    return String(prefix || "cmd") + "-" + String(_tagSeq)
  }

  function ensureBridgeStarted() {
    if (bridgeRunning) return
    generation++
    bridgeRunning = true
    bridgeStartRequested(generation)
  }

  function sendCommand(obj) {
    ensureBridgeStarted()
    var payload = Object.assign({
      protocolVersion: Model.PROTOCOL_VERSION,
      generation: generation,
      tag: _nextTag(obj.op)
    }, obj)
    bridgeCommand(payload)
    return payload.tag
  }

  function panelOpened() {
    openPanels++
    errorCode = ""
    ensureBridgeStarted()
    if (cameraMode === "stills" && configured) {
      sendCommand({ op: "fetch_stills" })
    }
  }

  function panelClosed() {
    openPanels = Math.max(0, openPanels - 1)
    pendingConfirmUid = ""
    pendingPatch = null
    pendingSource = "ui"
    if (openPanels === 0 && bridgeRunning && cameraMode === "stills") {
      cameraStills = ({})
      stillEpoch++
      sendCommand({ op: "clear_stills" })
    }
  }

  function stopIfIdle() {
    if (openPanels > 0 || needsPersistentBridge || !bridgeRunning) return
    bridgeRunning = false
    phase = "idle"
    bridgeStopRequested()
  }

  function applyConfigPayload(cfg) {
    if (!cfg || typeof cfg !== "object") return
    initialized = true
    connectionMode = cfg.connectionMode === "persistent" ? "persistent" : "on-demand"
    groupBy = (cfg.groupBy === "favorites" || cfg.groupBy === "domain") ? cfg.groupBy : "room"
    demoMode = Boolean(cfg.demoMode)
    providers = Array.isArray(cfg.providers) ? cfg.providers : []
    favorites = Array.isArray(cfg.favorites) ? cfg.favorites : []
    hiddenEntities = Array.isArray(cfg.hiddenEntities) ? cfg.hiddenEntities : []
    barPinnedEntities = Array.isArray(cfg.barPinnedEntities) ? cfg.barPinnedEntities : []
    var cam = cfg.cameras || {}
    cameraMode = (cam.mode === "scrypted-handoff" || cam.mode === "stills") ? cam.mode : "off"
    cameraRefreshSeconds = Math.max(2, Math.min(60, Number(cam.refreshSeconds || 5)))
    var al = cfg.alerts || {}
    alertsEnabled = Boolean(al.enabled)
    alertsAutoPopup = al.autoPopup === undefined ? true : Boolean(al.autoPopup)
    if (needsPersistentBridge && configured && !bridgeRunning) {
      ensureBridgeStarted()
    }
  }

  function handleBridgeEvent(ev) {
    if (!ev || typeof ev !== "object") return false
    if (Number(ev.protocolVersion) !== Model.PROTOCOL_VERSION) return false
    if (Number(ev.generation) !== generation) return false

    var kind = String(ev.ev || "")
    if (!bridgeRunning && (kind === "phase" || kind === "snapshot")) return false
    if (kind === "config") {
      providerStatus = ({})
      applyConfigPayload(ev.config)
      return true
    }
    if (kind === "phase") {
      phase = String(ev.phase || "idle")
      errorCode = String(ev.error || "")
      providerStatus = ev.providers || ({})
      return true
    }
    if (kind === "snapshot") {
      demoMode = Boolean(ev.demoMode)
      entities = Array.isArray(ev.entities) ? ev.entities : []
      scenes = Array.isArray(ev.scenes) ? ev.scenes : []
      cameras = Array.isArray(ev.cameras) ? ev.cameras : []
      rooms = Array.isArray(ev.rooms) ? ev.rooms : []
      roomReadings = Array.isArray(ev.roomReadings) ? ev.roomReadings : []
      presence = ev.presence || null
      providerStatus = ev.providers || ({})
      if (_deferredIpc.length > 0 && (entities.length > 0 || scenes.length > 0)) {
        var pending = _deferredIpc.slice()
        _deferredIpc = []
        for (var d = 0; d < pending.length; d++) {
          var job = pending[d]
          if (job.kind === "toggle") toggleEntity(job.target, false, "ipc")
          else if (job.kind === "scene") activateScene(job.target, "ipc")
        }
      }
      return true
    }
    if (kind === "alert") {
      var clean = Model.sanitizeAlert(ev.alert)
      if (!clean) return false
      activeAlert = clean
      alertSeq++
      alertArrived(clean)
      return true
    }
    if (kind === "discovered") {
      discoverTag = ""
      noticeKey = ev.servers && ev.servers.length ? "" : "noticeNoneFound"
      discoveredServers = Array.isArray(ev.servers) ? ev.servers : []
      return true
    }
    if (kind === "camera_stills") {
      if (openPanels > 0 && cameraMode === "stills" && ev.updated) {
        cameraStills = ev.updated
        stillEpoch++
      }
      return true
    }
    if (kind === "result") {
      if (ev.tag && ev.tag === discoverTag) discoverTag = ""
      if (ev.tag && ev.tag === settingsTag) {
        settingsTag = ""
        var operation = ev.tag.split("-")[0]
        noticeKey = ev.ok ? (operation === "signout_all" ? "noticeSignedOut" : "noticeSaved") : ""
        noticeArg = ""
        settingsFinished(operation, Boolean(ev.ok))
      }
      if (!ev.ok) {
        errorCode = String(ev.error || "errorUnknown")
        errorDetail = Model.sanitizePlainText(ev.detail || "", 120)
      } else {
        errorCode = ""
        errorDetail = ""
      }
      return true
    }
    return false
  }

  function findEntity(uid) {
    var target = String(uid || "")
    for (var i = 0; i < entities.length; i++) {
      if (entities[i].uid === target || entities[i].nativeId === target) return entities[i]
    }
    return null
  }

  function dismissAlert() {
    activeAlert = null
  }

  function triggerTestAlert(localPreview) {
    if (localPreview) {
      var local = Model.sanitizeAlert({
        id: "preview:test_alert:" + String(alertSeq + 1),
        kind: "doorbell",
        uid: "system:test_alert",
        title: "Front Doorbell",
        room: "Entryway",
        message: "test",
        ts: new Date().toISOString(),
        isTest: true
      })
      if (local) {
        activeAlert = local
        alertSeq++
        alertArrived(local)
      }
      return true
    }
    sendCommand({ op: "test_alert" })
    return true
  }

  function runAlertAction(alert) {
    if (!alert || alert.isTest || !alert.action) return false
    var act = alert.action
    if (act.privileged && sessionLocked) {
      errorCode = "errorSessionLocked"
      return false
    }
    if (act.sceneUid) {
      return activateScene(act.sceneUid, "alert")
    }
    if (act.targetUid) {
      if (act.patch && act.patch.trigger) {
        return toggleEntity(act.targetUid, false, "alert")
      }
      return setEntity(act.targetUid, act.patch || ({}), false, "alert")
    }
    return false
  }

  function setEntity(uid, patch, confirmed, source) {
    var ent = findEntity(uid)
    if (!ent) return false
    var src = String(source || "ui")
    if (!ent.controllable || ent.readOnly || ent.nativeHkOnly || !ent.reachable) {
      errorCode = "errorNativeHkOnly"
      return false
    }
    if (ent.privileged) {
      if (sessionLocked) {
        errorCode = "errorSessionLocked"
        return false
      }
      if (!confirmed) {
        pendingPatch = patch
        pendingSource = src
        pendingConfirmUid = ent.uid
        return false
      }
    }
    pendingConfirmUid = ""
    pendingPatch = null
    pendingSource = "ui"
    sendCommand({ op: "set_entity", uid: ent.uid, patch: patch, source: src })
    noticeKey = "noticeActionSent"
    noticeArg = ""
    return true
  }

  function toggleEntity(uid, confirmed, source) {
    var ent = findEntity(uid)
    if (!ent) return false
    var src = String(source || "ui")
    var dom = String(ent.domain || "")
    var st = ent.state || {}
    if (!ent.controllable || ent.readOnly || ent.nativeHkOnly || !ent.reachable) return false
    if (dom === "button") {
      if (ent.privileged && sessionLocked) {
        errorCode = "errorSessionLocked"
        return false
      }
      if (ent.privileged && !confirmed) {
        pendingPatch = null
        pendingSource = src
        pendingConfirmUid = ent.uid
        return false
      }
      pendingConfirmUid = ""
      pendingPatch = null
      pendingSource = "ui"
      sendCommand({ op: "trigger_entity", uid: ent.uid, button: 1, press: "single", source: src })
      noticeKey = "noticeActionSent"
      return true
    }
    if (dom === "lock") return setEntity(ent.uid, { locked: !Boolean(st.locked) }, confirmed, src)
    if (dom === "cover" || dom === "garage_door") return setEntity(ent.uid, { action: st.open ? "close" : "open" }, confirmed, src)
    if (dom === "media_player" && ent.rawKind !== "television") return setEntity(ent.uid, { playing: !Boolean(st.playing) }, confirmed, src)
    return setEntity(ent.uid, { on: !Boolean(st.on) }, confirmed, src)
  }

  function confirmPending() {
    if (!pendingConfirmUid) return false
    var src = pendingSource || "ui"
    return pendingPatch ? setEntity(pendingConfirmUid, pendingPatch, true, src)
                        : toggleEntity(pendingConfirmUid, true, src)
  }

  function ipcToggleEntity(uid) {
    if (findEntity(uid)) return toggleEntity(uid, false, "ipc")
    _deferredIpc = _deferredIpc.concat([{ kind: "toggle", target: String(uid || "") }])
    ensureBridgeStarted()
    return true
  }

  function ipcActivateScene(sceneUidOrName) {
    if (activateScene(sceneUidOrName, "ipc")) return true
    _deferredIpc = _deferredIpc.concat([{ kind: "scene", target: String(sceneUidOrName || "") }])
    ensureBridgeStarted()
    return true
  }

  function activateScene(sceneUidOrName, source) {
    var target = String(sceneUidOrName || "")
    var sc = null
    for (var i = 0; i < scenes.length; i++) {
      if (scenes[i].uid === target || scenes[i].name.toLowerCase() === target.toLowerCase()) {
        sc = scenes[i]
        break
      }
    }
    if (!sc) return false
    if (sc.hasPrivilegedTargets && sessionLocked) {
      errorCode = "errorSessionLocked"
      return false
    }
    sendCommand({ op: "activate_scene", uid: sc.uid, source: String(source || "ui") })
    noticeKey = "noticeSceneActivated"
    noticeArg = Model.sanitizePlainText(sc.name, 48)
    return true
  }

  function setGuestMode(active, ttlMinutes, source) {
    if (sessionLocked) {
      errorCode = "errorSessionLocked"
      return false
    }
    var cmd = { op: "set_guest_mode", active: Boolean(active), source: String(source || "ui") }
    if (ttlMinutes !== undefined && ttlMinutes !== null && Number(ttlMinutes) > 0) {
      cmd.ttlMinutes = Number(ttlMinutes)
    }
    sendCommand(cmd)
    return true
  }

  function toggleFavorite(uid) {
    var target = String(uid || "")
    if (!target) return
    var next = favorites.slice()
    var idx = next.indexOf(target)
    if (idx >= 0) next.splice(idx, 1)
    else next.push(target)
    favorites = next
    sendCommand({ op: "save_preferences", patch: { favorites: next } })
  }

  function isFavorite(uid) {
    return favorites.indexOf(String(uid || "")) >= 0
  }

  function updateSettings(command) {
    if (settingsTag) return
    errorCode = ""
    noticeKey = ""
    settingsTag = sendCommand(command)
  }

  function savePreferences(patch) {
    updateSettings({ op: "save_preferences", patch: patch })
  }

  function upsertProvider(providerObj, secret) {
    updateSettings({ op: "upsert_provider", provider: providerObj, secret: String(secret || "") })
  }

  function removeProvider(providerId) {
    updateSettings({ op: "remove_provider", providerId: String(providerId || "") })
  }

  function startOAuthLogin(providerObj) {
    updateSettings({ op: "oauth_login", provider: providerObj })
  }

  function discoverLan() {
    discoveredServers = []
    discoverTag = sendCommand({ op: "discover" })
  }

  function signOutAll() {
    updateSettings({ op: "signout_all" })
  }

  function loadPreviewMock() {
    var mock = Model.buildPreviewMock()
    initialized = true
    generation = 1
    phase = "connected"
    applyConfigPayload(mock.config)
    entities = mock.snapshot.entities
    scenes = mock.snapshot.scenes
    cameras = mock.snapshot.cameras
    rooms = mock.snapshot.rooms
    roomReadings = mock.snapshot.roomReadings
    presence = mock.snapshot.presence
    providerStatus = { keel: { phase: "connected", kind: "keel", error: "" } }
  }
}
