import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Ui
import "../Model.js" as Model

// Home requests stills only. Scrypted owns stream URLs, playback and audio.
Column {
  id: root
  required property var card
  readonly property var camera: card.entry
  readonly property bool scrypted: camera.cameraSource === "scrypted"
  readonly property var still: card.panelOpen && card.ctrl.cameraMode === "stills"
    && camera.cameraSource === "home_assistant" ? card.ctrl.cameraStills[camera.uid] : null
  spacing: Style.space(3)

  Item {
    width: parent.width
    visible: root.scrypted || !!root.still?.ok
    height: visible ? Math.round(width * (root.scrypted ? 0.54 : 9 / 16)) : 0
    Rectangle {
      anchors.fill: parent
      color: Qt.alpha(root.card.ink, 0.055)
      Column {
        anchors.centerIn: parent
        spacing: Style.space(4)
        OpticalGlyph {
          anchors.horizontalCenter: parent.horizontalCenter
          implicitWidth: Style.space(25)
          implicitHeight: implicitWidth
          paintedSize: Style.space(22)
          text: root.camera.reachable ? Model.DOMAIN_GLYPHS.camera : "\u{F0568}"
          color: root.card.dim
        }
        HomeLabel {
          anchors.horizontalCenter: parent.horizontalCenter
          visible: root.camera.reachable === true
          text: root.card.strings.t("cameraNoPreview")
          color: root.card.dim
          font.pixelSize: Style.font.bodySmall
        }
      }
    }
    Image {
      anchors.fill: parent
      source: !root.card.panelOpen ? "" : root.scrypted ? root.camera.thumbnail
        : root.still?.ok && root.still.path ? Model.fileUrlWithVersion(root.still.path, root.still.ts) : ""
      fillMode: Image.PreserveAspectCrop
      asynchronous: true
      cache: false
      sourceSize.width: root.scrypted ? 384 : 480
      sourceSize.height: root.scrypted ? 216 : 270
    }
    Rectangle {
      visible: root.camera.pinned === true
      anchors.left: parent.left
      anchors.top: parent.top
      anchors.margins: Style.space(5)
      width: Style.space(21)
      height: width
      radius: Style.space(4)
      color: Qt.alpha("black", 0.68)
      OpticalGlyph {
        anchors.fill: parent
        paintedSize: Style.space(12)
        text: "\u{F0403}"
        color: "white"
      }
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
  RowLayout {
    width: parent.width
    spacing: Style.space(5)
    Rectangle {
      implicitWidth: Style.space(6)
      implicitHeight: implicitWidth
      radius: width / 2
      color: root.camera.reachable ? "#5cc99b" : "#e06c75"
    }
    HomeLabel {
      Layout.fillWidth: true
      Layout.minimumWidth: 0
      text: !root.camera.reachable ? root.card.strings.t("stateUnavailable")
        : Model.sanitizePlainText(root.camera.room || root.camera.resolution, 60) || root.card.strings.t("cameraOnline")
      color: root.card.dim
      font.pixelSize: Style.font.bodySmall
    }
    HomeLabel {
      visible: root.scrypted && (root.card.runnable || root.card.active)
      text: root.card.active ? root.card.summary : root.card.strings.t("btnOpenPip")
      font.pixelSize: Style.font.bodySmall
      font.bold: root.card.active
      color: root.card.highlight
    }
  }
}
