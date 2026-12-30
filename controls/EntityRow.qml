// Single entity row with icon, name, state summary, readback confirmation indicator,
// favorite star, primary toggle/action, and expandable control chevron.
import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

BorderSurface {
  id: root

  required property var entity
  required property var ctrl
  required property var strings
  property QtObject bar: null
  property bool selected: false
  property bool expanded: false
  property bool isFav: false
  property bool showRoomHint: false

  signal toggleExpand()
  signal rowHovered()

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.darker(fg, 1.55)
  readonly property bool active: Model.isEntityActive(entity)
  readonly property bool expandable: Model.hasExpandableControls(entity)
  readonly property bool isPending: entity && (entity.confirmation === "pending" || entity.confirmation === "booting")
  readonly property bool awaitingConfirm: ctrl && entity && ctrl.pendingConfirmUid === entity.uid
  readonly property bool canSwitch: entity && entity.controllable && !entity.nativeHkOnly
    && entity.domain !== "button" && entity.domain !== "select" && entity.domain !== "security_system"

  implicitHeight: rowCol.implicitHeight + Style.space(10)
  radius: Style.cornerRadius
  color: selected
    ? Style.selectedFillFor(fg, accent)
    : (rowHover.containsMouse ? Style.hoverFillFor(fg, accent) : "transparent")
  borderSpec: selected
    ? Border.controlSpec("hover-cursor", fg, accent)
    : Border.none()

  Behavior on color { ColorAnimation { duration: Style.duration(90) } }

  MouseArea {
    id: rowHover
    anchors.fill: parent
    hoverEnabled: true
    cursorShape: (root.expandable || root.canSwitch) ? Qt.PointingHandCursor : Qt.ArrowCursor
    onEntered: root.rowHovered()
    onClicked: {
      if (root.expandable) root.toggleExpand()
      else if (root.canSwitch) root.ctrl.toggleEntity(root.entity.uid, false)
    }
  }

  Column {
    id: rowCol
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(8)
    anchors.rightMargin: Style.space(8)
    spacing: Style.space(4)

    RowLayout {
      width: parent.width
      spacing: Style.space(8)

      Text {
        textFormat: Text.PlainText
        text: Model.domainGlyph(root.entity)
        color: !root.entity.reachable ? root.dim : (root.active ? root.accent : root.fg)
        font.family: Style.font.family
        font.pixelSize: Style.font.icon
        Layout.alignment: Qt.AlignVCenter
      }

      ColumnLayout {
        Layout.fillWidth: true
        spacing: 1

        Text {
          textFormat: Text.PlainText
          text: Model.sanitizePlainText(root.entity ? root.entity.name : "", 64)
          color: root.entity && root.entity.reachable ? root.fg : root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          font.bold: root.active
          elide: Text.ElideRight
          Layout.fillWidth: true
        }

        Text {
          textFormat: Text.PlainText
          text: {
            var summary = Model.stateSummary(root.entity, root.strings, Commons.I18n.formatNumber)
            if (root.showRoomHint && root.entity && root.entity.room) {
              return Model.sanitizePlainText(root.entity.room, 28) + " \u00b7 " + summary
            }
            return summary
          }
          color: root.isPending ? root.accent : root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          Layout.fillWidth: true
        }
      }

      PanelActionButton {
        iconText: root.isFav ? "\u{F04CE}" : "\u{F04D2}"
        foreground: root.isFav ? root.accent : root.dim
        hoverColor: root.accent
        visible: root.isFav || rowHover.containsMouse || root.selected
        onClicked: root.ctrl.toggleFavorite(root.entity.uid)
      }

      PanelActionButton {
        visible: root.entity && root.entity.domain === "button" && root.entity.controllable
        iconText: "\u{F0241}"
        foreground: root.fg
        bordered: true
        onClicked: root.ctrl.toggleEntity(root.entity.uid, false)
      }

      ToggleSwitch {
        visible: root.canSwitch && !root.entity.privileged
        checked: root.active
        busy: root.isPending
        foreground: root.fg
        accent: root.accent
        trackHeight: Style.space(18)
        onToggled: root.ctrl.toggleEntity(root.entity.uid, false)
      }

      PanelActionButton {
        visible: root.entity && root.entity.privileged && root.entity.controllable && !root.entity.nativeHkOnly
        iconText: root.entity.domain === "lock"
          ? (root.entity.state && root.entity.state.locked ? "\u{F033E}" : "\u{F033F}")
          : "\u{F06D9}"
        foreground: root.awaitingConfirm ? Commons.Color.urgent : (root.active ? root.accent : root.fg)
        hoverColor: Commons.Color.urgent
        bordered: true
        onClicked: root.ctrl.toggleEntity(root.entity.uid, false)
      }

      PanelActionButton {
        visible: root.expandable
        iconText: root.expanded ? "\u{F0143}" : "\u{F0140}"
        foreground: root.dim
        onClicked: root.toggleExpand()
      }
    }

    // Two-step confirmation bar for privileged entities (locks, garage doors, security).
    RowLayout {
      width: parent.width
      visible: root.awaitingConfirm
      spacing: Style.space(6)

      Text {
        textFormat: Text.PlainText
        text: root.ctrl && root.ctrl.sessionLocked
          ? root.strings.t("stateSessionLocked")
          : (root.entity && root.entity.domain === "lock" && root.entity.state && root.entity.state.locked
              ? root.strings.t("btnConfirmUnlock")
              : root.strings.t("btnConfirmActuate"))
        color: Commons.Color.urgent
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
        Layout.fillWidth: true
      }

      Button {
        text: root.strings.t("btnCancel")
        onClicked: root.ctrl.pendingConfirmUid = ""
      }

      Button {
        text: root.strings.t("btnConfirmActuate")
        enabled: !(root.ctrl && root.ctrl.sessionLocked)
        onClicked: root.ctrl.toggleEntity(root.entity.uid, true)
      }
    }
  }
}
