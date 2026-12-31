import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

// Cameras tab (only visible when cameras.mode != "off" and cameras exist)
Column {
  id: root
  required property var ctrl
  required property var strings
  required property bool panelOpen
  readonly property color fg: Commons.Color.popups.text
  readonly property color dim: Qt.alpha(fg, 0.72)
  readonly property color accent: Commons.Color.accent
  width: parent.width
  spacing: Style.space(8)

  Repeater {
    model: root.visible ? root.ctrl.cameras : []
    delegate: BorderSurface {
      required property var modelData
      width: root.width
      implicitHeight: camCol.implicitHeight + Style.space(12)
      radius: Style.cornerRadius
      color: Style.normalFillFor(root.fg, root.accent)
      borderSpec: Border.controlSpec("normal", root.fg, root.accent)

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
            color: modelData.reachable ? root.accent : root.dim
            font.family: Style.font.family
            font.pixelSize: Style.font.icon
          }

          ColumnLayout {
            Layout.fillWidth: true
            spacing: 1
            Text {
              textFormat: Text.PlainText
              text: Model.sanitizePlainText(modelData.name, 64)
              color: root.fg
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              font.bold: true
            }
            Text {
              textFormat: Text.PlainText
              visible: Boolean(modelData.room)
              text: Model.sanitizePlainText(modelData.room || "", 40)
              color: root.dim
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }
          }

          Button {
            visible: root.ctrl.cameraMode === "scrypted-handoff" && modelData.cameraSource === "keel"
            text: root.strings.t("btnScryptedPip")
            onClicked: root.ctrl.launchScryptedPip(modelData.name)
          }
        }

        // Opt-in HA panel-open-only tmpfs still (cleared on close, zero idle VRAM)
        Image {
          visible: root.panelOpen && root.ctrl.cameraMode === "stills"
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
            if (!root.panelOpen || root.ctrl.cameraMode !== "stills") return ""
            var rec = root.ctrl.cameraStills[modelData.uid]
            return (rec && rec.ok && rec.path) ? Model.fileUrlWithVersion(rec.path, rec.ts) : ""
          }
        }
      }
    }
  }
}
