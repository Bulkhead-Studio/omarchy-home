import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model
import "controls"

Item {
  id: panel
  required property var ctrl
  required property var strings
  property QtObject bar: null
  property bool preview: false
  property bool panelOpen: false
  property real maxPanelHeight: Style.space(576)
  signal dismiss()

  property string page: "rooms"
  property bool settingsOpen: false
  property string room: ""
  property string expandedUid: ""
  property bool searching: false
  property bool showAll: false
  property int cursor: -1
  readonly property color ink: Commons.Color.popups.text
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.alpha(ink, 0.7)
  readonly property bool inSettings: settingsOpen || (ctrl.initialized && !ctrl.configured)
  readonly property var tabs: ctrl.showCamerasTab ? ["favorites", "rooms", "scenes", "cameras"] : ["favorites", "rooms", "scenes"]
  readonly property string tab: inSettings ? "settings" : tabs.indexOf(page) < 0 ? "rooms" : page
  readonly property bool useScrypted: ctrl.cameraMode === "scrypted-handoff" && !preview && !ctrl.demoMode
  ScryptedFeed {
    id: feed
    active: panel.useScrypted && panel.panelOpen && !panel.ctrl.sessionLocked
      && (panel.tab === "cameras" || (!!panel.ctrl.activeAlert && !panel.inSettings))
  }
  readonly property var cameraItems: useScrypted ? feed.cameras : ctrl.cameras
  readonly property string alertScryptedCameraId: {
    var al = panel.ctrl.activeAlert
    if (!al || !feed.active || !feed.cameras.length) return ""
    if (al.cameraId) {
      var exact = feed.cameras.find(c => c.reachable && c.nativeId === al.cameraId)
      if (exact) return exact.nativeId
    }
    var targetRoom = String(al.cameraRoom || al.room || "").trim().toLowerCase()
    if (targetRoom) {
      var byRoom = feed.cameras.find(c => c.reachable && String(c.room || "").trim().toLowerCase() === targetRoom)
      if (byRoom) return byRoom.nativeId
    }
    return ""
  }
  readonly property var groups: Model.roomsFor(ctrl.entities, ctrl.favorites, ctrl.hiddenEntities, ctrl.groupBy)
  readonly property var currentRoom: room ? groups.find(g => g.title === room) || null : null
  readonly property bool inRoom: tab === "rooms" && !!currentRoom && !searching
  readonly property var expanded: expandedUid ? ctrl.findEntity(expandedUid) : null
  readonly property var pending: ctrl.pendingConfirmUid ? ctrl.findEntity(ctrl.pendingConfirmUid) : null
  property string pendingScene: ""
  property string pendingSceneSource: "ui"
  readonly property var confirmScene: pendingScene ? ctrl.scenes.find(s => s.uid === pendingScene) : null
  readonly property var readings: {
    if (!inRoom || ctrl.groupBy === "domain") return []
    var r = ctrl.roomReadings.find(group => group.room === room)
    return r ? r.readings.filter(item => ctrl.hiddenEntities.indexOf(item.uid) < 0).slice(0, 2) : []
  }
  readonly property var sections: {
    if (inSettings || expanded) return []
    if (tab === "cameras") {
      var columns = ctrl.cameraMode === "stills" || width < Style.space(350) ? 1 : 2
      return [{kind: "camera", title: "sectionCameras", columns: columns, offset: 0, items: cameraItems}]
    }
    if (tab === "rooms" && !searching && !currentRoom)
      return [{ kind: "room", columns: 3, offset: 0, items: groups }]
    if (inRoom && !showAll)
      return Model.deviceSections(currentRoom.entities, ctrl.scenes, ctrl.favorites)
    var list = []
    if (tab === "scenes") {
      var q = filter.text.toLowerCase().trim()
      list = ctrl.scenes.filter(s => s.name.toLowerCase().includes(q))
    } else if (inRoom) list = currentRoom.entities
    else {
      var results = Model.filterAndGroupEntities(ctrl.entities, ctrl.favorites, ctrl.hiddenEntities, tab, filter.text, ctrl.groupBy)
      for (var group of results) list = list.concat(group.entities)
    }
    return list.length ? [{kind: tab === "scenes" ? "scene" : "row", columns: 2, offset: 0, items: list}] : []
  }
  readonly property int itemCount: sections.reduce((total, part) => total + part.items.length, 0)
  implicitHeight: chrome.implicitHeight + scroll.height
  onInSettingsChanged: resetPosition()
  onTabChanged: resetPosition()
  onItemCountChanged: if (cursor >= itemCount) cursor = -1

  function resetPosition() {
    cursor = -1
    scroll.contentY = 0
    ctrl.pendingConfirmUid = ""
    pendingScene = ""
    pendingSceneSource = "ui"
  }
  function resetOnClose() {
    settings.clearSecrets()
    settings.cancelEdit()
    expandedUid = ""
    searching = false
    filter.text = ""
    resetPosition()
  }
  function switchPage(name) {
    settingsOpen = false
    room = ""
    showAll = false
    page = name
    resetOnClose()
    forceActiveFocus()
  }
  function openSettings() {
    resetOnClose()
    settingsOpen = true
    forceActiveFocus()
  }
  function back() {
    if (pendingScene) { pendingScene = ""; pendingSceneSource = "ui" }
    else if (ctrl.pendingConfirmUid) ctrl.pendingConfirmUid = ""
    else if (ctrl.activeAlert && !inSettings) ctrl.dismissAlert()
    else if (inSettings && settings.editing) settings.cancelEdit()
    else if (inSettings && ctrl.configured) { settings.clearSecrets(); settingsOpen = false }
    else if (expandedUid) expandedUid = ""
    else if (searching) { searching = false; filter.text = "" }
    else if (showAll) showAll = false
    else if (inRoom) room = ""
    else { dismiss(); return }
    resetPosition()
    forceActiveFocus()
  }
  function refresh() {
    if (feed.active) feed.refresh("refresh")
    else if (!preview) ctrl.sendCommand({op:"refresh"})
  }
  function toggleSearch() {
    if (searching) { back(); return }
    expandedUid = ""
    searching = true
    resetPosition()
    filter.forceActiveFocus()
  }
  function openDetails(e) {
    if (!e || !Model.hasExpandableControls(e) || !e.reachable || e.readOnly) return
    expandedUid = e.uid
    resetPosition()
    forceActiveFocus()
  }
  function activate(kind, item) {
    if (!item || pending || confirmScene) return
    if (kind === "room") {
      room = item.title
      showAll = false
      resetPosition()
    } else if (kind === "camera") {
      if (!feed.openPip(item.nativeId)) ctrl.noticeKey = "scryptedError"
    } else if (kind === "scene") {
      if (item.executability === "native_hk_only") return
      if (item.hasPrivilegedTargets) pendingScene = item.uid
      else ctrl.activateScene(item.uid)
    } else if (kind === "direct" || item.domain === "select" || item.domain === "security_system") {
      openDetails(item)
    } else ctrl.toggleEntity(item.uid, false)
  }
  function selectedTile() {
    for (var i = 0; i < parts.count; i++) {
      var section = parts.itemAt(i)
      var local = cursor - section.part.offset
      if (local >= 0 && local < section.part.items.length) return section.delegateAt(local)
    }
    return null
  }
  function moveCursor(key) {
    var delta = key === Qt.Key_Left || key === Qt.Key_Up || key === Qt.Key_K ? -1 : 1
    var part = sections.find(s => cursor >= s.offset && cursor < s.offset + s.items.length)
    if (part && (key === Qt.Key_Down || key === Qt.Key_Up)) delta *= part.columns
    cursor = cursor < 0 ? 0 : Math.max(0, Math.min(itemCount - 1, cursor + delta))
    var tile = selectedTile()
    if (!tile) return
    var y = tile.mapToItem(content, 0, 0).y
    scroll.contentY = Math.max(0, Math.min(y, Math.max(scroll.contentY, y + tile.height - scroll.height)))
  }
  Keys.onPressed: event => {
    var key = Util.readingKey(event)
    if (key === Qt.Key_Escape) back()
    else if (inSettings) return
    else if (filter.activeFocus) {
      if (key !== Qt.Key_Down && key !== Qt.Key_Return && key !== Qt.Key_Enter) return
      forceActiveFocus()
      moveCursor(Qt.Key_Down)
    } else if (pending || confirmScene) return
    else if (key === Qt.Key_S) openSettings()
    else if (key === Qt.Key_R && !preview) refresh()
    else if (key === Qt.Key_Slash && tab !== "cameras") toggleSearch()
    else if (key === Qt.Key_Tab || key === Qt.Key_Backtab) {
      var i = tabs.indexOf(tab) + (key === Qt.Key_Backtab ? -1 : 1)
      switchPage(tabs[(i + tabs.length) % tabs.length])
    } else if (expanded) return
    else if ([Qt.Key_Left, Qt.Key_Right, Qt.Key_Down, Qt.Key_Up, Qt.Key_J, Qt.Key_K].includes(key)) moveCursor(key)
    else {
      var tile = selectedTile()
      if (!tile) return
      if (key === Qt.Key_Return || key === Qt.Key_Enter) tile.activate()
      else if (key === Qt.Key_E && tile.canOpen) tile.details()
      else if (key === Qt.Key_F && tile.entity) ctrl.toggleFavorite(tile.entry.uid)
      else if (key === Qt.Key_Space && tile.entity && tile.writable) {
        if (tile.direct) ctrl.toggleEntity(tile.entry.uid, false)
        else tile.activate()
      }
      else return
    }
    event.accepted = true
  }

  Column {
    id: chrome
    width: parent.width
    RowLayout {
      width: parent.width
      height: Style.space(34)
      spacing: Style.space(7)
      HomeLabel { text: "\u{F02DC}"; color: panel.accent; font.pixelSize: Style.font.iconLarge }
      HomeLabel {
        text: panel.strings.t("title") + (panel.inSettings ? " / " + panel.strings.t("tabSettings") : panel.ctrl.demoMode ? " · " + panel.strings.t("demo") : "")
        font.bold: true
        font.pixelSize: Style.font.title
      }
      Button {
        visible: !!panel.ctrl.presence && !panel.inSettings
        readonly property var presence: panel.ctrl.presence
        iconText: "\u{F0849}"
        iconSize: Style.font.icon
        fontSize: Style.font.bodySmall
        foreground: presence && presence.guestModeActive ? panel.accent : panel.dim
        text: !presence ? "" : presence.guestModeActive ? panel.strings.t("guestModeActive")
          : !presence.anyResidentHome ? panel.strings.t("presenceAway")
          : presence.residentsHomeCount > 0 ? panel.strings.tn("residentHomeCount", presence.residentsHomeCount).arg(Commons.I18n.formatNumber(presence.residentsHomeCount, 0))
          : panel.strings.t("presenceHome")
        enabled: Boolean(presence && presence.canToggleGuestMode)
        onClicked: panel.ctrl.setGuestMode(!presence.guestModeActive, 240)
      }
      Item { Layout.fillWidth: true }
      PanelActionButton {
        visible: !panel.inSettings && panel.tab !== "cameras" && !panel.expanded
        iconText: panel.searching ? "\u{F0156}" : "\u{F0349}"
        foreground: panel.dim
        fontSize: Style.font.iconLarge
        onClicked: panel.toggleSearch()
      }
      PanelActionButton {
        visible: !panel.inSettings && !panel.preview
        iconText: "\u{F0450}"
        foreground: panel.dim
        fontSize: Style.font.iconLarge
        onClicked: panel.refresh()
      }
      PanelActionButton {
        visible: !panel.inSettings
        iconText: "\u{F08BB}"
        foreground: panel.dim
        fontSize: Style.font.iconLarge
        onClicked: panel.openSettings()
      }
      Button {
        visible: panel.inSettings
        iconText: Commons.I18n.rightToLeft ? "\u{F0054}" : "\u{F004D}"
        text: panel.strings.t("btnBack")
        foreground: panel.accent
        onClicked: panel.back()
      }
    }

    RowLayout {
      visible: !panel.inSettings
      width: parent.width
      spacing: 0
      Repeater {
        model: panel.tabs
        delegate: Button {
          required property string modelData
          Layout.fillWidth: true
          Layout.preferredWidth: 1
          implicitHeight: Style.space(36)
          horizontalPadding: Style.space(4)
          readonly property bool current: panel.tab === modelData
          foreground: current ? panel.accent : panel.dim
          text: panel.strings.t("tab" + modelData.charAt(0).toUpperCase() + modelData.slice(1))
          onClicked: panel.switchPage(modelData)
          Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 2; color: panel.accent; visible: parent.current }
        }
      }
    }
    PanelSeparator {}
    TextField {
      id: filter
      width: parent.width
      visible: panel.searching && !panel.expanded && !panel.inSettings
      placeholderText: panel.strings.t("searchPlaceholder")
      onTextChanged: panel.resetPosition()
    }
    HomeLabel {
      width: parent.width
      visible: text !== ""
      topPadding: Style.space(6)
      wrapMode: Text.WordWrap
      color: panel.ctrl.errorCode ? Commons.Color.urgent : panel.accent
      text: panel.ctrl.errorCode ? panel.strings.t(Model.errorKeyFor(panel.ctrl.errorCode))
        : panel.ctrl.settingsTag ? panel.strings.t("saving")
        : panel.ctrl.noticeKey ? (panel.ctrl.noticeArg ? panel.strings.t(panel.ctrl.noticeKey).arg(panel.ctrl.noticeArg)
          : panel.strings.t(panel.ctrl.noticeKey)) : ""
    }
    Item {
      width: parent.width
      height: Style.space(6)
      visible: alertBanner.visible
    }
    AlertBanner {
      id: alertBanner
      width: parent.width
      visible: Boolean(panel.ctrl.activeAlert) && !panel.inSettings
      ctrl: panel.ctrl
      strings: panel.strings
      alert: panel.ctrl.activeAlert
      panelOpen: panel.panelOpen
      scryptedCameraId: panel.alertScryptedCameraId
      onRunAction: {
        var al = panel.ctrl.activeAlert
        if (!al || al.isTest || !al.action) return
        if (al.action.sceneUid) {
          var sc = panel.ctrl.scenes.find(s => s.uid === al.action.sceneUid)
          var isPrivScene = Boolean(al.action.privileged || (sc && sc.hasPrivilegedTargets))
          if (isPrivScene) {
            if (panel.ctrl.sessionLocked) {
              panel.ctrl.errorCode = "errorSessionLocked"
              return
            }
            panel.pendingSceneSource = "alert"
            panel.pendingScene = al.action.sceneUid
            return
          }
        }
        panel.ctrl.runAlertAction(al)
      }
      onOpenPip: cameraId => {
        if (!feed.openPip(cameraId)) panel.ctrl.noticeKey = "scryptedError"
      }
      onDismiss: panel.ctrl.dismissAlert()
    }
    RowLayout {
      width: parent.width
      visible: Boolean(panel.pending || panel.confirmScene)
      HomeLabel {
        Layout.fillWidth: true
        text: panel.confirmScene ? panel.strings.t("confirmScene").arg(Model.sanitizePlainText(panel.confirmScene.name, 64))
          : panel.pending ? panel.strings.t("confirmDevice").arg(Model.sanitizePlainText(panel.pending.name, 64)) : ""
        wrapMode: Text.WordWrap
        color: Commons.Color.warning
        font.bold: true
      }
      Button { text: panel.strings.t("btnCancel"); onClicked: { panel.ctrl.pendingConfirmUid = ""; panel.pendingScene = ""; panel.pendingSceneSource = "ui" } }
      Button {
        text: panel.strings.t("btnConfirmActuate")
        foreground: Commons.Color.warning
        enabled: !panel.ctrl.sessionLocked
        onClicked: {
          if (panel.confirmScene) {
            panel.ctrl.activateScene(panel.pendingScene, panel.pendingSceneSource)
            panel.pendingScene = ""
            panel.pendingSceneSource = "ui"
          } else panel.ctrl.confirmPending()
        }
      }
    }
  }

  Flickable {
    id: scroll
    y: chrome.height
    width: parent.width
    height: Math.max(0, Math.min(content.implicitHeight, panel.maxPanelHeight - chrome.height))
    contentWidth: width
    contentHeight: content.implicitHeight
    boundsBehavior: Flickable.StopAtBounds
    clip: true
    Column {
      id: content
      enabled: !panel.pending && !panel.confirmScene
      width: scroll.width
      spacing: Style.space(9)
      topPadding: Style.space(12)
      bottomPadding: Style.space(2)
      RowLayout {
        width: parent.width
        visible: Boolean(panel.expanded || panel.inRoom) && !panel.inSettings
        HomeLabel {
          Layout.fillWidth: true
          font.bold: true
          font.pixelSize: Style.font.subtitle
          text: (Commons.I18n.rightToLeft ? "\u{F0054} " : "\u{F004D} ")
            + (panel.expanded ? Model.sanitizePlainText(panel.expanded.name, 80) : panel.room)
          color: goBack.containsMouse ? panel.accent : panel.ink
          MouseArea { id: goBack; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: panel.back() }
        }
        Button {
          visible: panel.inRoom && !panel.expanded
          text: panel.showAll ? panel.strings.t("direct") : panel.strings.t("allDevices").arg(Commons.I18n.formatNumber(panel.currentRoom?.entities.length || 0, 0))
          foreground: panel.accent
          fontSize: Style.font.bodySmall
          onClicked: { panel.showAll = !panel.showAll; panel.resetPosition() }
        }
        Repeater {
          model: panel.expanded ? [] : panel.readings
          delegate: HomeLabel {
            required property var modelData
            font.pixelSize: Style.font.bodySmall
            color: panel.dim
            text: Model.domainGlyph(modelData) + " " + Commons.I18n.formatNumber(Number(modelData.value), modelData.domain === "temperature" ? 1 : 0)
              + Model.sanitizePlainText(modelData.unit || "", 8)
          }
        }
      }
      Loader {
        width: parent.width
        active: !!panel.expanded && !panel.inSettings
        visible: active
        sourceComponent: ExpandedControls {
          bar: panel.bar
          strings: panel.strings
          ctrl: panel.ctrl
          entity: panel.expanded
          enabled: Boolean(entity && entity.reachable && entity.controllable && !entity.nativeHkOnly && !entity.readOnly)
        }
      }
      Repeater {
        id: parts
        model: panel.sections.length
        delegate: Column {
          id: section
          required property int index
          readonly property var part: panel.sections[index] || ({items:[],columns:1})
          width: content.width
          spacing: Style.space(7)
          function delegateAt(i) { return cards.itemAt(i) }
          RowLayout {
            visible: !!section.part.title
            width: parent.width
            HomeLabel {
              Layout.fillWidth: true
              text: section.part.title ? panel.strings.t(section.part.title) : ""
              font.bold: true
            }
            HomeLabel {
              visible: section.part.kind === "camera"
              text: panel.strings.t(panel.ctrl.cameraMode === "stills" ? "cameraStills" : "cameraScrypted")
              font.pixelSize: Style.font.bodySmall
              color: panel.dim
            }
            Button {
              visible: section.part.kind === "scene"
              text: panel.strings.t("allScenes")
              fontSize: Style.font.bodySmall
              foreground: panel.accent
              onClicked: panel.switchPage("scenes")
            }
          }
          HomeLabel {
            width: parent.width
            visible: section.part.kind === "camera" && text !== ""
            text: feed.message ? panel.strings.t(feed.message) : ""
            color: panel.dim
            wrapMode: Text.WordWrap
          }
          Grid {
            width: parent.width
            columns: section.part.columns
            spacing: Style.space(8)
            Repeater {
              id: cards
              model: section.part.items.length
              delegate: HomeTile {
                required property int index
                width: Math.floor((parent.width - parent.spacing * (parent.columns - 1)) / parent.columns)
                kind: section.part.kind || ""
                entry: section.part.items[index] || ({})
                ctrl: panel.ctrl
                strings: panel.strings
                bar: panel.bar
                panelOpen: panel.panelOpen
                showRoom: kind === "row" && !panel.inRoom
                selected: section.part.offset + index === panel.cursor
                onActivate: if (runnable) panel.activate(kind, entry)
                onDetails: panel.openDetails(entry)
              }
            }
          }
        }
      }
      HomeLabel {
        width: parent.width
        visible: !panel.expanded && !panel.sections.length && !panel.inSettings && panel.tab !== "cameras"
        wrapMode: Text.WordWrap
        color: panel.dim
        text: panel.strings.t(panel.ctrl.phase === "connecting" ? "tooltipConnecting" : panel.searching ? "emptySearch"
          : panel.tab === "favorites" ? "emptyFavorites" : panel.tab === "scenes" ? "emptyScenes" : "emptySearch")
      }
      SettingsView {
        id: settings
        width: parent.width
        visible: panel.inSettings
        ctrl: panel.ctrl
        strings: panel.strings
        bar: panel.bar
        preview: panel.preview
        onEditingChanged: panel.resetPosition()
        onReveal: field => {
          var y = field.mapToItem(content, 0, 0).y
          scroll.contentY = Math.max(0, Math.min(y, Math.max(scroll.contentY, y + field.height - scroll.height)))
        }
      }
    }
  }
  Rectangle {
    visible: scroll.contentHeight > scroll.height + 1
    anchors.right: parent.right
    anchors.rightMargin: -Style.space(6)
    y: scroll.y + scroll.visibleArea.yPosition * scroll.height
    width: Style.space(2)
    height: scroll.visibleArea.heightRatio * scroll.height
    color: Qt.alpha(panel.ink, 0.22)
  }
}
