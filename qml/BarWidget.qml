// Native Omarchy 4 bar widget and keyboard-driven smart-home panel for studio.bulkhead.home.
// Connects to the session singleton Service.qml (or falls back to an offline preview mock
// during `omarchy agent look plugin` with zero subprocesses).
import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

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

  property bool demoMode: false

  implicitWidth: barIcon.implicitWidth
  implicitHeight: barIcon.implicitHeight

  Commons.Translations { id: catalog; directory: Qt.resolvedUrl("../i18n") }

  HomeState { id: previewState }

  function syncLockState() {
    if (sessionService && root.bar && root.bar.shell) {
      sessionService.syncSessionLocked(Boolean(root.bar.shell.sessionLocked))
    }
  }

  Component.onCompleted: {
    if (previewMode) {
      previewState.loadPreviewMock()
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
      ctrl.panelOpened()
    } else {
      if (panel.loadedContent) panel.loadedContent.resetOnClose()
      ctrl.panelClosed()
    }
  }

  Connections {
    target: root.bar && root.bar.shell ? root.bar.shell : null
    function onSessionLockedChanged() { root.syncLockState() }
  }

  Connections {
    target: root.ctrl
    function onAlertArrived(alert) {
      if (root.previewMode) return
      root.syncLockState()
      if (root.ctrl.alertsAutoPopup && !root.ctrl.sessionLocked) {
        root.open()
      }
    }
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
      if (!root.previewMode) root.ctrl.setGuestMode(active, ttlMinutes, "ipc")
    }
    function testAlert(): void {
      root.ctrl.triggerTestAlert(root.previewMode)
    }
    function dismissAlert(): void {
      root.ctrl.dismissAlert()
    }
    function status(): string {
      return JSON.stringify({
        phase: root.ctrl.phase,
        demoMode: root.ctrl.demoMode,
        cameraMode: root.ctrl.cameraMode,
        providers: root.ctrl.providers.length,
        entities: root.ctrl.entities.length,
        activeCount: root.ctrl.activeCount,
        hasAlert: Boolean(root.ctrl.activeAlert)
      })
    }
  }

  BarIconButton {
    id: barIcon
    anchors.fill: parent
    bar: root.bar
    text: "\u{F02DC}"
    labelText: {
      if (vertical) return ""
      var pinned = Model.barPinnedLabel(root.ctrl.entities, root.ctrl.barPinnedEntities, catalog, Commons.I18n.formatNumber)
      if (pinned) return pinned
      return root.ctrl.activeCount > 0 ? Commons.I18n.formatNumber(root.ctrl.activeCount, 0) : ""
    }
    active: Boolean(root.ctrl.activeAlert) || root.ctrl.activeCount > 0
    activeColor: root.ctrl.activeAlert ? Commons.Color.urgent : Commons.Color.accent
    tooltipText: {
      if (root.ctrl.activeAlert) {
        var al = root.ctrl.activeAlert
        var title = Model.sanitizePlainText(al.title, 80)
        var rm = Model.sanitizePlainText(al.room, 60)
        var detail = rm ? (title + " · " + rm) : title
        return Model.sanitizeTooltip(catalog.t("tooltipAlert").arg(detail))
      }
      if (root.ctrl.demoMode) return Model.sanitizeTooltip(catalog.t("tooltipDemo"))
      if (root.ctrl.phase === "connecting") return Model.sanitizeTooltip(catalog.t("tooltipConnecting"))
      if (root.ctrl.phase === "error") return Model.sanitizeTooltip(catalog.t("tooltipOffline"))
      if (root.ctrl.activeCount > 0) {
        var countText = catalog.tn("activeCount", root.ctrl.activeCount).arg(
          Commons.I18n.formatNumber(root.ctrl.activeCount, 0)
        )
        return Model.sanitizeTooltip(catalog.t("tooltipSummary").arg(countText))
      }
      return Model.sanitizeTooltip(catalog.t("tooltipIdle"))
    }
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        if (root.ctrl.activeAlert) root.ctrl.dismissAlert()
        else if (root.opened && !root.previewMode) root.ctrl.sendCommand({ op: "refresh" })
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

    content: HomePanel {
      width: parent.width
      ctrl: root.ctrl
      bar: root.bar
      panelOpen: root.opened
      maxPanelHeight: Math.min(Style.space(576), panel.availableCardHeight > 0
        ? panel.availableCardHeight - panel.verticalContentInset : Style.space(576))
      strings: catalog
      preview: root.previewMode
      onDismiss: root.close()
    }
  }
}
