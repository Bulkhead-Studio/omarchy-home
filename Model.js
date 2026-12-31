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
    else mp.push(st.playing ? strings.t("stateOn") : strings.t("stateOff"))
    if (st.volume !== undefined && st.volume !== null) mp.push(fmt(st.volume, 0) + "%")
    return mp.join(" \u00b7 ")
  }
  if (dom === "select") return sanitizePlainText(st.mode || "", 24)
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
    // Environmental sensors live cleanly in Room Readings unless searched or starred.
    var isEnv = ent.domain === "temperature" || ent.domain === "humidity" || ent.domain === "co2"
      || ent.domain === "air_quality" || ent.domain === "illuminance" || ent.domain === "pressure"
    if (tab === "favorites" && !favSet[ent.uid]) continue
    if (tab === "rooms" && (isEnv || ent.nativeHkOnly) && !q && !favSet[ent.uid]) continue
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
      ],
      scryptedInstalled: true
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
