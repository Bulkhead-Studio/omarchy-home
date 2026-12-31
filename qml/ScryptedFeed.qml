// Read the optional plugin via Omarchy's native IPC registry. The binding
// observes the publisher's state, including a plugin being added or removed.
// Only an open Cameras tab can request work. No persistent subscriptions.
import QtQuick
import Quickshell
import qs.Commons as Commons
import "Model.js" as Model

QtObject {
  id: root
  required property bool active
  readonly property string target: "studio.bulkhead.scrypted.cameras"
  readonly property var feed: {
    if (!active) return null
    const registryRevision = Commons.IpcRegistry.revision
    const result = Commons.IpcRegistry.call(target, "inventory", [])
    return result.ran ? Model.parseCameraFeed(result.output, Quickshell.env("XDG_RUNTIME_DIR")) : null
  }
  readonly property var cameras: feed?.cameras ?? []
  readonly property bool available: !!feed?.initialized
  readonly property int revision: feed?.revision ?? -1
  readonly property string message: {
    if (!active) return ""
    if (!feed) return "scryptedUnavailable"
    if (!available || (!cameras.length && feed.busy)) return "scryptedLoading"
    if (!feed.configured) return "scryptedSetup"
    if (feed.error) return "scryptedError"
    if (feed.allHidden) return "scryptedHidden"
    return cameras.length ? "" : "emptyCameras"
  }

  function refresh(request) {
    if (active && available) Commons.IpcRegistry.call(target, "refresh", [request])
  }
  function openPip(id) {
    if (!active || !cameras.some(c => c.nativeId === id && c.reachable)) return false
    return Commons.IpcRegistry.call(target, "openPip", [id]).output === "true"
  }

  // Defer writes until the read-only IPC binding has finished evaluating.
  // callLater coalesces calls by function, so these must be distinct.
  function requestInventory() { refresh("open") }
  function requestImages() { if (cameras.length) refresh("thumbnails") }
  onAvailableChanged: if (available) Qt.callLater(requestInventory)
  onRevisionChanged: if (revision >= 0) Qt.callLater(requestImages)

  property Timer thumbnails: Timer {
    running: root.active && root.cameras.length > 0 && root.feed.refreshSeconds > 0
    interval: Math.max(1, root.feed?.refreshSeconds ?? 0) * 1000
    repeat: true
    onTriggered: root.refresh("thumbnails")
  }
  property Timer playback: Timer {
    running: root.active && root.cameras.some(c => !!c.playback)
    interval: 4000
    repeat: true
    onTriggered: root.refresh("playback")
  }
}
