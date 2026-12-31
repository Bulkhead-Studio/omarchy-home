// Native Omarchy 4 bar widget and keyboard-driven smart-home panel for studio.bulkhead.home.
// Connects to the session singleton Service.qml (or falls back to an offline preview mock
// during `omarchy agent look plugin` with zero subprocesses).
import QtQuick
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model
import "controls"

Panel {
  id: root
  moduleName: "studio.bulkhead.home"
  ipcTarget: "studio.bulkhead.home"
  manageIpc: false

  readonly property bool previewMode: moduleName === "preview"
  readonly property var sessionService: (!previewMode && root.bar && root.bar.shell
    && typeof root.bar.shell.serviceFor === "function")
    ? root.bar.shell.serviceFor("studio.bulkhead.home")
    : null
  readonly property var ctrl: sessionService ? sessionService.ctrl : previewState

  // favorites | rooms | scenes | cameras | settings
  property string activeTab: "rooms"
  property bool _initialTabPicked: false
  property string searchQuery: ""
  property string expandedUid: ""
  property int selectedIndex: 0
  property bool demoMode: false

  implicitWidth: barIcon.implicitWidth
  implicitHeight: barIcon.implicitHeight

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  HomeState { id: previewState }

  readonly property var sections: Model.filterAndGroupEntities(
    ctrl.entities, ctrl.favorites, ctrl.hiddenEntities,
    activeTab === "favorites" ? "favorites" : "rooms",
    searchQuery, ctrl.groupBy
  )

  readonly property var flatEntities: {
    var out = []
    for (var i = 0; i < sections.length; i++) {
      var list = sections[i].entities || []
      for (var j = 0; j < list.length; j++) out.push(list[j])
    }
    return out
  }

  readonly property var availableTabs: {
    var list = ["favorites", "rooms", "scenes"]
    if (ctrl.showCamerasTab) list.push("cameras")
    return list
  }

  function effectiveTab() {
    if (!ctrl.configured && ctrl.initialized && !previewMode) return "settings"
    if (activeTab === "cameras" && !ctrl.showCamerasTab) return "rooms"
    return activeTab
  }

  function stepTab(delta) {
    var tabs = availableTabs
    var cur = tabs.indexOf(effectiveTab())
    if (cur < 0) cur = 0
    activeTab = tabs[(cur + delta + tabs.length) % tabs.length]
    selectedIndex = 0
    expandedUid = ""
  }

  function syncLockState() {
    if (sessionService && root.bar && root.bar.shell) {
      sessionService.syncSessionLocked(Boolean(root.bar.shell.sessionLocked))
    }
  }

  Component.onCompleted: {
    if (previewMode) {
      previewState.loadPreviewMock()
      activeTab = "rooms"
    } else {
      syncLockState()
    }
  }

  onDemoModeChanged: {
    if (previewMode) {
      previewState.loadPreviewMock()
    } else if (demoMode && ctrl && !ctrl.demoMode) {
      ctrl.savePreferences({ demoMode: true })
    }
  }

  onOpenedChanged: {
    if (previewMode) return
    syncLockState()
    if (opened) {
      selectedIndex = 0
      ctrl.panelOpened()
      if (!_initialTabPicked) {
        _initialTabPicked = true
        if (ctrl.favorites.length > 0 && searchQuery === "") {
          activeTab = "favorites"
        }
      }
    } else {
      expandedUid = ""
      searchQuery = ""
      if (panel.loadedContent && typeof panel.loadedContent.clearFormSecrets === "function") {
        panel.loadedContent.clearFormSecrets()
      }
      ctrl.panelClosed()
    }
  }

  Connections {
    target: root.bar && root.bar.shell ? root.bar.shell : null
    function onSessionLockedChanged() { root.syncLockState() }
  }

  ShellIpc {
    target: root.ipcTarget
    function open(): void { root.open() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function close(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): void {
      if (!root.previewMode) root.ctrl.sendCommand({ op: "refresh" })
    }
    function toggleEntity(uid: string): void {
      if (!root.previewMode) root.ctrl.ipcToggleEntity(uid)
    }
    function activateScene(nameOrUid: string): void {
      if (!root.previewMode) root.ctrl.ipcActivateScene(nameOrUid)
    }
    function setGuestMode(active: bool, ttlMinutes: int): void {
      if (!root.previewMode) root.ctrl.setGuestMode(active, ttlMinutes)
    }
    function status(): string {
      return JSON.stringify({
        phase: root.ctrl.phase,
        demoMode: root.ctrl.demoMode,
        providers: root.ctrl.providers.length,
        entities: root.ctrl.entities.length,
        activeCount: root.ctrl.activeCount
      })
    }
  }

  BarIconButton {
    id: barIcon
    anchors.fill: parent
    bar: root.bar
    text: root.ctrl.activeCount > 0 ? "\u{F02DC}" : "\u{F06A1}"
    labelText: {
      if (vertical) return ""
      var pinned = Model.barPinnedLabel(root.ctrl.entities, root.ctrl.barPinnedEntities, strings, Commons.I18n.formatNumber)
      if (pinned) return pinned
      return root.ctrl.activeCount > 0 ? Commons.I18n.formatNumber(root.ctrl.activeCount, 0) : ""
    }
    active: root.ctrl.activeCount > 0
    activeColor: Commons.Color.accent
    tooltipText: {
      if (root.ctrl.demoMode) return Model.sanitizeTooltip(strings.t("tooltipDemo"))
      if (root.ctrl.phase === "connecting") return Model.sanitizeTooltip(strings.t("tooltipConnecting"))
      if (root.ctrl.phase === "error") return Model.sanitizeTooltip(strings.t("tooltipOffline"))
      if (root.ctrl.activeCount > 0) {
        var countText = strings.tn("activeCount", root.ctrl.activeCount).arg(
          Commons.I18n.formatNumber(root.ctrl.activeCount, 0)
        )
        return Model.sanitizeTooltip(strings.t("tooltipSummary").arg(countText))
      }
      return Model.sanitizeTooltip(strings.t("tooltipIdle"))
    }
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        if (root.opened && !root.previewMode) root.ctrl.sendCommand({ op: "refresh" })
        else root.open()
      } else {
        root.toggle()
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: barIcon
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(430))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: Item {
      id: bodyRoot
      width: parent.width
      implicitHeight: Math.min(bodyCol.implicitHeight, Style.space(620))

      readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.foreground
      readonly property color accent: Commons.Color.accent
      readonly property color dim: Qt.darker(fg, 1.55)
      readonly property string currentTab: root.effectiveTab()

      function clearFormSecrets() {
        if (settingsView) settingsView.clearSecrets()
      }

      Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Escape) {
          if (currentTab === "settings" && root.ctrl.configured) {
            root.activeTab = "rooms"
          } else if (root.expandedUid !== "") {
            root.expandedUid = ""
          } else if (root.searchQuery !== "") {
            root.searchQuery = ""
          } else {
            root.close()
          }
          event.accepted = true
          return
        }
        if (currentTab === "settings" || searchField.activeFocus) return

        var rk = Util.readingKey(event)
        if (event.key === Qt.Key_Down || event.key === Qt.Key_J) {
          if (root.flatEntities.length > 0) {
            root.selectedIndex = Math.min(root.flatEntities.length - 1, root.selectedIndex + 1)
          }
          event.accepted = true
        } else if (event.key === Qt.Key_Up || event.key === Qt.Key_K) {
          if (root.flatEntities.length > 0) {
            root.selectedIndex = Math.max(0, root.selectedIndex - 1)
          }
          event.accepted = true
        } else if (rk === Qt.Key_Right) {
          root.stepTab(1)
          event.accepted = true
        } else if (rk === Qt.Key_Left) {
          root.stepTab(-1)
          event.accepted = true
        } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
          if (root.flatEntities.length > 0) {
            var target = root.flatEntities[Math.max(0, Math.min(root.selectedIndex, root.flatEntities.length - 1))]
            if (target) root.ctrl.toggleEntity(target.uid, false)
          }
          event.accepted = true
        } else if (event.key === Qt.Key_E) {
          if (root.flatEntities.length > 0) {
            var item = root.flatEntities[Math.max(0, Math.min(root.selectedIndex, root.flatEntities.length - 1))]
            if (item && Model.hasExpandableControls(item)) {
              root.expandedUid = root.expandedUid === item.uid ? "" : item.uid
            }
          }
          event.accepted = true
        } else if (event.key === Qt.Key_Slash) {
          searchField.forceActiveFocus()
          event.accepted = true
        } else if (event.key === Qt.Key_S) {
          root.activeTab = "settings"
          event.accepted = true
        } else if (event.key === Qt.Key_R && !root.previewMode) {
          root.ctrl.sendCommand({ op: "refresh" })
          event.accepted = true
        }
      }

      Column {
        id: bodyCol
        width: parent.width
        spacing: Style.space(8)

        // ---- Header
        RowLayout {
          width: parent.width
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            text: "\u{F02DC}"
            color: bodyRoot.accent
            font.family: Style.font.family
            font.pixelSize: Style.font.subtitle
          }

          Text {
            textFormat: Text.PlainText
            text: strings.t("title") + (root.ctrl.demoMode ? " · Demo" : "")
            color: bodyRoot.fg
            font.family: Style.font.family
            font.pixelSize: Style.font.subtitle
            font.bold: true
          }

          // Compact Keel Presence + Guest Mode pill
          BorderSurface {
            visible: Boolean(root.ctrl.presence)
            implicitHeight: Style.space(22)
            implicitWidth: presRow.implicitWidth + Style.space(12)
            radius: height / 2
            color: root.ctrl.presence && root.ctrl.presence.guestModeActive
              ? Style.selectedFillFor(bodyRoot.fg, bodyRoot.accent)
              : Style.normalFillFor(bodyRoot.fg, bodyRoot.accent)
            borderSpec: Border.controlSpec("normal", bodyRoot.fg, bodyRoot.accent)

            Row {
              id: presRow
              anchors.centerIn: parent
              spacing: Style.space(4)
              Text {
                textFormat: Text.PlainText
                text: "\u{F0849}"
                color: bodyRoot.accent
                font.family: Style.font.family
                font.pixelSize: Style.font.caption
              }
              Text {
                textFormat: Text.PlainText
                text: {
                  var p = root.ctrl.presence
                  if (!p) return ""
                  var base = !p.anyResidentHome
                    ? strings.t("presenceAway")
                    : (p.residentsHomeCount > 0
                        ? strings.tn("residentHomeCount", p.residentsHomeCount).arg(Commons.I18n.formatNumber(p.residentsHomeCount, 0))
                        : strings.t("presenceHome"))
                  return p.guestModeActive ? (base + " · " + strings.t("guestMode")) : base
                }
                color: bodyRoot.fg
                font.family: Style.font.family
                font.pixelSize: Style.font.caption
              }
            }

            MouseArea {
              anchors.fill: parent
              enabled: Boolean(root.ctrl.presence && root.ctrl.presence.canToggleGuestMode)
              cursorShape: Qt.PointingHandCursor
              onClicked: root.ctrl.setGuestMode(!Boolean(root.ctrl.presence.guestModeActive), 240)
            }
          }

          Item { Layout.fillWidth: true }

          PanelActionButton {
            visible: bodyRoot.currentTab !== "settings" && !root.previewMode
            iconText: "\u{F0450}"
            foreground: bodyRoot.dim
            onClicked: root.ctrl.sendCommand({ op: "refresh" })
          }

          PanelActionButton {
            iconText: bodyRoot.currentTab === "settings" ? "\u{F0156}" : "\u{F0493}"
            foreground: bodyRoot.currentTab === "settings" ? bodyRoot.accent : bodyRoot.dim
            onClicked: root.activeTab = bodyRoot.currentTab === "settings" ? "rooms" : "settings"
          }
        }

        // ---- Notice / Error strip
        BorderSurface {
          width: parent.width
          visible: root.ctrl.errorCode !== "" || root.ctrl.noticeKey !== ""
          implicitHeight: bannerTxt.implicitHeight + Style.space(8)
          radius: Style.cornerRadius
          color: root.ctrl.errorCode !== ""
            ? Style.hoverFillFor(Commons.Color.urgent, Commons.Color.urgent)
            : Style.normalFillFor(bodyRoot.fg, bodyRoot.accent)
          borderSpec: Border.controlSpec("normal", root.ctrl.errorCode !== "" ? Commons.Color.urgent : bodyRoot.fg, bodyRoot.accent)

          Text {
            id: bannerTxt
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.margins: Style.space(6)
            textFormat: Text.PlainText
            text: {
              if (root.ctrl.errorCode !== "") {
                var key = Model.errorKeyFor(root.ctrl.errorCode)
                return strings.t(key) !== key ? strings.t(key) : Model.sanitizePlainText(root.ctrl.errorDetail || key, 100)
              }
              return root.ctrl.noticeArg
                ? strings.t(root.ctrl.noticeKey).arg(root.ctrl.noticeArg)
                : strings.t(root.ctrl.noticeKey)
            }
            color: root.ctrl.errorCode !== "" ? Commons.Color.urgent : bodyRoot.accent
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }
        }

        // ---- Tabs
        RowLayout {
          width: parent.width
          visible: bodyRoot.currentTab !== "settings" && root.ctrl.configured
          spacing: Style.space(6)

          Repeater {
            model: root.availableTabs
            delegate: Button {
              required property string modelData
              readonly property bool isCurrent: bodyRoot.currentTab === modelData
              bordered: true
              selected: isCurrent
              text: modelData === "favorites" ? strings.t("tabFavorites")
                : modelData === "rooms" ? strings.t("tabRooms")
                : modelData === "scenes" ? strings.t("tabScenes")
                : strings.t("tabCameras")
              onClicked: {
                root.activeTab = modelData
                root.selectedIndex = 0
                root.expandedUid = ""
              }
            }
          }
          Item { Layout.fillWidth: true }
        }

        // ---- Filter input
        TextField {
          id: searchField
          width: parent.width
          visible: (bodyRoot.currentTab === "rooms" || bodyRoot.currentTab === "favorites") && root.ctrl.configured
          placeholderText: strings.t("searchPlaceholder")
          text: root.searchQuery
          onTextChanged: root.searchQuery = text
        }

        // ---- Scrollable main content
        Flickable {
          width: parent.width
          height: Math.min(scrollCol.implicitHeight, Style.space(460))
          contentWidth: width
          contentHeight: scrollCol.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds

          Column {
            id: scrollCol
            width: parent.width
            spacing: Style.space(8)

            // Unconfigured onboarding empty state
            Column {
              width: parent.width
              visible: !root.ctrl.configured && bodyRoot.currentTab !== "settings"
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                text: strings.t("emptyUnconfiguredTitle")
                color: bodyRoot.fg
                font.family: Style.font.family
                font.pixelSize: Style.font.subtitle
                font.bold: true
              }
              Text {
                textFormat: Text.PlainText
                text: strings.t("emptyUnconfiguredBody")
                color: bodyRoot.dim
                font.family: Style.font.family
                font.pixelSize: Style.font.body
                width: parent.width
                wrapMode: Text.WordWrap
              }
              RowLayout {
                spacing: Style.space(8)
                Button {
                  text: strings.t("btnTryDemo")
                  onClicked: root.ctrl.savePreferences({ demoMode: true })
                }
                Button {
                  text: strings.t("btnOpenSettings")
                  onClicked: root.activeTab = "settings"
                }
              }
            }

            // Room Readings compact environmental strip (Rooms tab)
            Flow {
              width: parent.width
              visible: bodyRoot.currentTab === "rooms" && root.ctrl.roomReadings.length > 0 && root.searchQuery === ""
              spacing: Style.space(6)
              Repeater {
                model: root.ctrl.roomReadings
                delegate: BorderSurface {
                  required property var modelData
                  implicitWidth: rrRow.implicitWidth + Style.space(12)
                  implicitHeight: rrRow.implicitHeight + Style.space(6)
                  radius: Style.cornerRadius
                  color: Style.normalFillFor(bodyRoot.fg, bodyRoot.accent)
                  borderSpec: Border.controlSpec("normal", bodyRoot.fg, bodyRoot.accent)

                  Row {
                    id: rrRow
                    anchors.centerIn: parent
                    spacing: Style.space(6)
                    Text {
                      textFormat: Text.PlainText
                      text: Model.sanitizePlainText(modelData.room, 20)
                      color: bodyRoot.dim
                      font.family: Style.font.family
                      font.pixelSize: Style.font.caption
                      font.bold: true
                    }
                    Repeater {
                      model: modelData.readings || []
                      delegate: Text {
                        required property var modelData
                        textFormat: Text.PlainText
                        text: Commons.I18n.formatNumber(Number(modelData.value), modelData.domain === "temperature" ? 1 : 0)
                          + Model.sanitizePlainText(modelData.unit || "", 8)
                        color: bodyRoot.fg
                        font.family: Style.font.family
                        font.pixelSize: Style.font.caption
                      }
                    }
                  }
                }
              }
            }

            // Entities (Favorites / Rooms)
            Column {
              width: parent.width
              visible: (bodyRoot.currentTab === "favorites" || bodyRoot.currentTab === "rooms") && root.ctrl.configured
              spacing: Style.space(6)

              Text {
                textFormat: Text.PlainText
                visible: root.sections.length === 0
                text: root.searchQuery !== "" ? strings.t("emptySearch") : strings.t("emptyFavorites")
                color: bodyRoot.dim
                font.family: Style.font.family
                font.pixelSize: Style.font.body
              }

              Repeater {
                model: root.sections
                delegate: Column {
                  required property var modelData
                  width: scrollCol.width
                  spacing: Style.space(4)

                  PanelSectionHeader {
                    visible: modelData.title !== ""
                    text: modelData.title
                    foreground: bodyRoot.fg
                  }

                  Repeater {
                    model: modelData.entities || []
                    delegate: Column {
                      required property var modelData
                      width: scrollCol.width
                      spacing: Style.space(4)

                      EntityRow {
                        width: parent.width
                        entity: modelData
                        ctrl: root.ctrl
                        strings: strings
                        bar: root.bar
                        isFav: root.ctrl.isFavorite(modelData.uid)
                        showRoomHint: bodyRoot.currentTab === "favorites"
                        selected: root.flatEntities.length > root.selectedIndex
                          && root.flatEntities[root.selectedIndex]
                          && root.flatEntities[root.selectedIndex].uid === modelData.uid
                        expanded: root.expandedUid === modelData.uid
                        onToggleExpand: root.expandedUid = (root.expandedUid === modelData.uid ? "" : modelData.uid)
                        onRowHovered: {
                          for (var i = 0; i < root.flatEntities.length; i++) {
                            if (root.flatEntities[i].uid === modelData.uid) {
                              root.selectedIndex = i
                              break
                            }
                          }
                        }
                      }

                      ExpandedControls {
                        width: parent.width
                        visible: root.expandedUid === modelData.uid && Model.hasExpandableControls(modelData)
                        entity: modelData
                        ctrl: root.ctrl
                        strings: strings
                        bar: root.bar
                      }
                    }
                  }
                }
              }
            }

            // Scenes tab
            Column {
              width: parent.width
              visible: bodyRoot.currentTab === "scenes" && root.ctrl.configured
              spacing: Style.space(6)

              Text {
                textFormat: Text.PlainText
                visible: root.ctrl.scenes.length === 0
                text: strings.t("emptyScenes")
                color: bodyRoot.dim
                font.family: Style.font.family
                font.pixelSize: Style.font.body
              }

              Repeater {
                model: root.ctrl.scenes
                delegate: BorderSurface {
                  required property var modelData
                  width: scrollCol.width
                  implicitHeight: sceneRow.implicitHeight + Style.space(10)
                  radius: Style.cornerRadius
                  color: Style.normalFillFor(bodyRoot.fg, bodyRoot.accent)
                  borderSpec: Border.controlSpec("normal", bodyRoot.fg, bodyRoot.accent)

                  RowLayout {
                    id: sceneRow
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.margins: Style.space(8)
                    spacing: Style.space(8)

                    Text {
                      textFormat: Text.PlainText
                      text: "\u{F0068}"
                      color: bodyRoot.accent
                      font.family: Style.font.family
                      font.pixelSize: Style.font.icon
                    }

                    ColumnLayout {
                      Layout.fillWidth: true
                      spacing: 1
                      Text {
                        textFormat: Text.PlainText
                        text: Model.sanitizePlainText(modelData.name, 64)
                        color: bodyRoot.fg
                        font.family: Style.font.family
                        font.pixelSize: Style.font.body
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                      }
                      Text {
                        textFormat: Text.PlainText
                        visible: modelData.executability === "partial" || modelData.executability === "native_hk_only"
                        text: modelData.executability === "native_hk_only"
                          ? strings.t("sceneNativeOnlyHint")
                          : strings.t("scenePartialHint")
                              .arg(Commons.I18n.formatNumber(modelData.executableTargetCount || 0, 0))
                              .arg(Commons.I18n.formatNumber((modelData.executableTargetCount || 0) + (modelData.unmanagedTargetCount || 0), 0))
                        color: bodyRoot.dim
                        font.family: Style.font.family
                        font.pixelSize: Style.font.caption
                      }
                    }

                    Button {
                      text: strings.t("btnActivate")
                      enabled: modelData.executability !== "native_hk_only"
                      onClicked: root.ctrl.activateScene(modelData.uid)
                    }
                  }
                }
              }
            }

            // Cameras tab (only visible when cameras.mode != "off" and cameras exist)
            Column {
              width: parent.width
              visible: bodyRoot.currentTab === "cameras" && root.ctrl.showCamerasTab
              spacing: Style.space(8)

              Repeater {
                model: root.ctrl.cameras
                delegate: BorderSurface {
                  required property var modelData
                  width: scrollCol.width
                  implicitHeight: camCol.implicitHeight + Style.space(12)
                  radius: Style.cornerRadius
                  color: Style.normalFillFor(bodyRoot.fg, bodyRoot.accent)
                  borderSpec: Border.controlSpec("normal", bodyRoot.fg, bodyRoot.accent)

                  Column {
                    id: camCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: Style.space(8)
                    spacing: Style.space(6)

                    RowLayout {
                      width: parent.width
                      spacing: Style.space(8)

                      Text {
                        textFormat: Text.PlainText
                        text: "\u{F0567}"
                        color: modelData.reachable ? bodyRoot.accent : bodyRoot.dim
                        font.family: Style.font.family
                        font.pixelSize: Style.font.icon
                      }

                      ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 1
                        Text {
                          textFormat: Text.PlainText
                          text: Model.sanitizePlainText(modelData.name, 64)
                          color: bodyRoot.fg
                          font.family: Style.font.family
                          font.pixelSize: Style.font.body
                          font.bold: true
                        }
                        Text {
                          textFormat: Text.PlainText
                          visible: Boolean(modelData.room)
                          text: Model.sanitizePlainText(modelData.room || "", 40)
                          color: bodyRoot.dim
                          font.family: Style.font.family
                          font.pixelSize: Style.font.caption
                        }
                      }

                      Button {
                        visible: root.ctrl.cameraMode === "scrypted-handoff" && modelData.cameraSource === "keel"
                        text: strings.t("btnScryptedPip")
                        onClicked: root.ctrl.launchScryptedPip(modelData.name)
                      }
                    }

                    // Opt-in HA panel-open-only tmpfs still (cleared on close, zero idle VRAM)
                    Image {
                      visible: root.opened && root.ctrl.cameraMode === "stills"
                        && modelData.cameraSource === "home_assistant"
                        && Boolean(root.ctrl.cameraStills[modelData.uid] && root.ctrl.cameraStills[modelData.uid].ok)
                      width: parent.width
                      height: visible ? Math.round(width * 9 / 16) : 0
                      fillMode: Image.PreserveAspectCrop
                      asynchronous: true
                      cache: false
                      sourceSize.width: 480
                      sourceSize.height: 270
                      source: {
                        var _epoch = root.ctrl.stillEpoch
                        if (!root.opened || root.ctrl.cameraMode !== "stills") return ""
                        var rec = root.ctrl.cameraStills[modelData.uid]
                        return (rec && rec.ok && rec.path) ? Model.fileUrlWithVersion(rec.path, rec.ts) : ""
                      }
                    }
                  }
                }
              }
            }

            // Settings tab
            SettingsView {
              id: settingsView
              width: parent.width
              visible: bodyRoot.currentTab === "settings"
              ctrl: root.ctrl
              strings: strings
              bar: root.bar
            }
          }
        }
      }
    }
  }
}
