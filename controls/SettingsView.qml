// Declarative provider setup (Keel + Home Assistant + Hybrid), LAN mDNS discovery,
// connection mode (on-demand vs persistent), and camera/Scrypted handoff preferences.
import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

Column {
  id: root

  required property var ctrl
  required property var strings
  property QtObject bar: null

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.darker(fg, 1.55)

  property string draftKind: "keel"
  property string formError: ""

  spacing: Style.space(10)

  function clearSecrets() {
    tokenField.text = ""
    tokenField.revealed = false
  }

  function loadDiscovered(server) {
    if (!server) return
    draftKind = server.kind === "home_assistant" ? "home_assistant" : "keel"
    idField.text = draftKind === "keel" ? "keel" : "ha"
    urlField.text = String(server.url || "")
    priorityField.text = draftKind === "keel" ? "10" : "20"
    formError = ""
  }

  function submitProvider(useOAuth) {
    var pid = idField.text.trim().toLowerCase()
    var url = urlField.text.trim()
    var pin = pinField.text.trim()
    if (!Model.isValidProviderId(pid)) {
      formError = "Invalid provider ID (lowercase letters, digits, - or _)"
      return
    }
    if (!Model.isValidUrlDraft(url)) {
      formError = "Enter a valid https:// or http:// server origin"
      return
    }
    if (draftKind === "keel" && !Model.isValidTlsPinDraft(pin)) {
      formError = "TLS pin must be 64 hex characters"
      return
    }
    var localUrl = draftKind === "home_assistant" ? localUrlField.text.trim() : ""
    if (localUrl !== "" && !Model.isValidUrlDraft(localUrl)) {
      formError = "Enter a valid optional LAN server origin"
      return
    }
    var prov = {
      id: pid,
      kind: draftKind,
      name: pid,
      enabled: true,
      priority: parseInt(priorityField.text, 10) || (draftKind === "keel" ? 10 : 20),
      url: url,
      tlsPinSha256: draftKind === "keel" ? pin : "",
      localUrl: draftKind === "home_assistant" ? localUrlField.text.trim() : "",
      trustedNetworks: draftKind === "home_assistant" ? Model.parseCsvList(ssidField.text, false) : [],
      allowPlaintext: draftKind === "home_assistant" && plaintextToggle.checked,
      authMode: useOAuth ? "oauth" : "token",
      includeDomains: Model.parseCsvList(includeField.text, true),
      excludeDomains: Model.parseCsvList(excludeField.text, true)
    }
    formError = ""
    if (useOAuth) {
      root.ctrl.startOAuthLogin(prov)
    } else {
      var secret = tokenField.text
      clearSecrets()
      root.ctrl.upsertProvider(prov, secret)
    }
  }

  // ---- Demo mode switch
  RowLayout {
    width: parent.width
    PanelSectionHeader { text: root.strings.t("sectionDemo"); foreground: root.fg }
    Item { Layout.fillWidth: true }
    ToggleSwitch {
      checked: root.ctrl.demoMode
      foreground: root.fg
      accent: root.accent
      trackHeight: Style.space(18)
      onToggled: root.ctrl.savePreferences({ demoMode: !root.ctrl.demoMode })
    }
  }

  PanelSeparator { width: parent.width }

  // ---- Configured providers
  RowLayout {
    width: parent.width
    PanelSectionHeader { text: root.strings.t("sectionProviders"); foreground: root.fg }
    Item { Layout.fillWidth: true }
    Button {
      text: root.strings.t("btnDiscover")
      onClicked: root.ctrl.discoverLan()
    }
  }

  Repeater {
    model: root.ctrl.providers
    delegate: BorderSurface {
      required property var modelData
      width: root.width
      implicitHeight: provRow.implicitHeight + Style.space(10)
      radius: Style.cornerRadius
      color: Style.normalFillFor(root.fg, root.accent)
      borderSpec: Border.controlSpec("normal", root.fg, root.accent)

      RowLayout {
        id: provRow
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.margins: Style.space(8)
        spacing: Style.space(8)

        ColumnLayout {
          Layout.fillWidth: true
          spacing: 1
          Text {
            textFormat: Text.PlainText
            text: Model.sanitizePlainText(modelData.name || modelData.id, 40)
              + " (" + (modelData.kind === "keel" ? "Keel" : "HA") + " · p" + String(modelData.priority) + ")"
            color: root.fg
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            font.bold: true
            elide: Text.ElideRight
            Layout.fillWidth: true
          }
          Text {
            textFormat: Text.PlainText
            text: Model.sanitizePlainText(modelData.url, 64)
            color: root.dim
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
            Layout.fillWidth: true
          }
        }

        PanelActionButton {
          iconText: "\u{F0156}"
          hoverColor: Commons.Color.urgent
          foreground: root.dim
          onClicked: root.ctrl.removeProvider(modelData.id)
        }
      }
    }
  }

  // ---- Discovered LAN servers
  Column {
    width: parent.width
    visible: root.ctrl.discoveredServers.length > 0
    spacing: Style.space(4)
    PanelSectionHeader { text: root.strings.t("sectionDiscovered"); foreground: root.fg }
    Repeater {
      model: root.ctrl.discoveredServers
      delegate: Button {
        required property var modelData
        width: root.width
        text: (modelData.kind === "keel" ? "Keel · " : "HA · ")
          + Model.sanitizePlainText(modelData.name, 28) + " (" + Model.sanitizePlainText(modelData.url, 40) + ")"
        onClicked: root.loadDiscovered(modelData)
      }
    }
  }

  // ---- Add / Update provider form
  RowLayout {
    width: parent.width
    spacing: Style.space(6)
    Button {
      text: root.strings.t("btnAddKeel")
      onClicked: {
        root.draftKind = "keel"
        if (!idField.text || idField.text === "ha") idField.text = "keel"
        priorityField.text = "10"
      }
    }
    Button {
      text: root.strings.t("btnAddHa")
      onClicked: {
        root.draftKind = "home_assistant"
        if (!idField.text || idField.text === "keel") idField.text = "ha"
        priorityField.text = "20"
      }
    }
  }

  RowLayout {
    width: parent.width
    spacing: Style.space(6)
    TextField {
      id: idField
      Layout.fillWidth: true
      text: "keel"
      placeholderText: root.strings.t("labelProviderId")
    }
    TextField {
      id: priorityField
      Layout.preferredWidth: Style.space(70)
      text: "10"
      placeholderText: "10"
    }
  }

  TextField {
    id: urlField
    width: parent.width
    placeholderText: root.draftKind === "keel" ? "https://192.0.2.10:7421" : "https://ha.example"
  }

  TextField {
    id: pinField
    width: parent.width
    visible: root.draftKind === "keel"
    placeholderText: root.strings.t("labelTlsPin")
  }

  TextField {
    id: localUrlField
    width: parent.width
    visible: root.draftKind === "home_assistant"
    placeholderText: root.strings.t("labelLocalUrl")
  }

  TextField {
    id: ssidField
    width: parent.width
    visible: root.draftKind === "home_assistant"
    placeholderText: root.strings.t("labelTrustedSsids")
  }

  RowLayout {
    width: parent.width
    visible: root.draftKind === "home_assistant"
    Text {
      textFormat: Text.PlainText
      text: root.strings.t("labelPlaintextWarn")
      color: root.dim
      font.family: Style.font.family
      font.pixelSize: Style.font.caption
      Layout.fillWidth: true
    }
    ToggleSwitch {
      id: plaintextToggle
      checked: false
      foreground: root.fg
      accent: Commons.Color.urgent
      trackHeight: Style.space(16)
      onToggled: checked = !checked
    }
  }

  TextField {
    id: tokenField
    width: parent.width
    password: true
    placeholderText: root.strings.t("labelToken")
  }

  RowLayout {
    width: parent.width
    spacing: Style.space(6)
    TextField {
      id: includeField
      Layout.fillWidth: true
      placeholderText: root.strings.t("labelIncludeDomains")
    }
    TextField {
      id: excludeField
      Layout.fillWidth: true
      placeholderText: root.strings.t("labelExcludeDomains")
    }
  }

  Text {
    textFormat: Text.PlainText
    visible: root.formError !== ""
    text: root.formError
    color: Commons.Color.urgent
    font.family: Style.font.family
    font.pixelSize: Style.font.caption
    width: parent.width
    wrapMode: Text.WordWrap
  }

  RowLayout {
    width: parent.width
    spacing: Style.space(6)
    Button {
      text: root.strings.t("btnSaveProvider")
      onClicked: root.submitProvider(false)
    }
    Button {
      visible: root.draftKind === "home_assistant"
      text: root.strings.t("btnOAuthSignIn")
      onClicked: root.submitProvider(true)
    }
  }

  PanelSeparator { width: parent.width }

  // ---- Connection & Footprint mode
  PanelSectionHeader { text: root.strings.t("sectionConnection"); foreground: root.fg }
  RowLayout {
    width: parent.width
    spacing: Style.space(6)
    Button {
      bordered: true
      selected: root.ctrl.connectionMode === "on-demand"
      text: root.strings.t("modeOnDemand")
      onClicked: root.ctrl.savePreferences({ connectionMode: "on-demand" })
    }
    Button {
      bordered: true
      selected: root.ctrl.connectionMode === "persistent"
      text: root.strings.t("modePersistent")
      onClicked: root.ctrl.savePreferences({ connectionMode: "persistent" })
    }
  }

  // ---- Camera & Scrypted coexistence mode
  PanelSectionHeader { text: root.strings.t("sectionCameras"); foreground: root.fg }
  Flow {
    width: parent.width
    spacing: Style.space(6)
    Button {
      bordered: true
      selected: root.ctrl.cameraMode === "off"
      text: root.strings.t("cameraOff")
      onClicked: root.ctrl.savePreferences({ cameras: { mode: "off" } })
    }
    Button {
      bordered: true
      selected: root.ctrl.cameraMode === "scrypted-handoff"
      text: root.strings.t("cameraScrypted")
      onClicked: root.ctrl.savePreferences({ cameras: { mode: "scrypted-handoff" } })
    }
    Button {
      bordered: true
      selected: root.ctrl.cameraMode === "stills"
      text: root.strings.t("cameraStills")
      onClicked: root.ctrl.savePreferences({ cameras: { mode: "stills" } })
    }
  }

  PanelSeparator { width: parent.width }

  Button {
    text: root.strings.t("btnSignOutAll")
    onClicked: {
      clearSecrets()
      root.ctrl.signOutAll()
    }
  }
}
