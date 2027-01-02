.pragma library

// Pure, side-effect-free model & UI safety helpers for studio.bulkhead.home.
// Compatible with Qt6 QML JavaScript engine (no Node APIs).

var PROTOCOL_VERSION = 1

var DOMAIN_GLYPHS = {
  light_on: "\u{F0335}",
  light_off: "\u{F0336}",
  "switch": "\u{F0521}",
  outlet: "\u{F06A5}",
  climate: "\u{F050F}",
  fan: "\u{F0210}",
  humidifier: "\u{F058E}",
  cover: "\u{F00AC}",
  garage_door: "\u{F06D9}",
  lock_locked: "\u{F033E}",
  lock_unlocked: "\u{F033F}",
  security_system: "\u{F068A}",
  valve: "\u{F058C}",
  media_player: "\u{F04C3}",
  television: "\u{F0502}",
  button: "\u{F0241}",
  select: "\u{F0068}",
  temperature: "\u{F050F}",
  humidity: "\u{F058E}",
  co2: "\u{F0D43}",
  air_quality: "\u{F0D43}",
  illuminance: "\u{F0335}",
  pressure: "\u{F050F}",
  binary_sensor: "\u{F081A}",
  sensor: "\u{F0208}",
  camera: "\u{F0567}",
  scene: "\u{F0068}"
}

var ALERT_GLYPHS = {
  doorbell: "\u{F009A}",
  safety: "\u{F0026}",
  security: "\u{F068A}"
}

function alertGlyph(kind) {
  return ALERT_GLYPHS[String(kind || "")] || ALERT_GLYPHS.safety
}

