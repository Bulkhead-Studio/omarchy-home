// Capability-driven expanded controls for Light, Climate, Fan, Cover, Valve, Media, Select, Security.
// Sliders commit on release (not every mouse drag pixel) to avoid flooding LAN drivers.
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

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.darker(fg, 1.55)
  readonly property string dom: entity ? String(entity.domain || "") : ""
  readonly property var caps: entity && entity.capabilities ? entity.capabilities : ({})
  readonly property var entState: entity && entity.state ? entity.state : ({})

  readonly property var colorSwatches: [
    { name: "Warm", hex: "#ffb86c", h: 32, s: 65 },
    { name: "Soft", hex: "#ffe4b5", h: 38, s: 32 },
    { name: "Day", hex: "#f4f8ff", h: 215, s: 8 },
    { name: "Coral", hex: "#ff6b6b", h: 0, s: 72 },
    { name: "Mint", hex: "#5cc9b0", h: 165, s: 58 },
    { name: "Sky", hex: "#4cc9f0", h: 196, s: 75 },
    { name: "Iris", hex: "#9d8cff", h: 248, s: 68 }
  ]

  implicitHeight: contentCol.implicitHeight + Style.space(16)
  radius: Style.cornerRadius
  color: Style.normalFillFor(fg, accent)
  borderSpec: Border.controlSpec("normal", fg, accent)

  Column {
    id: contentCol
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.margins: Style.space(8)
    spacing: Style.space(8)

    // ---- LIGHT: Brightness, Warmth (mired), Color swatches, Adaptive Lighting badge
    Column {
      width: parent.width
      visible: root.dom === "light"
      spacing: Style.space(6)

      RowLayout {
        width: parent.width
        visible: Boolean(root.caps.supportsBrightness)
        Text {
          textFormat: Text.PlainText
          text: root.strings.t("brightness")
          color: root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        Item { Layout.fillWidth: true }
        Text {
          textFormat: Text.PlainText
          text: Commons.I18n.formatNumber(Math.round(brightSlider.liveValue), 0) + "%"
          color: root.fg
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
      }
      PanelSlider {
        id: brightSlider
        width: parent.width
        visible: Boolean(root.caps.supportsBrightness)
        bar: root.bar
        minimum: 1
        maximum: 100
        step: 1
        integer: true
        value: Number(root.entState.brightness !== undefined ? root.entState.brightness : 100)
        onReleased: function(v) {
          root.ctrl.setEntity(root.entity.uid, { on: true, brightness: Math.round(v) }, false)
        }
      }

      RowLayout {
        width: parent.width
        visible: Boolean(root.caps.supportsColorTemp)
        Text {
          textFormat: Text.PlainText
          text: root.strings.t("colorTemp")
          color: root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        Item { Layout.fillWidth: true }
        Text {
          textFormat: Text.PlainText
          text: root.caps.adaptiveLighting ? root.strings.t("adaptiveLighting") : (Math.round(miredSlider.liveValue) + " mired")
          color: root.caps.adaptiveLighting ? root.accent : root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
      }
      PanelSlider {
        id: miredSlider
        width: parent.width
        visible: Boolean(root.caps.supportsColorTemp)
        bar: root.bar
        minimum: Number(root.caps.minMired || 153)
        maximum: Number(root.caps.maxMired || 500)
        step: 5
        integer: true
        value: Number(root.entState.colorTempMired || 300)
        onReleased: function(v) {
          root.ctrl.setEntity(root.entity.uid, { on: true, colorTempMired: Math.round(v) }, false)
        }
      }

      Row {
        visible: Boolean(root.caps.supportsColor)
        spacing: Style.space(8)
        Repeater {
          model: root.colorSwatches
          delegate: Rectangle {
            required property var modelData
            width: Style.space(20)
            height: Style.space(20)
            radius: width / 2
            color: modelData.hex
            border.width: 1
            border.color: root.fg
            MouseArea {
              anchors.fill: parent
              cursorShape: Qt.PointingHandCursor
              onClicked: root.ctrl.setEntity(root.entity.uid, { on: true, hue: modelData.h, saturation: modelData.s }, false)
            }
          }
        }
      }
    }

    // ---- CLIMATE: Target temperature stepper + HVAC modes + fan/swing
    Column {
      width: parent.width
      visible: root.dom === "climate"
      spacing: Style.space(6)

      RowLayout {
        width: parent.width
        spacing: Style.space(8)
        Text {
          textFormat: Text.PlainText
          text: root.strings.t("temperature")
          color: root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        Item { Layout.fillWidth: true }
        PanelActionButton {
          iconText: "\u{F0374}"
          bordered: true
          foreground: root.fg
          onClicked: {
            var step = Number(root.caps.tempStep || 0.5)
            var minC = Number(root.caps.minC || 16)
            var nextT = Math.max(minC, Number(root.entState.targetTempC || 22) - step)
            root.ctrl.setEntity(root.entity.uid, { targetTempC: nextT }, false)
          }
        }
        Text {
          textFormat: Text.PlainText
          text: Commons.I18n.formatNumber(Number(root.entState.targetTempC || 22), 1) + "\u00b0C"
          color: root.fg
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
        }
        PanelActionButton {
          iconText: "\u{F0415}"
          bordered: true
          foreground: root.fg
          onClicked: {
            var step = Number(root.caps.tempStep || 0.5)
            var maxC = Number(root.caps.maxC || 30)
            var nextT = Math.min(maxC, Number(root.entState.targetTempC || 22) + step)
            root.ctrl.setEntity(root.entity.uid, { targetTempC: nextT }, false)
          }
        }
      }

      Flow {
        width: parent.width
        spacing: Style.space(6)
        Repeater {
          model: root.caps.hvacModes || []
          delegate: Button {
            required property string modelData
            text: Model.sanitizePlainText(modelData, 16)
            onClicked: root.ctrl.setEntity(root.entity.uid, { mode: modelData }, false)
          }
        }
        Button {
          visible: Boolean(root.caps.supportsSwing)
          bordered: true
          selected: Boolean(root.entState.swing)
          text: root.strings.t("oscillate")
          onClicked: root.ctrl.setEntity(root.entity.uid, { swing: !Boolean(root.entState.swing) }, false)
        }
        Repeater {
          model: root.caps.fanModes || []
          delegate: Button {
            required property string modelData
            bordered: true
            selected: String(root.entState.fanMode || "").toLowerCase() === modelData.toLowerCase()
            text: Model.sanitizePlainText(modelData, 16)
            onClicked: root.ctrl.setEntity(root.entity.uid, { fanMode: modelData }, false)
          }
        }
      }
    }

    // ---- FAN / HUMIDIFIER
    Column {
      width: parent.width
      visible: root.dom === "fan" || root.dom === "humidifier"
      spacing: Style.space(6)

      RowLayout {
        width: parent.width
        visible: root.dom === "fan" && Boolean(root.caps.supportsSpeed)
        Text {
          textFormat: Text.PlainText
          text: root.strings.t("fanSpeed")
          color: root.dim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
        Item { Layout.fillWidth: true }
        Text {
          textFormat: Text.PlainText
          text: Commons.I18n.formatNumber(Math.round(fanSlider.liveValue), 0) + "%"
          color: root.fg
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
      }
      PanelSlider {
        id: fanSlider
        width: parent.width
        visible: root.dom === "fan" && Boolean(root.caps.supportsSpeed)
        bar: root.bar
        minimum: 0
        maximum: 100
        step: 5
        integer: true
        value: Number(root.entState.speed || 0)
        onReleased: function(v) {
          root.ctrl.setEntity(root.entity.uid, { on: v > 0, speed: Math.round(v) }, false)
        }
      }

      Flow {
        width: parent.width
        spacing: Style.space(6)
        visible: root.dom === "fan"
        Button {
          visible: Boolean(root.caps.supportsSwing)
          text: root.strings.t("oscillate") + (root.entState.swing ? " \u2713" : "")
          onClicked: root.ctrl.setEntity(root.entity.uid, { swing: !Boolean(root.entState.swing) }, false)
        }
        Repeater {
          model: root.caps.presetModes || []
          delegate: Button {
            required property string modelData
            text: Model.sanitizePlainText(modelData, 16)
            onClicked: root.ctrl.setEntity(root.entity.uid, { presetMode: modelData }, false)
          }
        }
      }
    }

    // ---- COVER / GARAGE DOOR
    Column {
      width: parent.width
      visible: root.dom === "cover" || root.dom === "garage_door"
      spacing: Style.space(6)

      RowLayout {
        width: parent.width
        spacing: Style.space(6)
        Button {
          text: root.strings.t("btnOpen")
          onClicked: root.ctrl.setEntity(root.entity.uid, { action: "open" }, !root.entity.privileged)
        }
        Button {
          visible: Boolean(root.caps.supportsStop)
          text: root.strings.t("btnStop")
          onClicked: root.ctrl.setEntity(root.entity.uid, { action: "stop" }, false)
        }
        Button {
          text: root.strings.t("btnClose")
          onClicked: root.ctrl.setEntity(root.entity.uid, { action: "close" }, !root.entity.privileged)
        }
      }
      PanelSlider {
        width: parent.width
        visible: root.dom === "cover" && Boolean(root.caps.supportsPosition)
        bar: root.bar
        minimum: 0
        maximum: 100
        step: 5
        integer: true
        value: Number(root.entState.position || 0)
        onReleased: function(v) {
          root.ctrl.setEntity(root.entity.uid, { position: Math.round(v) }, false)
        }
      }
    }

    // ---- VALVE / IRRIGATION
    RowLayout {
      width: parent.width
      visible: root.dom === "valve"
      spacing: Style.space(6)
      Text {
        textFormat: Text.PlainText
        text: root.strings.t("duration")
        color: root.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }
      Repeater {
        model: [5, 10, 15, 30]
        delegate: Button {
          required property int modelData
          text: Commons.I18n.formatNumber(modelData, 0) + "m"
          onClicked: root.ctrl.setEntity(root.entity.uid, { on: true, duration: modelData * 60 }, false)
        }
      }
    }

    // ---- MEDIA PLAYER / TELEVISION
    Column {
      width: parent.width
      visible: root.dom === "media_player"
      spacing: Style.space(6)

      RowLayout {
        width: parent.width
        spacing: Style.space(6)
        Button {
          visible: Boolean(root.caps.supportsPlayback)
          bordered: true
          text: "\u{F04AE}"
          onClicked: root.ctrl.setEntity(root.entity.uid, { action: "previous" }, false)
        }
        Button {
          visible: Boolean(root.caps.supportsPlayback)
          bordered: true
          text: root.entState.playing ? "\u{F03E4}" : "\u{F040A}"
          onClicked: root.ctrl.setEntity(root.entity.uid, { playing: !Boolean(root.entState.playing) }, false)
        }
        Button {
          visible: Boolean(root.caps.supportsPlayback)
          bordered: true
          text: "\u{F04AD}"
          onClicked: root.ctrl.setEntity(root.entity.uid, { action: "next" }, false)
        }
        Button {
          visible: Boolean(root.caps.supportsMute)
          bordered: true
          selected: Boolean(root.entState.muted)
          text: root.entState.muted ? "Muted" : "Mute"
          onClicked: root.ctrl.setEntity(root.entity.uid, { muted: !Boolean(root.entState.muted) }, false)
        }
        Item { Layout.fillWidth: true }
        Text {
          textFormat: Text.PlainText
          visible: Boolean(root.caps.supportsVolume)
          text: Commons.I18n.formatNumber(Math.round(volSlider.liveValue), 0) + "%"
          color: root.fg
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
        }
      }
      PanelSlider {
        id: volSlider
        width: parent.width
        visible: Boolean(root.caps.supportsVolume)
        bar: root.bar
        minimum: 0
        maximum: 100
        step: 2
        integer: true
        value: Number(root.entState.volume || 0)
        onReleased: function(v) {
          root.ctrl.setEntity(root.entity.uid, { volume: Math.round(v) }, false)
        }
      }
      Flow {
        width: parent.width
        spacing: Style.space(6)
        visible: Array.isArray(root.caps.inputs) && root.caps.inputs.length > 0
        Repeater {
          model: root.caps.inputs || []
          delegate: Button {
            required property string modelData
            text: Model.sanitizePlainText(modelData, 20)
            onClicked: root.ctrl.setEntity(root.entity.uid, { input: modelData }, false)
          }
        }
      }
    }

    // ---- LOCK / SECURITY / SELECT
    Flow {
      width: parent.width
      visible: root.dom === "lock" || root.dom === "security_system" || root.dom === "select"
      spacing: Style.space(6)

      Button {
        visible: root.dom === "lock"
        text: root.strings.t("btnLock")
        onClicked: root.ctrl.setEntity(root.entity.uid, { locked: true }, false)
      }
      Button {
        visible: root.dom === "lock"
        text: root.strings.t("btnUnlock")
        onClicked: root.ctrl.setEntity(root.entity.uid, { locked: false }, false)
      }
      Repeater {
        model: (root.dom === "security_system" || root.dom === "select") ? (root.caps.modes || []) : []
        delegate: Button {
          required property string modelData
          text: Model.sanitizePlainText(modelData, 24)
          onClicked: root.ctrl.setEntity(root.entity.uid, { mode: modelData }, false)
        }
      }
    }
  }
}
