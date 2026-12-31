// One stable hit area per tile. Its icon, labels and secondary buttons never
// change position when pointer focus, favorites or readbacks change.
import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

Rectangle {
  id: tile
  required property var entry
  required property string kind
  required property var ctrl
  required property var strings
  property QtObject bar: null
  property bool panelOpen: false
  property bool selected: false
  property bool showRoom: false
  signal activate()
  signal details()

  readonly property bool room: kind === "room"
  readonly property bool scene: kind === "scene"
  readonly property bool camera: kind === "camera"
  readonly property bool direct: kind === "direct"
  readonly property bool small: kind === "device"
  readonly property bool entity: !room && !scene && !camera
  readonly property bool lamp: entry.domain === "light"
  readonly property var values: entry.state || ({})
  readonly property bool active: room ? entry.active > 0 : camera ? !!entry.playback : entity && Model.isEntityActive(entry)
  readonly property bool writable: entity && Boolean(entry.controllable && entry.reachable && !entry.nativeHkOnly && !entry.readOnly)
  readonly property bool canOpen: entity && writable && Model.hasExpandableControls(entry)
  readonly property bool star: entity && ctrl.isFavorite(entry.uid)
  readonly property bool hot: selected || hover.hovered
  readonly property color ink: Commons.Color.popups.text
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.alpha(ink, 0.72)
  readonly property color tint: active && lamp ? Commons.Color.warning : accent
  readonly property color highlight: Qt.tint(tint, Qt.alpha(ink, 0.25))
  readonly property bool runnable: room || (scene ? entry.executability !== "native_hk_only"
    : camera ? entry.cameraSource === "scrypted" && entry.reachable && !active : writable)
  readonly property string label: {
    var name = Model.sanitizePlainText(room ? entry.title : entry.name, 80)
    var prefix = String(entry.room || "") + " "
    return entity && !showRoom && name.startsWith(prefix) ? name.slice(prefix.length) : name
  }
  readonly property string summary: {
    if (camera) {
      if (entry.playback) return strings.t("pip_" + entry.playback)
      return !entry.reachable ? strings.t("stateUnavailable") : runnable ? strings.t("btnScryptedPip") : ""
    }
    if (room && entry.entities) {
      if (entry.actions && entry.actions === entry.available)
        return strings.tn("actionCount", entry.actions).arg(Commons.I18n.formatNumber(entry.actions, 0))
      if (entry.active) return strings.tn("onCount", entry.active).arg(Commons.I18n.formatNumber(entry.active, 0))
      if (!entry.available)
        return strings.tn("entityCount", entry.entities.length).arg(Commons.I18n.formatNumber(entry.entities.length, 0))
      return strings.t("allOff")
    }
    if (scene) {
      if (entry.executability === "native_hk_only") return strings.t("sceneNativeOnlyHint")
      if (entry.executability === "partial")
        return strings.t("scenePartialHint").arg(Commons.I18n.formatNumber(entry.executableTargetCount || 0, 0))
          .arg(Commons.I18n.formatNumber((entry.executableTargetCount || 0) + (entry.unmanagedTargetCount || 0), 0))
      return strings.t("btnActivate")
    }
    return Model.stateSummary(entry, strings, Commons.I18n.formatNumber) || strings.t("noValue")
  }

  readonly property int inset: Style.space(room ? 5 : camera ? 7 : 10)
  implicitHeight: camera && body.item ? body.item.implicitHeight + 2 * inset
    : Style.space(room ? 82 : direct ? 148 : small ? 92 : showRoom ? 72 : 56)
  radius: Style.cornerRadius || Style.space(3)
  color: Qt.alpha(active ? tint : ink, (active ? 0.145 : 0.045) + (hot ? 0.055 : 0))
  border.color: hot ? accent : Qt.alpha(active ? tint : ink, active ? 0.34 : 0.12)
  Accessible.role: runnable ? Accessible.Button : Accessible.StaticText
  Accessible.name: label + " " + summary
  Accessible.onPressAction: if (runnable) activate()
  HoverHandler { id: hover }
  MouseArea {
    anchors.fill: parent
    acceptedButtons: Qt.LeftButton | Qt.RightButton
    cursorShape: tile.runnable ? Qt.PointingHandCursor : Qt.ArrowCursor
    onClicked: mouse => {
      if (mouse.button === Qt.RightButton) {
        if (tile.entity) tile.ctrl.toggleFavorite(tile.entry.uid)
      } else if (tile.runnable) tile.activate()
    }
  }

  component Glyph: OpticalGlyph {
    implicitWidth: Style.space(26)
    implicitHeight: implicitWidth
    fontSize: Style.font.display
    paintedSize: Style.space(tile.room ? 21 : 19)
    text: tile.room ? tile.entry.icon || "" : tile.scene ? "\u{F0674}" : Model.tileGlyph(tile.entry)
    color: tile.active || tile.scene || tile.kind === "action" ? tile.highlight : tile.dim
  }
  component Caption: HomeLabel {
    text: tile.label
    elide: Text.ElideMiddle
    color: tile.entity && !tile.entry.reachable ? tile.dim : tile.ink
    font.bold: true
  }
  component Summary: HomeLabel {
    text: (tile.scene && tile.runnable ? "\u{F040A} " : "") + tile.summary
    font.pixelSize: Style.font.bodySmall
    color: tile.active || tile.scene && tile.runnable ? tile.highlight : tile.dim
  }

  Loader {
    id: body
    anchors.fill: parent
    anchors.margins: tile.inset
    sourceComponent: tile.camera ? cameraBody : tile.room ? roomBody : tile.direct ? directBody : tile.small ? deviceBody : rowBody
  }
  Component {
    id: cameraBody
    CameraView { card: tile }
  }
  Component {
    id: roomBody
    Column {
      spacing: Style.space(2)
      topPadding: Style.space(2)
      Glyph { anchors.horizontalCenter: parent.horizontalCenter }
      Caption {
        width: parent.width
        horizontalAlignment: Text.AlignHCenter
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: Style.font.caption
      }
      Summary { width: parent.width; horizontalAlignment: Text.AlignHCenter }
    }
  }
  Component {
    id: deviceBody
    Column {
      spacing: Style.space(2)
      Glyph {}
      Caption {
        width: parent.width
        height: Style.space(29)
        verticalAlignment: Text.AlignTop
        font.pixelSize: Style.font.bodySmall
        maximumLineCount: 2
        wrapMode: Text.Wrap
      }
      Summary { width: parent.width }
    }
  }
  Component {
    id: rowBody
    RowLayout {
      spacing: Style.space(7)
      Glyph {}
      ColumnLayout {
        Layout.fillWidth: true
        spacing: 1
        Caption {
          Layout.fillWidth: true
          Layout.rightMargin: tile.entity ? Style.space(tile.canOpen ? 41 : 18) : 0
          fontSizeMode: Text.HorizontalFit
          minimumPixelSize: Style.font.caption
          elide: Text.ElideMiddle
        }
        HomeLabel {
          visible: tile.showRoom && Boolean(tile.entry.room)
          text: Model.sanitizePlainText(tile.entry.room, 60)
          color: tile.dim
          font.pixelSize: Style.font.bodySmall
          Layout.fillWidth: true
        }
        Summary { Layout.fillWidth: true }
      }
    }
  }
  Component {
    id: directBody
    ColumnLayout {
      spacing: Style.space(3)
      RowLayout {
        Layout.fillWidth: true
        Glyph {}
        Item { Layout.fillWidth: true }
        PanelActionButton {
          iconText: "\u{F0425}"
          foreground: tile.active ? tile.highlight : tile.dim
          bordered: true
          enabled: tile.writable
          onClicked: tile.ctrl.toggleEntity(tile.entry.uid, false)
        }
      }
      Caption { Layout.fillWidth: true }
      RowLayout {
        Layout.fillWidth: true
        HomeLabel {
          font.bold: true
          font.pixelSize: Style.font.display
          color: tile.active ? tile.highlight : tile.dim
          text: {
            if (tile.lamp && brightness.dragging) return Commons.I18n.formatNumber(brightness.liveValue, 0) + "%"
            if (!tile.writable || tile.entry.confirmation === "pending" || (tile.lamp && !tile.active)) return tile.summary
            if (tile.lamp) return Commons.I18n.formatNumber(tile.values.brightness ?? 100, 0) + "%"
            var t = Number(tile.values.targetTempC)
            return Commons.I18n.formatNumber(t, t % 1 ? 1 : 0) + "°C"
          }
          Layout.fillWidth: true
          fontSizeMode: Text.HorizontalFit
          minimumPixelSize: Style.font.body
        }
        HomeLabel {
          visible: !tile.lamp
          font.pixelSize: Style.font.bodySmall
          color: tile.dim
          text: tile.active ? Model.sanitizePlainText(tile.values.mode || "", 8) : tile.strings.t("stateOff")
        }
      }
      PanelSlider {
        id: brightness
        visible: tile.lamp
        enabled: tile.writable
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        bar: tile.bar
        minimum: 1
        maximum: 100
        step: 1
        integer: true
        value: tile.active ? Number(tile.values.brightness ?? 100) : 1
        trackColor: Qt.alpha(tile.ink, 0.18)
        fillColor: tile.highlight
        onReleased: v => tile.ctrl.setEntity(tile.entry.uid, { on: true, brightness: Math.round(v) }, false)
      }
      RowLayout {
        visible: !tile.lamp
        enabled: tile.writable
        Layout.fillWidth: true
        PanelActionButton {
          iconText: "\u{F0374}"
          bordered: true
          onClicked: tile.adjust(-1)
        }
        Rectangle {
          Layout.fillWidth: true
          implicitHeight: Style.space(4)
          color: Qt.alpha(tile.ink, 0.17)
          Rectangle {
            height: parent.height
            color: tile.highlight
            readonly property var caps: tile.entry.capabilities || ({})
            readonly property real low: caps.minC ?? 16
            width: parent.width * Math.min(1, Math.max(0,
              ((tile.values.targetTempC ?? low) - low) / Math.max(1, (caps.maxC ?? 30) - low)))
          }
        }
        PanelActionButton {
          iconText: "\u{F0415}"
          bordered: true
          onClicked: tile.adjust(1)
        }
      }
    }
  }
  function adjust(delta) {
    if (writable && !lamp)
      ctrl.setEntity(entry.uid, {targetTempC: Model.nextTemperature(entry, delta)}, false)
  }

  Row {
    anchors.right: parent.right
    anchors.rightMargin: Style.space(tile.direct ? 42 : 3)
    anchors.top: parent.top
    anchors.topMargin: Style.space(tile.direct ? 15 : 3)
    visible: tile.entity
    PanelActionButton {
      visible: tile.entity && (tile.star || tile.hot)
      iconText: tile.star ? "\u{F04CE}" : "\u{F04D2}"
      foreground: tile.star ? tile.highlight : tile.dim
      onClicked: tile.ctrl.toggleFavorite(tile.entry.uid)
    }
    PanelActionButton {
      visible: tile.canOpen && !tile.direct
      iconText: "\u{F01D8}"
      foreground: tile.dim
      onClicked: tile.details()
    }
  }
}