function sanitizePlainText(value, maxLen) {
  var limit = maxLen > 0 ? maxLen : 80
  if (value === undefined || value === null) return ""
  var text = String(value)
  // Strip markup tags and neutralize angle brackets even if untrusted text enters AutoText elsewhere.
  text = text.replace(/<[^>]*>/g, " ")
  text = text.replace(/[<>]/g, "")
  text = text.replace(/[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, " ")
  text = text.replace(/\s+/g, " ").trim()
  if (text.length > limit) return text.slice(0, Math.max(1, limit - 1)) + "\u2026"
  return text
}

function sanitizeTooltip(value) {
  var clean = sanitizePlainText(value, 140)
  return clean.replace(/&/g, "and")
}

function isValidProviderId(raw) {
  return /^[a-z0-9][a-z0-9_-]{0,47}$/.test(String(raw || "").trim())
}

function isValidUrlDraft(raw) {
  var text = String(raw || "").trim()
  if (!text || text.length > 256) return false
  if (!/^https?:\/\/[^\s/?#@]+(?::\d{1,5})?\/?$/i.test(text)) return false
  if (text.indexOf("@") !== -1 || text.indexOf("?") !== -1 || text.indexOf("#") !== -1) return false
  return true
}

function isValidTlsPinDraft(raw) {
  var text = String(raw || "").trim()
  if (!text) return true
  if (text.toLowerCase().indexOf("sha256:") === 0) text = text.slice(7)
  var hex = text.replace(/:/g, "")
  return /^[0-9a-fA-F]{64}$/.test(hex)
}

function _extractHost(raw) {
  var text = String(raw || "").trim()
  if (!text) return ""
  var m = text.match(/^https?:\/\/(\[[^\]]+\]|[^/:?#\s]+)(?::\d{1,5})?(?:\/.*)?$/i)
  if (m) return m[1].toLowerCase()
  if (text.indexOf("://") !== -1) return ""
  if (text.charAt(0) === "[") {
    var end = text.indexOf("]")
    return end > 1 ? text.slice(0, end + 1).toLowerCase() : ""
  }
  var slash = text.indexOf("/")
  var bare = slash >= 0 ? text.slice(0, slash) : text
  if (bare.indexOf(":") !== -1 && bare.indexOf(":") === bare.lastIndexOf(":")) {
    bare = bare.slice(0, bare.indexOf(":"))
  }
  return bare.toLowerCase()
}

function isIpLiteral(url) {
  var host = _extractHost(url)
  if (!host) return false
  if (host.charAt(0) === "[" && host.charAt(host.length - 1) === "]") {
    var inner = host.slice(1, -1)
    return inner.indexOf(":") !== -1 && /^[0-9a-f:.]+$/i.test(inner)
  }
  if (host.indexOf(":") !== -1) {
    return /^[0-9a-f:.]+$/i.test(host)
  }
  var parts = host.split(".")
  if (parts.length !== 4) return false
  for (var i = 0; i < 4; i++) {
    if (!/^\d{1,3}$/.test(parts[i])) return false
    var n = Number(parts[i])
    if (n < 0 || n > 255) return false
  }
  return true
}

function isTailscaleHost(url) {
  var host = _extractHost(url).replace(/\.$/, "")
  if (!host || host.length <= 7 || isIpLiteral(host)) return false
  return /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.ts\.net$/.test(host)
}

function keelRequiresTlsPin(url) {
  var text = String(url || "").trim()
  if (!/^https:\/\//i.test(text)) return false
  return isIpLiteral(text)
}

function _sanitizeSnapshotPath(rawPath, runtimeDir) {
  if (typeof rawPath !== "string") return ""
  var p = rawPath.trim()
  if (!p || p.length > 512) return ""
  if (p.charAt(0) !== "/") return ""
  if (p.indexOf("..") !== -1 || p.indexOf("\\") !== -1) return ""
  if (/[\x00-\x1f\x7f?#<>]/.test(p)) return ""
  if (!/\.(?:jpe?g|png|svg)$/i.test(p)) return ""
  if (runtimeDir) {
    var base = String(runtimeDir).replace(/\/+$/, "")
    if (base && p.indexOf(base + "/") !== 0) return ""
  }
  return p
}

function _sanitizeAlertAction(raw) {
  if (!raw || typeof raw !== "object") return null
  var label = sanitizePlainText(raw.label, 60)
  var targetUid = sanitizePlainText(raw.targetUid, 128)
  var sceneUid = sanitizePlainText(raw.sceneUid, 128)
  if (!label || (!targetUid && !sceneUid)) return null
  var cleanPatch = {}
  if (raw.patch && typeof raw.patch === "object" && !Array.isArray(raw.patch)) {
    var allowedKeys = ["locked", "action", "on", "trigger", "mode"]
    for (var i = 0; i < allowedKeys.length; i++) {
      var k = allowedKeys[i]
      if (raw.patch[k] === undefined) continue
      var v = raw.patch[k]
      if (typeof v === "boolean") cleanPatch[k] = v
      else if (typeof v === "string") cleanPatch[k] = sanitizePlainText(v, 32)
    }
  }
  return {
    label: label,
    targetUid: targetUid,
    patch: cleanPatch,
    sceneUid: sceneUid,
    privileged: Boolean(raw.privileged)
  }
}

function sanitizeAlert(raw, runtimeDir) {
  if (!raw || typeof raw !== "object") return null
  var id = sanitizePlainText(raw.id, 96)
  var uid = sanitizePlainText(raw.uid, 128)
  var title = sanitizePlainText(raw.title, 80)
  if (!id && !uid && !title) return null
  var kindRaw = String(raw.kind || "").trim().toLowerCase()
  var kind = (kindRaw === "doorbell" || kindRaw === "safety" || kindRaw === "security") ? kindRaw : "safety"
  var tsRaw = sanitizePlainText(raw.ts, 40)
  var ts = (tsRaw && !isNaN(Date.parse(tsRaw))) ? tsRaw : ""
  var camIdRaw = String(raw.cameraId || "").trim()
  var cameraId = (/^[A-Za-z0-9._:-]{1,64}$/.test(camIdRaw) && camIdRaw.indexOf("..") === -1) ? camIdRaw : ""
  var isTest = Boolean(raw.isTest)
  return {
    id: id || (uid || kind) + ":" + (ts || "now"),
    kind: kind,
    uid: uid,
    title: title,
    room: sanitizePlainText(raw.room, 60),
    message: sanitizePlainText(raw.message, 120),
    ts: ts,
    isTest: isTest,
    snapshotPath: _sanitizeSnapshotPath(raw.snapshotPath, runtimeDir),
    cameraUid: sanitizePlainText(raw.cameraUid, 128),
    cameraRoom: sanitizePlainText(raw.cameraRoom, 60),
    cameraId: cameraId,
    action: isTest ? null : _sanitizeAlertAction(raw.action)
  }
}

function parseCsvList(raw, lowerCase) {
  var parts = String(raw || "").split(",")
  var out = []
  var seen = Object.create(null)
  for (var i = 0; i < parts.length; i++) {
    var item = sanitizePlainText(parts[i], 64)
    if (lowerCase) item = item.toLowerCase()
    if (!item || seen[item]) continue
    seen[item] = true
    out.push(item)
  }
  return out
}

function domainGlyph(entity) {
  if (!entity) return DOMAIN_GLYPHS.sensor
  var dom = String(entity.domain || "sensor")
  var st = entity.state || {}
  if (dom === "light") return st.on ? DOMAIN_GLYPHS.light_on : DOMAIN_GLYPHS.light_off
  if (dom === "lock") return st.locked ? DOMAIN_GLYPHS.lock_locked : DOMAIN_GLYPHS.lock_unlocked
  if (dom === "media_player" && entity.rawKind === "television") return DOMAIN_GLYPHS.television
  return DOMAIN_GLYPHS[dom] || DOMAIN_GLYPHS.sensor
}

function isEntityActive(entity) {
  if (!entity || !entity.reachable) return false
  var dom = String(entity.domain || "")
  var st = entity.state || {}
  if (dom === "lock") return st.locked === false
  if (dom === "cover" || dom === "garage_door") return Boolean(st.open)
  if (dom === "media_player") return Boolean(st.playing || st.on)
  if (dom === "security_system") return String(st.mode || "disarmed") !== "disarmed"
  if (dom === "binary_sensor") return Boolean(st.detected)
  return Boolean(st.on)
}

function hasExpandableControls(entity) {
  if (!entity || !entity.controllable || entity.nativeHkOnly) return false
  var dom = String(entity.domain || "")
  var caps = entity.capabilities || {}
  if (dom === "light") {
    return Boolean(caps.supportsBrightness || caps.supportsColorTemp || caps.supportsColor)
  }
  if (dom === "climate" || dom === "cover" || dom === "garage_door" || dom === "lock"
      || dom === "security_system" || dom === "valve" || dom === "media_player" || dom === "select") {
    return true
  }
  if (dom === "fan") return Boolean(caps.supportsSpeed || caps.supportsSwing || (caps.presetModes && caps.presetModes.length > 0))
  if (dom === "humidifier") return true
  return false
}

function formatDurationCompact(seconds) {
  var s = Math.max(0, Math.round(Number(seconds || 0)))
  if (s < 60) return s + "s"
  var mins = Math.floor(s / 60)
  if (mins < 60) return mins + "m"
  var hrs = Math.floor(mins / 60)
  var remM = mins % 60
  return remM > 0 ? (hrs + "h " + remM + "m") : (hrs + "h")
}

function stateSummary(entity, strings, formatNumber) {
  if (!entity) return ""
  var fmt = typeof formatNumber === "function" ? formatNumber : function(v, d) {
    return d !== undefined ? Number(v).toFixed(d) : String(v)
  }
  if (!entity.reachable) return strings.t("stateUnavailable")
  if (entity.nativeHkOnly) return strings.t("stateNativeHkOnly")
  if (entity.confirmation === "booting") return strings.t("stateBooting")
  if (entity.confirmation === "pending") return strings.t("statePending")

  var dom = String(entity.domain || "")
  var st = entity.state || {}
  var caps = entity.capabilities || {}

  if (dom === "light") {
    if (!st.on) return strings.t("stateOff")
    if (st.brightness !== undefined && st.brightness !== null) return fmt(st.brightness, 0) + "%"
    return strings.t("stateOn")
  }
  if (dom === "switch" || dom === "outlet") return st.on ? strings.t("stateOn") : strings.t("stateOff")
  if (dom === "climate") {
    if (st.on === false) return strings.t("stateOff")
    var parts = []
    if (st.targetTempC !== undefined && st.targetTempC !== null) parts.push(fmt(st.targetTempC, 1) + "\u00b0C")
    if (st.mode) parts.push(sanitizePlainText(st.mode, 16))
    return parts.length > 0 ? parts.join(" \u00b7 ") : (st.on ? strings.t("stateOn") : strings.t("stateOff"))
  }
  if (dom === "fan") {
    if (!st.on) return strings.t("stateOff")
    if (st.speed !== undefined && st.speed !== null) return fmt(st.speed, 0) + "%"
    return strings.t("stateOn")
  }
  if (dom === "humidifier") {
    if (!st.on) return strings.t("stateOff")
    if (st.targetHumidity !== undefined) return fmt(st.targetHumidity, 0) + "%"
    return strings.t("stateOn")
  }
  if (dom === "cover") {
    if (st.position !== undefined && st.position !== null) return fmt(st.position, 0) + "%"
    return st.open ? strings.t("stateOpen") : strings.t("stateClosed")
  }
  if (dom === "garage_door") return st.open ? strings.t("stateOpen") : strings.t("stateClosed")
  if (dom === "lock") return st.locked ? strings.t("stateLocked") : strings.t("stateUnlocked")
  if (dom === "security_system") return sanitizePlainText(st.mode || "disarmed", 24)
  if (dom === "valve") {
    if (!st.on) return strings.t("stateOff")
    if (st.remainingDuration > 0) return strings.t("remaining").arg(formatDurationCompact(st.remainingDuration))
    return strings.t("stateOn")
  }
  if (dom === "media_player") {
    var mp = []
    if (st.mediaTitle) mp.push(sanitizePlainText(st.mediaTitle, 24))
    else mp.push((st.playing || st.on) ? strings.t("stateOn") : strings.t("stateOff"))
    if (st.volume !== undefined && st.volume !== null) mp.push(fmt(st.volume, 0) + "%")
    return mp.join(" \u00b7 ")
  }
  if (dom === "select") return st.mode ? sanitizePlainText(st.mode, 24) : strings.t("chooseMode")
  if (dom === "button") return strings.t("btnPress")
  if (dom === "binary_sensor") return st.detected ? strings.t("stateOn") : strings.t("stateOff")
  if (st.value !== undefined && st.value !== null) {
    var unit = sanitizePlainText(caps.unit || st.unit || "", 12)
    var valStr = typeof st.value === "number" ? fmt(st.value, dom === "temperature" ? 1 : 0) : sanitizePlainText(st.value, 24)
    return unit ? (valStr + " " + unit) : valStr
  }
  return ""
}

function countActiveEntities(entities) {
  var list = Array.isArray(entities) ? entities : []
  var count = 0
  for (var i = 0; i < list.length; i++) {
    var e = list[i]
    if (e && e.controllable && isEntityActive(e)) count++
  }
  return count
}

function filterAndGroupEntities(entities, favorites, hiddenEntities, tab, query, groupBy) {
  var list = Array.isArray(entities) ? entities : []
  var favSet = Object.create(null)
  var hidSet = Object.create(null)
  var favList = Array.isArray(favorites) ? favorites : []
  var hidList = Array.isArray(hiddenEntities) ? hiddenEntities : []
  for (var i = 0; i < favList.length; i++) favSet[String(favList[i])] = true
  for (var j = 0; j < hidList.length; j++) hidSet[String(hidList[j])] = true

  var q = sanitizePlainText(query || "", 60).toLowerCase()
  var filtered = []
  for (var k = 0; k < list.length; k++) {
    var ent = list[k]
    if (!ent || !ent.uid) continue
    if (hidSet[ent.uid]) continue
    if (tab === "favorites" && !favSet[ent.uid]) continue
    if (tab === "rooms" && ent.nativeHkOnly && !q && !favSet[ent.uid]) continue
    if (q) {
      var hay = (String(ent.name || "") + " " + String(ent.room || "") + " " + String(ent.domain || "")).toLowerCase()
      if (hay.indexOf(q) === -1) continue
    }
    filtered.push(ent)
  }

  if (tab === "favorites") {
    return filtered.length > 0 ? [{ title: "", entities: filtered }] : []
  }

  var groups = Object.create(null)
  var order = []
  for (var m = 0; m < filtered.length; m++) {
    var item = filtered[m]
    var key = groupBy === "domain"
      ? sanitizePlainText(item.domain || "other", 32)
      : (sanitizePlainText(item.room || "", 60) || "Other")
    if (!groups[key]) {
      groups[key] = []
      order.push(key)
    }
    groups[key].push(item)
  }
  order.sort(function(a, b) {
    if (a === "Other") return 1
    if (b === "Other") return -1
    return a.toLowerCase().localeCompare(b.toLowerCase())
  })
  var sections = []
  for (var n = 0; n < order.length; n++) {
    sections.push({ title: order[n], entities: groups[order[n]] })
  }
  return sections
}

function fileUrlWithVersion(path, ts) {
  var p = String(path || "")
  if (!p) return ""
  var encoded = p.split("/").map(encodeURIComponent).join("/")
  return "file://" + encoded + (ts ? ("?v=" + String(ts)) : "")
}

var ERROR_KEY_MAP = {
  authError: "errorAuth",
  errorAuth: "errorAuth",
  tlsPinMismatch: "errorTlsPin",
  tlsError: "errorTlsPin",
  errorTlsPin: "errorTlsPin",
  connectionError: "errorConnection",
  errorConnection: "errorConnection",
  privilegedDenied: "errorPrivilegedDenied",
  errorPrivilegedDenied: "errorPrivilegedDenied",
  nativeHkOnly: "errorNativeHkOnly",
  errorNativeHkOnly: "errorNativeHkOnly",
  plaintextForbidden: "errorPlaintextForbidden",
  authCancelled: "errorAuthCancelled",
  noKeyring: "errorNoKeyring",
  keyringError: "errorNoKeyring",
  timeout: "errorTimeout",
  invalidUrl: "errorInvalidUrl",
  invalidTlsPin: "errorInvalidTlsPin",
  errorSessionLocked: "errorSessionLocked"
}

function errorKeyFor(code) {
  var key = String(code || "")
  return ERROR_KEY_MAP[key] || "errorUnknown"
}

function barPinnedLabel(entities, pinnedUids, strings, formatNumber) {
  var pins = Array.isArray(pinnedUids) ? pinnedUids : []
  var list = Array.isArray(entities) ? entities : []
  if (pins.length === 0 || list.length === 0) return ""
  var parts = []
  for (var i = 0; i < pins.length && parts.length < 2; i++) {
    var target = String(pins[i])
    for (var j = 0; j < list.length; j++) {
      if (list[j] && (list[j].uid === target || list[j].nativeId === target)) {
        var summary = stateSummary(list[j], strings, formatNumber)
        if (summary) parts.push(summary)
        break
      }
    }
  }
  return parts.join(" · ")
}

function buildPreviewMock() {
  return {
    config: {
      schemaVersion: 1,
      connectionMode: "on-demand",
      groupBy: "room",
      demoMode: true,
      favorites: ["demo:office_desk_lamp", "demo:office_ac", "demo:living_ceiling", "demo:front_door_lock"],
      hiddenEntities: [],
      barPinnedEntities: [],
      cameras: { mode: "scrypted-handoff", refreshSeconds: 5 },
      alerts: { enabled: false, autoPopup: true },
      providers: [
        {
          id: "keel",
          kind: "keel",
          name: "Keel Home",
          enabled: true,
          priority: 10,
          url: "https://192.0.2.10:7421",
          hasCredential: true
        }
      ]
    },
    snapshot: {
      demoMode: true,
      rooms: ["Office", "Living Room", "Entryway", "Garden"],
      presence: {
        providerId: "demo",
        anyResidentHome: true,
        residentsHomeCount: 2,
        guestsPresent: false,
        guestModeActive: false,
        canToggleGuestMode: true
      },
      roomReadings: [
        {
          room: "Office",
          readings: [
            { uid: "demo:office_temp", domain: "temperature", label: "Office Temp", value: 23.4, unit: "\u00b0C" },
            { uid: "demo:office_humidity", domain: "humidity", label: "Office Humidity", value: 46, unit: "%" }
          ]
        }
      ],
      entities: [
        {
          uid: "demo:office_desk_lamp",
          providerId: "demo",
          providerKind: "keel",
          nativeId: "office_desk_lamp",
          domain: "light",
          rawKind: "light",
          name: "Desk Lamp",
          room: "Office",
          reachable: true,
          controllable: true,
          privileged: false,
          confirmation: "confirmed",
          capabilities: { supportsBrightness: true, supportsColorTemp: true, supportsColor: true, minMired: 153, maxMired: 500, adaptiveLighting: true },
          state: { on: true, brightness: 78, colorTempMired: 310 }
        },
        {
          uid: "demo:office_ac",
          providerId: "demo",
          providerKind: "keel",
          nativeId: "office_ac",
          domain: "climate",
          rawKind: "heater_cooler",
          name: "Office AC",
          room: "Office",
          reachable: true,
          controllable: true,
          privileged: false,
          confirmation: "confirmed",
          capabilities: { minC: 16, maxC: 30, tempStep: 0.5, hvacModes: ["off", "cool", "heat", "auto"], supportsSwing: true, supportsFanSpeed: true },
          state: { on: true, mode: "cool", currentTempC: 23.4, targetTempC: 22.0, swing: false, fanSpeed: 60 }
        },
        {
          uid: "demo:living_ceiling",
          providerId: "demo",
          providerKind: "keel",
          nativeId: "living_ceiling",
          domain: "light",
          rawKind: "light",
          name: "Ceiling Lights",
          room: "Living Room",
          reachable: true,
          controllable: true,
          privileged: false,
          confirmation: "confirmed",
          capabilities: { supportsBrightness: true, supportsColorTemp: true, minMired: 153, maxMired: 454 },
          state: { on: true, brightness: 55, colorTempMired: 340 }
        },
        {
          uid: "demo:front_door_lock",
          providerId: "demo",
          providerKind: "keel",
          nativeId: "front_door_lock",
          domain: "lock",
          rawKind: "lock",
          name: "Front Door",
          room: "Entryway",
          reachable: true,
          controllable: true,
          privileged: true,
          confirmation: "confirmed",
          capabilities: {},
          state: { locked: true }
        }
      ],
      scenes: [
        { uid: "demo:scene_focus", providerId: "demo", nativeId: "scene_focus", name: "Focus Work", executability: "full", executableTargetCount: 2, unmanagedTargetCount: 0 },
        { uid: "demo:scene_good_night", providerId: "demo", nativeId: "scene_good_night", name: "Good Night", executability: "partial", executableTargetCount: 3, unmanagedTargetCount: 1 }
      ],
      cameras: [
        { uid: "demo:cam_front_door", providerId: "demo", cameraSource: "keel", nativeId: "cam_front_door", name: "Front Door", room: "Entryway", reachable: true }
      ]
    }
  }
}

// Room categories are a visual hint only. Always route actions by canonical UID.
var ROOM_ICONS = [
  [/living|lounge|family room/, "\u{F156D}"], [/kitchen|dining/, "\u{F0A70}"],
  [/garden|yard|patio|terrace/, "\u{F09F2}"], [/gym|fitness/, "\u{F01E6}"],
  [/entrance|entry|foyer/, "\u{F081A}"], [/hall|stairs/, "\u{F17C9}"],
  [/bath|toilet/, "\u{F1819}"], [/shower/, "\u{F09A1}"],
  [/kids|child|nursery/, "\u{F128D}"], [/bedroom/, "\u{F0FD1}"],
  [/office|desk/, "\u{F1239}"], [/study|library/, "\u{F125F}"],
  [/garage/, "\u{F06D9}"], [/lab/, "\u{F0096}"], [/automation/, "\u{F06D5}"]
]

function roomCategory(name) {
  for (var i = 0; i < ROOM_ICONS.length; i++)
    if (ROOM_ICONS[i][0].test(name.toLowerCase())) return i
  return ROOM_ICONS.length
}

function roomsFor(entities, favorites, hidden, groupBy) {
  var groups = filterAndGroupEntities(entities, favorites, hidden, "rooms", "", groupBy)
  for (var g of groups) {
    var cat = roomCategory(g.title)
    g.icon = groupBy === "domain" ? domainGlyph(g.entities[0])
      : (ROOM_ICONS[cat] ? ROOM_ICONS[cat][1] : "\u{F11D9}")
    g.active = countActiveEntities(g.entities)
    var available = g.entities.filter(function(e) { return e.controllable && e.reachable && !e.readOnly && !e.nativeHkOnly })
    g.available = available.length
    g.actions = available.filter(function(e) { return e.domain === "button" || (e.domain === "switch" && e.privileged) }).length
  }
  if (groupBy !== "domain") groups.sort(function(a, b) { return roomCategory(a.title) - roomCategory(b.title) })
  return groups
}

function adjustable(e) {
  if (!e || !e.controllable || e.nativeHkOnly || e.readOnly || e.privileged) return false
  return (e.domain === "light" && Boolean((e.capabilities || {}).supportsBrightness))
    || (e.domain === "climate" && typeof (e.state || {}).targetTempC === "number")
}

function nextTemperature(e, direction) {
  var caps = e.capabilities || {}
  var step = Number(caps.tempStep || 0.5)
  var t = Number(e.state.targetTempC) + direction * step
  return Math.max(Number(caps.minC || 16), Math.min(Number(caps.maxC || 30), Math.round(t * 10) / 10))
}

// Use one primary light and climate control. Every other device stays in the grid.
function deviceSections(list, scenes, favorites) {
  var lead = [], switches = [], actions = [], status = []
  for (var domain of ["light", "climate"]) {
    var candidates = list.filter(function(e) { return adjustable(e) && e.domain === domain })
    var reachable = candidates.filter(function(e) { return e.reachable })
    var preferred = reachable.find(function(e) { return favorites.indexOf(e.uid) >= 0 })
    var ac = reachable.find(function(e) { return e.rawKind === "heater_cooler" })
    if (reachable.length) lead.push(preferred || ac || reachable[0])
  }
  for (var e of list) {
    if (lead.indexOf(e) >= 0) continue
    if (!e.controllable || e.nativeHkOnly || e.readOnly) status.push(e)
    else if (e.domain === "button" || (e.domain === "switch" && e.privileged)) actions.push(e)
    else switches.push(e)
  }
  var quick = scenes.filter(function(s) { return !s.hasPrivilegedTargets && s.executability === "full" }).slice(0, 4)
  var result = [], offset = 0
  function add(kind, items, columns, title) {
    if (items.length === 0) return
    result.push({kind: kind, items: items, columns: columns, title: title || "", offset: offset})
    offset += items.length
  }
  add("direct", lead, lead.length)
  // Keep the first row stable across power changes and expose the most
  // frequently adjusted devices before simple switches.
  function rank(e) {
    if (favorites.indexOf(e.uid) >= 0) return 0
    return ["media_player", "fan", "cover", "light"].includes(e.domain) ? 1 : 2
  }
  switches.sort(function(a, b) { return rank(a) - rank(b) })
  var first = lead.length && quick.length ? 3 : switches.length
  add("device", switches.slice(0, first), Math.min(3, switches.length))
  add("action", actions, 2, "actions")
  if (lead.length) add("scene", quick, 2, "quickActions")
  add("device", switches.slice(first), 3, "moreDevices")
  add("status", status, 2, "readings")
  if (!lead.length && !actions.length) add("scene", quick, 2, "quickActions")
  return result
}

function tileGlyph(e) {
  if (e.domain === "climate") return e.rawKind === "thermostat" ? "\u{F0438}" : "\u{F0717}"
  if (e.domain === "binary_sensor") {
    return ({occupancy_sensor:"\u{F0826}", motion_sensor:"\u{F0D91}",
      leak_sensor:"\u{F058C}", smoke_sensor:"\u{F0392}"})[e.rawKind] || "\u{F012A}"
  }
  if (e.domain === "switch") return e.privileged ? "\u{F0499}" : "\u{F097E}"
  return domainGlyph(e)
}

// IPC contract v1. Only validated camera ids can address the Scrypted
// thumbnail cache. A peer cannot supply an arbitrary file or network URL.
function parseCameraFeed(raw, runtimeDir) {
  if (typeof raw !== "string" || raw.length > 65536) return null
  var data
  try { data = JSON.parse(raw) } catch (e) { return null }
  if (!data || data.version !== 1 || !Array.isArray(data.cameras)) return null
  var cameras = []
  var seen = new Set()
  for (var c of data.cameras.slice(0, 64)) {
    if (data.configured !== true || !c || c.hidden || typeof c.id !== "string" || !/^[A-Za-z0-9._:-]{1,64}$/.test(c.id)
        || c.id.includes("..") || seen.has(c.id)) continue
    seen.add(c.id)
    var stamp = Number(c.snapshotTs)
    var thumb = c.online === true && runtimeDir && Number.isSafeInteger(stamp) && stamp > 0
      ? fileUrlWithVersion(runtimeDir + "/omarchy-scrypted/snap-" + c.id + ".jpg", stamp) : ""
    cameras.push({
      uid: "scrypted:" + c.id, nativeId: c.id, cameraSource: "scrypted",
      name: sanitizePlainText(c.name, 64) || c.id, room: sanitizePlainText(c.room, 60),
      resolution: sanitizePlainText(c.resolution, 24), reachable: c.online === true,
      pinned: c.pinned === true, thumbnail: thumb,
      playback: ["paused", "muted", "playing"].includes(c.playback) ? c.playback : ""
    })
  }
  return {
    initialized: data.initialized === true, configured: data.configured === true,
    busy: !!data.busy, error: !!data.error, allHidden: !!data.allHidden,
    revision: Number.isInteger(data.revision) ? data.revision : 0,
    refreshSeconds: Math.min(30, Math.max(0, Number(data.refreshSeconds) || 0)),
    cameras: cameras
  }
}
