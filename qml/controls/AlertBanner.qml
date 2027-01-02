// Compact, high-contrast push-alert banner pinned at the top of HomePanel.
// All dynamic strings flow through HomeLabel (Text.PlainText) and Model.sanitizePlainText.
import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

BorderSurface {
  id: banner

  required property var ctrl
  required property var strings
  property var alert: null
  property bool panelOpen: false
  property string scryptedCameraId: ""

  signal runAction()
  signal openPip(string cameraId)
  signal dismiss()

  readonly property color ink: Commons.Color.popups.text
  readonly property color dim: Qt.alpha(ink, 0.72)
  readonly property bool urgentAlert: Boolean(alert && (alert.kind === "safety" || alert.kind === "security"))
  readonly property color tone: urgentAlert ? Commons.Color.urgent : Commons.Color.accent
  readonly property string kindKey: !alert ? ""
    : alert.isTest ? "alertTest"
    : alert.kind === "doorbell" ? "alertDoorbell"
    : alert.kind === "security" ? "alertSecurity"
    : "alertSafety"

  function formattedTime(stamp) {
    if (!stamp) return ""
    var d = new Date(stamp)
    if (isNaN(d.getTime())) return ""
    return d.toLocaleTimeString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  implicitHeight: cardCol.implicitHeight + Style.space(16)
  radius: Style.cornerRadius || Style.space(3)
  color: Qt.alpha(tone, 0.13)
  borderSpec: Border.flat(Qt.alpha(tone, 0.52), Math.max(1, Style.normalBorderWidth))

  Column {
    id: cardCol
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.margins: Style.space(8)
    spacing: Style.space(7)

    RowLayout {
      width: parent.width
      spacing: Style.space(8)

      OpticalGlyph {
        implicitWidth: Style.space(24)
        implicitHeight: implicitWidth
        fontSize: Style.font.display
        paintedSize: Style.space(20)
        text: banner.alert ? Model.alertGlyph(banner.alert.kind) : ""
        color: banner.tone
      }

      ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        spacing: Style.space(1)

        HomeLabel {
          Layout.fillWidth: true
          font.bold: true
          text: banner.alert ? Model.sanitizePlainText(banner.alert.title, 80) : ""
        }

        HomeLabel {
          Layout.fillWidth: true
          font.pixelSize: Style.font.bodySmall
          color: banner.dim
          text: {
            if (!banner.alert) return ""
            var sub = banner.strings.t(banner.kindKey)
            var rm = Model.sanitizePlainText(banner.alert.room, 60)
            return rm ? (rm + " · " + sub) : sub
          }
        }
      }

      HomeLabel {
        visible: text !== ""
        font.pixelSize: Style.font.bodySmall
        color: banner.dim
        text: banner.alert ? banner.formattedTime(banner.alert.ts) : ""
      }
    }

    Item {
      width: parent.width
      visible: Boolean(banner.panelOpen && banner.alert && banner.alert.snapshotPath)
      height: visible ? Math.min(Style.space(140), Math.round(width * 9 / 16)) : 0
      clip: true

      Rectangle {
        anchors.fill: parent
        radius: Style.cornerRadius || Style.space(3)
        color: Qt.alpha(banner.ink, 0.06)
      }

      Image {
        anchors.fill: parent
        source: (banner.panelOpen && banner.alert && banner.alert.snapshotPath)
          ? Model.fileUrlWithVersion(banner.alert.snapshotPath, banner.alert.id) : ""
        fillMode: Image.PreserveAspectCrop
        asynchronous: true
        cache: false
        sourceSize.width: 384
        sourceSize.height: 216
      }
    }

    Flow {
      width: parent.width
      spacing: Style.space(6)

      Button {
        visible: Boolean(banner.alert && !banner.alert.isTest && banner.alert.action && banner.alert.action.label)
        text: banner.alert && banner.alert.action ? Model.sanitizePlainText(banner.alert.action.label, 60) : ""
        foreground: banner.alert && banner.alert.action && banner.alert.action.privileged ? Commons.Color.warning : banner.tone
        bordered: true
        focusable: true
        enabled: !banner.ctrl.sessionLocked || !(banner.alert && banner.alert.action && banner.alert.action.privileged)
        onClicked: banner.runAction()
      }

      Button {
        visible: banner.scryptedCameraId !== "" && !banner.ctrl.sessionLocked
        iconText: "\u{F0567}"
        text: banner.strings.t("btnOpenPip")
        foreground: Commons.Color.accent
        bordered: true
        focusable: true
        onClicked: banner.openPip(banner.scryptedCameraId)
      }

      Button {
        text: banner.strings.t("btnDismiss")
        foreground: banner.dim
        focusable: true
        onClicked: banner.dismiss()
      }
    }
  }
}
