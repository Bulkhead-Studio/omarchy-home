import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Column {
  id: health
  required property var strings
  required property var snapshot
  property bool expanded: false
  readonly property color dim: Qt.alpha(Commons.Color.popups.text, 0.7)
  spacing: Style.space(5)

  function localTime(stamp) {
    if (!stamp) return ""
    return new Date(stamp).toLocaleString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  PanelSeparator {}
  RowLayout {
    width: parent.width
    Button {
      text: health.strings.t("serverHealth")
      iconText: health.expanded ? "\u{F0143}" : "\u{F0140}"
      foreground: Commons.Color.accent
      fontSize: Style.font.bodySmall
      focusable: true
      onClicked: health.expanded = !health.expanded
    }
    HomeLabel {
      Layout.fillWidth: true
      horizontalAlignment: Text.AlignRight
      wrapMode: Text.WordWrap
      color: health.dim
      font.pixelSize: Style.font.bodySmall
      text: health.strings.t("serverSnapshot").arg(health.localTime(health.snapshot.fetchedAt))
    }
  }

  component Metric: RowLayout {
    id: metric
    required property string label
    required property var value
    property bool warning: false
    width: parent.width
    visible: value != null && value !== ""
    HomeLabel {
      Layout.fillWidth: true
      text: health.strings.t(metric.label)
      color: health.dim
      font.pixelSize: Style.font.bodySmall
      wrapMode: Text.WordWrap
    }
    HomeLabel {
      Layout.maximumWidth: metric.width * 0.6
      text: typeof metric.value === "number" ? Commons.I18n.formatNumber(metric.value, 0) : metric.value || ""
      color: metric.warning ? Commons.Color.warning : Commons.Color.popups.text
      font.pixelSize: Style.font.bodySmall
      horizontalAlignment: Text.AlignRight
      wrapMode: Text.Wrap
    }
  }

  Column {
    width: parent.width
    visible: health.expanded
    spacing: Style.space(5)
    Metric { label: "serverVersion"; value: health.snapshot.version }
    Metric {
      label: "appleHomeSync"
      value: health.snapshot.hkTruthSynced == null ? ""
        : health.strings.t(health.snapshot.hkTruthSynced ? "appleHomeSynced" : "appleHomeUnsynced")
    }
    Metric { label: "lastSync"; value: health.localTime(health.snapshot.hkLastSyncedAt) }
    Metric { label: "pendingHkOps"; value: health.snapshot.pendingHkOps }
    Metric {
      label: "homeKitBridge"
      value: health.snapshot.hapBridgePaired == null ? ""
        : health.strings.t(health.snapshot.hapBridgePaired ? "bridgePaired" : "bridgeUnpaired")
    }
    Metric { label: "bridgedEntityCount"; value: health.snapshot.bridgedEntityCount }
    Metric { label: "shadowEntityCount"; value: health.snapshot.shadowEntityCount }
    Metric { label: "adapterErrors"; value: health.snapshot.adapterErrors; warning: value > 0 }
  }
}
