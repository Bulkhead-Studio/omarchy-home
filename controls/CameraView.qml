import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Ui
import "../Model.js" as Model

// The entire tile hands off to Scrypted. HA stills are read-only.
Column {
  id: root
  required property var card
  readonly property var camera: card.entry
  readonly property var still: card.panelOpen && card.ctrl.cameraMode === "stills"
    && camera.cameraSource === "home_assistant" ? card.ctrl.cameraStills[camera.uid] : null
  spacing: Style.space(5)

  RowLayout {
    width: parent.width
    spacing: Style.space(6)
    OpticalGlyph {
      text: Model.DOMAIN_GLYPHS.camera
      implicitWidth: Style.space(20)
      implicitHeight: implicitWidth
      paintedSize: Style.space(17)
      color: root.camera.reachable ? root.card.highlight : root.card.dim
    }
    HomeLabel {
      Layout.fillWidth: true
      Layout.minimumWidth: 0
      text: Model.sanitizePlainText(root.camera.room, 60)
      color: root.card.dim
      font.pixelSize: Style.font.bodySmall
    }
    HomeLabel {
      visible: root.card.runnable
      text: root.card.strings.t("btnOpenPip")
      font.pixelSize: Style.font.bodySmall
      color: root.card.highlight
    }
  }
  HomeLabel {
    width: parent.width
    text: root.card.label
    font.bold: true
    fontSizeMode: Text.HorizontalFit
    minimumPixelSize: Style.font.caption
    elide: Text.ElideMiddle
  }

  // Clear the source when the panel closes, even if another monitor stays open.
  Image {
    visible: source.toString() !== ""
    width: parent.width
    height: visible ? Math.round(width * 9 / 16) : 0
    fillMode: Image.PreserveAspectCrop
    asynchronous: true
    cache: false
    sourceSize.width: 480
    sourceSize.height: 270
    source: root.still?.ok && root.still.path ? Model.fileUrlWithVersion(root.still.path, root.still.ts) : ""
  }
}
