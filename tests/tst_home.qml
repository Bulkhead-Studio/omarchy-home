// Offscreen Qt Quick Test for Model.js and HomeState.qml (runs headless without omarchy-shell).
import QtQuick
import QtTest
import "../qml"
import "../qml/Model.js" as Model

TestCase {
  name: "OmarchyHome"

  Component { id: stateComp; HomeState {} }
  property var ctrl
  property var commands
  property var startGens
  property int stopCount

  function init() {
    commands = []
    startGens = []
    stopCount = 0
    ctrl = createTemporaryObject(stateComp, this)
    ctrl.bridgeCommand.connect(function(cmd) { commands = commands.concat([cmd]) })
    ctrl.bridgeStartRequested.connect(function(gen) { startGens = startGens.concat([gen]) })
    ctrl.bridgeStopRequested.connect(function() { stopCount++ })
  }

  function test_sanitize_neutralizes_markup_tracker_and_bidi() {
    var payload = 'Hallway <img src="https://example.invalid/px"> <b>Lamp</b>\u202e\n\x07'
    var clean = Model.sanitizePlainText(payload, 80)
    compare(clean.indexOf("<"), -1)
    compare(clean.indexOf(">"), -1)
    compare(clean.indexOf("img"), -1)
    compare(clean, "Hallway Lamp")

    var tip = Model.sanitizeTooltip("Living & <script>alert(1)</script> Room")
    compare(tip.indexOf("<"), -1)
    compare(tip.indexOf("&"), -1)
    verify(tip.indexOf("Living") >= 0)
  }

  function test_url_pin_and_provider_id_validation() {
    verify(Model.isValidProviderId("keel"))
    verify(Model.isValidProviderId("ha-main_1"))
    verify(!Model.isValidProviderId("Bad Id"))
    verify(!Model.isValidProviderId(""))

    verify(Model.isValidUrlDraft("https://192.0.2.10:7421"))
    verify(Model.isValidUrlDraft("https://ha.example"))
    verify(!Model.isValidUrlDraft("https://user:pass@192.0.2.10:7421"))
    verify(!Model.isValidUrlDraft("https://192.0.2.10:7421?token=x"))
    verify(!Model.isValidUrlDraft("javascript:alert(1)"))

    verify(Model.isValidTlsPinDraft(""))
    verify(Model.isValidTlsPinDraft("sha256:" + "a".repeat(64)))
    verify(!Model.isValidTlsPinDraft("deadbeef"))
  }

  function test_on_demand_zero_idle_lifecycle_and_generation_fencing() {
    compare(ctrl.bridgeRunning, false)
    ctrl.panelOpened()
    compare(ctrl.bridgeRunning, true)
    compare(startGens, [1])

    // Stale generation (0) or wrong protocolVersion must be rejected.
    compare(ctrl.handleBridgeEvent({ protocolVersion: 1, generation: 0, ev: "phase", phase: "connected" }), false)
    compare(ctrl.handleBridgeEvent({ protocolVersion: 99, generation: 1, ev: "phase", phase: "connected" }), false)
    compare(ctrl.phase, "idle")

    // Current generation event is accepted.
    compare(ctrl.handleBridgeEvent({ protocolVersion: 1, generation: 1, ev: "phase", phase: "connected" }), true)
    compare(ctrl.phase, "connected")

    // Closing panel stops bridge when idle under on-demand mode.
    ctrl.panelClosed()
    ctrl.stopIfIdle()
    compare(stopCount, 1)
    compare(ctrl.bridgeRunning, false)

    // Persistent mode keeps bridge alive across panel close.
    ctrl.applyConfigPayload({
      connectionMode: "persistent",
      demoMode: true,
      providers: [],
      favorites: [],
      hiddenEntities: [],
      barPinnedEntities: [],
      cameras: { mode: "off", refreshSeconds: 5 }
    })
    compare(ctrl.bridgeRunning, true)
    ctrl.stopIfIdle()
    compare(ctrl.bridgeRunning, true)
  }

  function test_privileged_two_step_confirm_and_session_locked_guardrail() {
    ctrl.loadPreviewMock()
    ctrl.bridgeRunning = true

    // First toggle on privileged lock asks for confirmation instead of writing immediately.
    compare(ctrl.toggleEntity("demo:front_door_lock", false), false)
    compare(ctrl.pendingConfirmUid, "demo:front_door_lock")
    compare(commands.length, 0)

    // While session is locked, even a confirmed unlock is blocked.
    ctrl.sessionLocked = true
    compare(ctrl.toggleEntity("demo:front_door_lock", true), false)
    compare(ctrl.errorCode, "errorSessionLocked")
    compare(commands.length, 0)

    // Once unlocked, confirmed toggle sends command and clears pendingConfirmUid.
    ctrl.sessionLocked = false
    compare(ctrl.toggleEntity("demo:front_door_lock", true), true)
    compare(ctrl.pendingConfirmUid, "")
    compare(commands.length, 1)
    compare(commands[0].op, "set_entity")
    compare(commands[0].patch.locked, false)
  }

  function test_provider_health_clears_across_sessions() {
    ctrl.panelOpened()
    const snap = { protocolVersion:1, generation:ctrl.generation, ev:"snapshot",
      providers:{studio:{kind:"keel", phase:"connected", serverStatus:{pendingHkOps:0}}} }
    verify(ctrl.handleBridgeEvent(snap))
    compare(ctrl.providerStatus.studio.serverStatus.pendingHkOps, 0)
    ctrl.panelClosed()
    ctrl.stopIfIdle()
    verify(!ctrl.handleBridgeEvent(snap))
    compare(Object.keys(ctrl.providerStatus).length, 0)
    ctrl.panelOpened()
    verify(!ctrl.handleBridgeEvent(snap))
    compare(Object.keys(ctrl.providerStatus).length, 0)
    snap.generation = ctrl.generation
    verify(ctrl.handleBridgeEvent(snap))
    verify(ctrl.handleBridgeEvent({protocolVersion:1, generation:ctrl.generation, ev:"config", config:{providers:[]}}))
    compare(Object.keys(ctrl.providerStatus).length, 0)
    verify(ctrl.handleBridgeEvent(snap))
    ctrl.bridgeRunning = false
    compare(Object.keys(ctrl.providerStatus).length, 0)
    compare(commands.length, 0)
  }

  function test_scrypted_tab_does_not_require_keel_cameras_and_preview_mock_is_pure() {
    ctrl.loadPreviewMock()
    compare(ctrl.entities.length, 4)
    compare(ctrl.scenes.length, 2)
    compare(ctrl.activeCount, 3)
    compare(startGens.length, 0)
    compare(commands.length, 0)

    ctrl.cameras = []
    ctrl.demoMode = false
    verify(ctrl.showCamerasTab)
    ctrl.cameraMode = "off"
    verify(!ctrl.showCamerasTab)
  }

  function test_scrypted_feed_constrains_ids_images_and_labels() {
    const data = {version:1, configured:true, refreshSeconds:9999, cameras:[
      {id:"a:1", name:"Door <img src=x>", room:"<b>Hall</b>", online:true, snapshotTs:42, path:"/tmp/other"},
      {id:"a:1", name:"Duplicate"}, {id:"../foo"}, {id:"x/y"}, {id:"%2f"}, {id:"x".repeat(65)},
      {id:"b", name:"Door", online:false, snapshotTs:50, playback:"other"}
    ]}
    const feed = Model.parseCameraFeed(JSON.stringify(data), "/run/test")
    compare(feed.refreshSeconds, 30)
    compare(feed.cameras.map(c => c.name), ["Door", "Door"])
    compare(feed.cameras[0].room, "Hall")
    compare(feed.cameras[0].thumbnail, "file:///run/test/omarchy-scrypted/snap-a%3A1.jpg?v=42")
    compare(feed.cameras[1].thumbnail, "")
    compare(feed.cameras[1].playback, "")
    compare(Model.parseCameraFeed(JSON.stringify(data), "").cameras[0].thumbnail, "")
    data.configured = false
    compare(Model.parseCameraFeed(JSON.stringify(data), "/run/test").cameras.length, 0)
    data.version = 2
    compare(Model.parseCameraFeed(JSON.stringify(data), ""), null)
    compare(Model.parseCameraFeed("bad", ""), null)
  }

  function test_grouping_and_filtering() {
    ctrl.loadPreviewMock()
    var favSections = Model.filterAndGroupEntities(ctrl.entities, ["demo:office_desk_lamp"], [], "favorites", "", "room")
    compare(favSections.length, 1)
    compare(favSections[0].entities.length, 1)
    compare(favSections[0].entities[0].uid, "demo:office_desk_lamp")

    var roomSections = Model.filterAndGroupEntities(ctrl.entities, [], [], "rooms", "office", "room")
    compare(roomSections.length, 1)
    compare(roomSections[0].title, "Office")
    compare(roomSections[0].entities.length, 2)
  }

  function test_overview_and_direct_tiles() {
    ctrl.loadPreviewMock()
    var groups = Model.roomsFor(ctrl.entities, [], ["demo:living_ceiling"], "room")
    compare(groups.length, 2)
    var office = groups.find(g => g.title === "Office")
    compare(office.active, 2)
    var parts = Model.deviceSections(office.entities, ctrl.scenes, [])
    compare(parts[0].kind, "direct")
    compare(parts[0].items.length, 2)
    compare(parts[0].items[0].domain, "light")
    compare(parts[0].items[1].domain, "climate")
    compare(parts[1].kind, "scene")
    compare(parts[1].items.length, 1)
    var ac = office.entities.find(e => e.domain === "climate")
    compare(Model.nextTemperature(ac, 1), 22.5)
    compare(Model.nextTemperature(ac, 100), 30)
    compare(Model.nextTemperature(ac, -100), 16)
    var second = Object.assign({}, ac, { uid:"second", rawKind:"thermostat" })
    var best = Model.deviceSections([second, ac], [], [])
    compare(best[0].items[0].uid, ac.uid)
    compare(Model.deviceSections([ac, second], [], ["second"])[0].items[0].uid, "second")
    var onlySensor = {uid:"s",name:"Temperature",domain:"temperature",room:"Study",reachable:true,state:{value:23}}
    compare(Model.roomsFor([onlySensor], [], [], "room")[0].title, "Study")
    compare(Model.deviceSections([onlySensor], [], [])[0].kind, "status")
  }

  function test_settings_result_and_confirm_exact_action() {
    ctrl.loadPreviewMock()
    ctrl.bridgeRunning = true
    ctrl.savePreferences({demoMode: false})
    compare(ctrl.noticeKey, "")
    verify(ctrl.settingsTag !== "")
    ctrl.handleBridgeEvent({protocolVersion:1,generation:1,ev:"result",tag:commands[0].tag,ok:false,error:"invalidConfig"})
    compare(ctrl.errorCode, "invalidConfig")
    compare(ctrl.settingsTag, "")
    compare(ctrl.noticeKey, "")
    ctrl.savePreferences({demoMode: true})
    ctrl.handleBridgeEvent({protocolVersion:1,generation:1,ev:"result",tag:commands[1].tag,ok:true})
    compare(ctrl.noticeKey, "noticeSaved")
    var lock = ctrl.findEntity("demo:front_door_lock")
    verify(!ctrl.setEntity(lock.uid, {locked:true}, false))
    verify(ctrl.confirmPending())
    compare(commands[2].patch.locked, true)
    verify(!ctrl.confirmPending())
    var tv = {uid:"tv",domain:"media_player",rawKind:"television",controllable:true,reachable:true,state:{on:true}}
    ctrl.entities = [tv]
    verify(ctrl.toggleEntity("tv",false))
    compare(commands[3].patch.on, false)
  }

  function test_deferred_ipc_on_demand_and_error_keys_and_bar_pin() {
    compare(Model.errorKeyFor("tlsPinMismatch"), "errorTlsPin")
    compare(Model.errorKeyFor("authError"), "errorAuth")
    compare(Model.errorKeyFor("plaintextForbidden"), "errorPlaintextForbidden")
    compare(Model.errorKeyFor("unknownCode"), "errorUnknown")

    // Calling IPC toggle before bridge has loaded starts bridge and executes once snapshot arrives.
    compare(ctrl.bridgeRunning, false)
    verify(ctrl.ipcToggleEntity("demo:office_desk_lamp"))
    compare(ctrl.bridgeRunning, true)
    compare(startGens, [1])
    compare(commands.length, 0)

    var mock = Model.buildPreviewMock()
    verify(ctrl.handleBridgeEvent({
      protocolVersion: 1,
      generation: 1,
      ev: "snapshot",
      demoMode: true,
      entities: mock.snapshot.entities,
      scenes: mock.snapshot.scenes,
      cameras: mock.snapshot.cameras,
      rooms: mock.snapshot.rooms,
      roomReadings: mock.snapshot.roomReadings,
      presence: mock.snapshot.presence,
      providers: {}
    }))
    compare(commands.length, 1)
    compare(commands[0].op, "set_entity")
    compare(commands[0].uid, "demo:office_desk_lamp")
    compare(commands[0].patch.on, false)

    // Pinned bar entity label formats cleanly.
    var fakeStrings = { t: function(k) { return k } }
    var pinned = Model.barPinnedLabel(mock.snapshot.entities, ["demo:office_desk_lamp"], fakeStrings)
    compare(pinned, "78%")
  }

  function test_tailscale_and_keel_tls_pin_policy() {
    verify(Model.isIpLiteral("https://192.0.2.10:7421"))
    verify(Model.isIpLiteral("https://[fd7a:115c::1]:7421"))
    verify(Model.isIpLiteral("http://127.0.0.1:7420"))
    verify(!Model.isIpLiteral("https://keel.example.ts.net"))
    verify(!Model.isIpLiteral("https://keel.example.com:7421"))
    verify(!Model.isIpLiteral(""))

    verify(Model.isTailscaleHost("https://keel.example.ts.net"))
    verify(Model.isTailscaleHost("https://keel.example.ts.net:7421/"))
    verify(!Model.isTailscaleHost("https://192.0.2.10:7421"))
    verify(!Model.isTailscaleHost("https://not-ts.net"))
    verify(!Model.isTailscaleHost("https://.ts.net"))

    // Tailscale & CA DNS hostnames do not require a 64-hex pin; LAN IPs still do; loopback HTTP does not.
    compare(Model.keelRequiresTlsPin("https://keel.example.ts.net"), false)
    compare(Model.keelRequiresTlsPin("https://keel.example.com"), false)
    compare(Model.keelRequiresTlsPin("https://192.0.2.10:7421"), true)
    compare(Model.keelRequiresTlsPin("https://[fd7a:115c::1]:7421"), true)
    compare(Model.keelRequiresTlsPin("http://127.0.0.1:7420"), false)
  }

  function test_sanitize_alert_neutralizes_markup_and_path_traversal() {
    compare(Model.alertGlyph("doorbell"), "\u{F009A}")
    compare(Model.alertGlyph("safety"), "\u{F0026}")
    compare(Model.alertGlyph("security"), "\u{F068A}")

    var clean = Model.sanitizeAlert({
      id: "al-1",
      kind: "doorbell",
      uid: "keel:doorbell_1",
      title: 'Front <img src="https://evil.invalid/px"> <b>Doorbell</b>\u202e',
      room: "<b>Entryway</b>",
      message: "<script>alert(1)</script>ring",
      ts: "2027-01-02T11:38:21Z",
      isTest: false,
      snapshotPath: "/run/user/1000/omarchy-home/../../etc/shadow.jpg",
      cameraId: "../escape",
      action: {
        label: 'Unlock <img src="x"> Door',
        targetUid: "keel:front_lock",
        patch: { locked: false },
        sceneUid: "",
        privileged: true
      }
    })
    verify(clean !== null)
    compare(clean.title.indexOf("<"), -1)
    compare(clean.title.indexOf("img"), -1)
    compare(clean.title, "Front Doorbell")
    compare(clean.room, "Entryway")
    compare(clean.message, "alert(1) ring")
    compare(clean.snapshotPath, "")
    compare(clean.cameraId, "")
    compare(clean.action.label, "Unlock Door")
    compare(clean.action.privileged, true)

    // Reject URLs, non-image paths, and relative traversal; allow clean runtime image path.
    compare(Model.sanitizeAlert({ id: "2", title: "X", snapshotPath: "https://evil.invalid/px.jpg" }).snapshotPath, "")
    compare(Model.sanitizeAlert({ id: "3", title: "X", snapshotPath: "/etc/passwd" }).snapshotPath, "")
    compare(Model.sanitizeAlert({ id: "4", title: "X", snapshotPath: "../a.png" }).snapshotPath, "")
    var okSnap = Model.sanitizeAlert({
      id: "5",
      title: "Leak",
      kind: "safety",
      snapshotPath: "/run/user/1000/omarchy-home/still-1234.jpg",
      cameraId: "cam:1"
    })
    compare(okSnap.snapshotPath, "/run/user/1000/omarchy-home/still-1234.jpg")
    compare(okSnap.cameraId, "cam:1")
    compare(Model.sanitizeAlert({}), null)
  }

  function test_alerts_persistent_bridge_and_zero_idle_default() {
    // Default mode remains strictly zero-idle.
    compare(ctrl.alertsEnabled, false)
    compare(ctrl.alertsAutoPopup, true)
    compare(ctrl.needsPersistentBridge, false)
    compare(ctrl.bridgeRunning, false)

    ctrl.applyConfigPayload({
      connectionMode: "on-demand",
      demoMode: true,
      providers: [],
      favorites: [],
      hiddenEntities: [],
      barPinnedEntities: [],
      cameras: { mode: "off", refreshSeconds: 5 },
      alerts: { enabled: false, autoPopup: true }
    })
    compare(ctrl.alertsEnabled, false)
    compare(ctrl.needsPersistentBridge, false)
    compare(ctrl.bridgeRunning, false)

    // Opting into alerts enables persistent bridge so live events can arrive while panel is closed.
    ctrl.applyConfigPayload({
      connectionMode: "on-demand",
      demoMode: true,
      providers: [],
      favorites: [],
      hiddenEntities: [],
      barPinnedEntities: [],
      cameras: { mode: "off", refreshSeconds: 5 },
      alerts: { enabled: true, autoPopup: false }
    })
    compare(ctrl.alertsEnabled, true)
    compare(ctrl.alertsAutoPopup, false)
    compare(ctrl.needsPersistentBridge, true)
    compare(ctrl.bridgeRunning, true)
    ctrl.stopIfIdle()
    compare(ctrl.bridgeRunning, true)

    // Turning alerts back off restores zero-idle shutdown.
    ctrl.applyConfigPayload({
      connectionMode: "on-demand",
      demoMode: true,
      providers: [],
      favorites: [],
      hiddenEntities: [],
      barPinnedEntities: [],
      cameras: { mode: "off", refreshSeconds: 5 },
      alerts: { enabled: false, autoPopup: true }
    })
    compare(ctrl.needsPersistentBridge, false)
    ctrl.stopIfIdle()
    compare(ctrl.bridgeRunning, false)
  }

  function test_live_alert_handling_test_refusal_and_privileged_guardrails() {
    ctrl.loadPreviewMock()
    ctrl.bridgeRunning = true
    var arrived = []
    ctrl.alertArrived.connect(function(a) { arrived = arrived.concat([a]) })

    // Test alert must refuse action execution even if an action payload was attached.
    verify(ctrl.handleBridgeEvent({
      protocolVersion: 1,
      generation: ctrl.generation,
      ev: "alert",
      alert: {
        id: "test-1",
        kind: "doorbell",
        uid: "system:test_alert",
        title: "Front Doorbell",
        room: "Entryway",
        message: "test",
        ts: "2027-01-02T11:38:21Z",
        isTest: true,
        action: {
          label: "Unlock",
          targetUid: "demo:front_door_lock",
          patch: { locked: false },
          sceneUid: "",
          privileged: true
        }
      }
    }))
    compare(ctrl.alertSeq, 1)
    compare(arrived.length, 1)
    compare(ctrl.activeAlert.isTest, true)
    compare(ctrl.runAlertAction(ctrl.activeAlert), false)
    compare(ctrl.runAlertAction({
      isTest: true,
      action: { label: "Unlock", targetUid: "demo:front_door_lock", patch: { locked: false }, privileged: true }
    }), false)
    compare(commands.length, 0)

    // Live alert with privileged action must fail closed when sessionLocked and require two-step confirm when unlocked.
    verify(ctrl.handleBridgeEvent({
      protocolVersion: 1,
      generation: ctrl.generation,
      ev: "alert",
      alert: {
        id: "live-1",
        kind: "doorbell",
        uid: "demo:doorbell",
        title: "Front Doorbell",
        room: "Entryway",
        message: "doorbell",
        ts: "2027-01-02T11:39:00Z",
        isTest: false,
        action: {
          label: "Unlock Front Door",
          targetUid: "demo:front_door_lock",
          patch: { locked: false },
          sceneUid: "",
          privileged: true
        }
      }
    }))
    compare(ctrl.alertSeq, 2)
    compare(arrived.length, 2)

    ctrl.sessionLocked = true
    compare(ctrl.runAlertAction(ctrl.activeAlert), false)
    compare(ctrl.errorCode, "errorSessionLocked")
    compare(ctrl.pendingConfirmUid, "")
    compare(commands.length, 0)

    ctrl.sessionLocked = false
    ctrl.errorCode = ""
    compare(ctrl.runAlertAction(ctrl.activeAlert), false)
    compare(ctrl.pendingConfirmUid, "demo:front_door_lock")
    compare(commands.length, 0)

    verify(ctrl.confirmPending())
    compare(commands.length, 1)
    compare(commands[0].op, "set_entity")
    compare(commands[0].patch.locked, false)
    compare(commands[0].source, "alert")

    // Privileged scene alert action also fails closed when sessionLocked is true.
    ctrl.sessionLocked = true
    compare(ctrl.runAlertAction({
      isTest: false,
      action: { label: "Good Night", targetUid: "", patch: {}, sceneUid: "demo:scene_good_night", privileged: true }
    }), false)
    compare(ctrl.errorCode, "errorSessionLocked")
    compare(commands.length, 1)

    ctrl.dismissAlert()
    compare(ctrl.activeAlert, null)

    // triggerTestAlert sends op: "test_alert" in live mode and creates local isTest alert in preview mode.
    verify(ctrl.triggerTestAlert(false))
    compare(commands.length, 2)
    compare(commands[1].op, "test_alert")
    verify(ctrl.triggerTestAlert(true))
    compare(commands.length, 2)
    compare(ctrl.activeAlert.isTest, true)
  }
}
