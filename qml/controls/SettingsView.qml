import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model

Column {
  id: view
  required property var ctrl
  required property var strings
  property QtObject bar: null
  property bool preview: false
  property string mode: ""
  property string issue: ""
  property string confirm: ""
  property var original: null
  readonly property bool editing: mode !== ""
  readonly property bool ha: mode === "home_assistant"
  readonly property color ink: Commons.Color.popups.text
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.alpha(ink, 0.7)
  readonly property bool savedToken: Boolean(original && original.hasCredential && original.url === urlField.text.trim())
  enabled: !ctrl.settingsTag
  spacing: Style.space(10)

  function clearSecrets() {
    tokenField.text = ""
    tokenField.revealed = false
  }
  function cancelEdit() {
    clearSecrets()
    original = null
    issue = ""
    confirm = ""
    mode = ""
  }
  function begin(kind, provider, discovered) {
    cancelEdit()
    original = provider || null
    mode = kind
    var p = provider || discovered || {}
    var base = ha ? "ha" : "keel"
    var id = base
    for (var i = 2; ctrl.providers.some(other => other.id === id); i++) id = base + "-" + i
    idField.text = p.id || id
    nameField.text = p.name || ""
    priorityField.text = String(p.priority ?? (ha ? 20 : 10))
    urlField.text = p.url || ""
    pinField.text = p.tlsPinSha256 || ""
    localField.text = p.localUrl || ""
    ssidField.text = (p.trustedNetworks || []).join(", ")
    includeField.text = (p.includeDomains || []).join(", ")
    excludeField.text = (p.excludeDomains || []).join(", ")
    plaintext.checked = Boolean(p.allowPlaintext)
  }
  function submitProvider(oauth) {
    var id = idField.text.trim().toLowerCase()
    var url = urlField.text.trim()
    var pin = pinField.text.trim()
    var local = ha ? localField.text.trim() : ""
    if (!Model.isValidProviderId(id)) { issue = "invalidId"; return }
    if (!original && ctrl.providers.some(p => p.id === id)) { issue = "duplicateId"; return }
    if (!/^\d{1,3}$/.test(priorityField.text.trim())) { issue = "invalidPriority"; return }
    if (!Model.isValidUrlDraft(url) || (local && !Model.isValidUrlDraft(local))) { issue = "errorInvalidUrl"; return }
    if (!ha && (!Model.isValidTlsPinDraft(pin) || (Model.keelRequiresTlsPin(url) && !pin))) { issue = "errorInvalidTlsPin"; return }
    var secret = tokenField.text.trim()
    if (!oauth && !secret && !savedToken) { issue = "missingToken"; return }
    var prov = Object.assign({}, original || {}, {
      id: id, kind: mode, name: nameField.text.trim() || id, url: url,
      priority: Number(priorityField.text), tlsPinSha256: ha ? "" : pin,
      localUrl: local, trustedNetworks: ha ? Model.parseCsvList(ssidField.text, false) : [],
      allowPlaintext: ha && plaintext.checked,
      authMode: oauth || (ha && !secret && original?.authMode === "oauth") ? "oauth" : "token",
      includeDomains: Model.parseCsvList(includeField.text, true),
      excludeDomains: Model.parseCsvList(excludeField.text, true)
    })
    issue = ""
    clearSecrets()
    if (oauth) ctrl.startOAuthLogin(prov)
    else ctrl.upsertProvider(prov, secret)
  }
  Connections {
    target: view.ctrl
    function onSettingsFinished(operation, success) {
      if (success && operation !== "save_preferences") view.cancelEdit()
    }
  }
  component Heading: HomeLabel {
    font.bold: true
    topPadding: Style.space(4)
  }
  component Hint: HomeLabel {
    width: parent.width
    font.pixelSize: Style.font.bodySmall
    color: view.dim
    wrapMode: Text.WordWrap
  }
  component Choice: RowLayout {
    id: segment
    required property var labels
    required property var values
    required property string current
    signal chosen(string value)
    width: parent.width
    spacing: Style.space(3)
    Repeater {
      model: segment.values
      delegate: Button {
        required property string modelData
        required property int index
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        focusable: true
        bordered: true
        readonly property bool currentChoice: segment.current === modelData
        background: currentChoice ? Qt.alpha(view.accent, 0.19) : "transparent"
        foreground: currentChoice ? view.accent : view.dim
        text: view.strings.t(segment.labels[index])
        onClicked: if (!currentChoice) segment.chosen(modelData)
      }
    }
  }
  component Field: Column {
    id: field
    required property string label
    property alias text: input.text
    property alias hint: input.placeholderText
    property alias password: input.password
    property alias revealed: input.revealed
    property alias readOnly: input.readOnly
    spacing: Style.space(4)
    HomeLabel { text: field.label; color: view.dim; font.pixelSize: Style.font.bodySmall; width: parent.width }
    TextField {
      id: input
      width: parent.width
      Accessible.name: field.label
      onTextChanged: view.issue = ""
      onActiveFocusChanged: if (activeFocus) view.reveal(field)
    }
  }
  signal reveal(Item field)

  Column {
    width: parent.width
    visible: !view.editing
    spacing: Style.space(10)
    Heading { text: view.strings.t("sectionProviders") }
    Repeater {
      model: view.ctrl.providers
      delegate: Rectangle {
        id: providerCard
        required property var modelData
        readonly property var connection: view.ctrl.providerStatus[modelData.id]
        readonly property string phase: !modelData.enabled ? "disabled" : view.ctrl.demoMode ? "idle"
          : connection?.phase || "idle"
        width: view.width
        height: editArea.height + (health.active ? health.height + Style.space(8) : 0)
        radius: Style.cornerRadius || Style.space(3)
        color: Qt.alpha(view.ink, editArea.containsMouse ? 0.09 : 0.05)
        border.color: Qt.alpha(view.ink, 0.15)
        RowLayout {
          anchors.fill: editArea
          anchors.margins: Style.space(10)
          spacing: Style.space(10)
          HomeLabel { text: "\u{F048B}"; color: view.accent; font.pixelSize: Style.font.display }
          ColumnLayout {
            spacing: Style.space(4)
            Layout.fillWidth: true
            RowLayout {
              Layout.fillWidth: true
              HomeLabel {
                text: Model.sanitizePlainText(providerCard.modelData.name || providerCard.modelData.id, 60)
                font.bold: true
                Layout.maximumWidth: providerCard.width * 0.45
              }
              HomeLabel {
                text: "● " + view.strings.t("phase_" + providerCard.phase)
                font.pixelSize: Style.font.bodySmall
                color: providerCard.phase === "error" ? Commons.Color.urgent : providerCard.phase === "connected" ? view.accent : view.dim
              }
              Item { Layout.fillWidth: true }
            }
            HomeLabel {
              text: (providerCard.modelData.kind === "keel" ? "Keel" : "Home Assistant") + " · " + providerCard.modelData.id
              Layout.fillWidth: true
              font.pixelSize: Style.font.bodySmall
              color: view.dim
            }
          }
          HomeLabel { text: "\u{F0CB6}"; color: view.accent; font.pixelSize: Style.font.iconLarge }
        }
        MouseArea {
          id: editArea
          width: parent.width
          height: Style.space(64)
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: view.begin(providerCard.modelData.kind, providerCard.modelData)
        }
        Loader {
          id: health
          active: providerCard.visible && providerCard.phase === "connected"
            && providerCard.connection?.kind === providerCard.modelData.kind
            && !!providerCard.connection?.serverStatus?.fetchedAt
          anchors.top: editArea.bottom
          anchors.horizontalCenter: parent.horizontalCenter
          width: parent.width - Style.space(20)
          sourceComponent: ServerHealth {
            strings: view.strings
            snapshot: providerCard.connection?.serverStatus || ({})
          }
        }
        activeFocusOnTab: true
        Keys.onReturnPressed: view.begin(modelData.kind, modelData)
      }
    }
    RowLayout {
      width: parent.width
      Button {
        text: view.strings.t("addProvider")
        iconText: "\u{F0415}"
        Layout.fillWidth: true
        focusable: true
        bordered: true
        onClicked: { view.confirm = ""; view.mode = "choose" }
      }
      Button {
        text: view.strings.t(view.ctrl.discoverTag ? "discovering" : "btnDiscover")
        iconText: "\u{F0003}"
        Layout.fillWidth: true
        enabled: !view.ctrl.discoverTag
        focusable: true
        bordered: true
        onClicked: view.ctrl.discoverLan()
      }
    }
    Repeater {
      model: view.ctrl.discoveredServers
      delegate: Button {
        required property var modelData
        width: view.width
        text: Model.sanitizePlainText(modelData.name, 24) + " · " + Model.sanitizePlainText(modelData.url, 30)
        focusable: true
        onClicked: view.begin(modelData.kind, null, modelData)
      }
    }
    PanelSeparator {}
    Heading { text: view.strings.t("sectionConnection") }
    Choice {
      values: ["on-demand","persistent"]
      labels: ["modeOnDemand","modePersistent"]
      current: view.ctrl.connectionMode
      onChosen: v => view.ctrl.savePreferences({connectionMode:v})
    }
    Hint { text: view.strings.t(view.ctrl.needsPersistentBridge ? "persistentHint" : "onDemandHint") }
    Heading { text: view.strings.t("sectionCameras") }
    Choice {
      values: ["off","scrypted-handoff","stills"]
      labels: ["cameraOff","cameraScrypted","cameraStills"]
      current: view.ctrl.cameraMode
      onChosen: v => view.ctrl.savePreferences({cameras:{mode:v}})
    }
    Hint { text: view.strings.t("cameraHint_" + view.ctrl.cameraMode) }
    PanelSeparator {}
    RowLayout {
      width: parent.width
      Column {
        Layout.fillWidth: true
        spacing: Style.space(3)
        Heading { text: view.strings.t("sectionAlerts") }
        Hint { text: view.strings.t("alertsHint") }
      }
      ToggleSwitch {
        checked: view.ctrl.alertsEnabled
        trackHeight: Style.space(18)
        onToggled: view.ctrl.savePreferences({ alerts: { enabled: !view.ctrl.alertsEnabled } })
      }
    }
    RowLayout {
      width: parent.width
      visible: view.ctrl.alertsEnabled
      spacing: Style.space(8)
      HomeLabel {
        Layout.fillWidth: true
        font.pixelSize: Style.font.bodySmall
        color: view.dim
        wrapMode: Text.WordWrap
        text: view.strings.t("alertsAutoPopup")
      }
      ToggleSwitch {
        checked: view.ctrl.alertsAutoPopup
        trackHeight: Style.space(16)
        onToggled: view.ctrl.savePreferences({ alerts: { autoPopup: !view.ctrl.alertsAutoPopup } })
      }
      Button {
        text: view.strings.t("btnTestAlert")
        fontSize: Style.font.bodySmall
        foreground: view.accent
        bordered: true
        focusable: true
        onClicked: view.ctrl.triggerTestAlert(view.preview)
      }
    }
    PanelSeparator {}
    RowLayout {
      width: parent.width
      Column {
        Layout.fillWidth: true
        spacing: Style.space(3)
        Heading { text: view.strings.t("sectionDemo") }
        Hint { text: view.strings.t("demoHint") }
      }
      ToggleSwitch {
        checked: view.ctrl.demoMode
        trackHeight: Style.space(18)
        onToggled: view.ctrl.savePreferences({demoMode: !view.ctrl.demoMode})
      }
    }
    Button {
      visible: view.ctrl.providers.length > 0 && view.confirm === ""
      text: view.strings.t("btnSignOutAll")
      foreground: view.dim
      focusable: true
      onClicked: view.confirm = "all"
    }
  }

  Column {
    width: parent.width
    visible: view.mode === "choose"
    spacing: Style.space(9)
    Heading { text: view.strings.t("addProvider") }
    Button { width: parent.width; text: view.strings.t("btnAddKeel"); bordered: true; focusable: true; onClicked: view.begin("keel") }
    Button { width: parent.width; text: view.strings.t("btnAddHa"); bordered: true; focusable: true; onClicked: view.begin("home_assistant") }
  }

  Column {
    width: parent.width
    visible: view.mode === "keel" || view.ha
    spacing: Style.space(9)
    Heading { text: view.strings.t(view.original ? "editProvider" : "addProvider") + " · " + (view.ha ? "Home Assistant" : "Keel") }
    RowLayout {
      width: parent.width
      Field { id: idField; label: view.strings.t("labelProviderId"); readOnly: !!view.original; Layout.fillWidth: true }
      Field { id: priorityField; label: view.strings.t("labelPriority"); Layout.preferredWidth: Style.space(150) }
    }
    Field { id: nameField; width: parent.width; label: view.strings.t("providerName") }
    Field {
      id: urlField
      width: parent.width
      label: view.strings.t("labelUrl")
      hint: view.ha ? "https://ha.your-tailnet.ts.net" : "https://keel.your-tailnet.ts.net"
      onTextChanged: view.clearSecrets()
    }
    Hint {
      visible: Model.isTailscaleHost(urlField.text)
      text: view.strings.t("tailscaleHint")
      color: view.accent
    }
    Field {
      id: pinField
      width: parent.width
      visible: !view.ha
      label: view.strings.t("labelTlsPinOptional")
      hint: view.strings.t("hintTlsPin")
    }
    Field { id: localField; width: parent.width; visible: view.ha; label: view.strings.t("labelLocalUrl") }
    Field { id: ssidField; width: parent.width; visible: view.ha; label: view.strings.t("labelTrustedSsids") }
    RowLayout {
      width: parent.width
      visible: view.ha
      HomeLabel {
        text: view.strings.t("labelPlaintextWarn")
        font.pixelSize: Style.font.bodySmall
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
      }
      ToggleSwitch {
        id: plaintext
        accent: Commons.Color.urgent
        trackHeight: Style.space(16)
        onToggled: checked = !checked
      }
    }
    Field {
      id: tokenField
      width: parent.width
      password: true
      label: view.strings.t("labelToken")
      hint: view.savedToken ? view.strings.t("storedToken") : ""
    }
    RowLayout {
      width: parent.width
      Field { id: includeField; label: view.strings.t("labelIncludeDomains"); Layout.fillWidth: true; Layout.preferredWidth: 1 }
      Field { id: excludeField; label: view.strings.t("labelExcludeDomains"); Layout.fillWidth: true; Layout.preferredWidth: 1 }
    }
    Hint { visible: !!view.issue; text: view.strings.t(view.issue); color: Commons.Color.urgent }
    Flow {
      width: parent.width
      spacing: Style.space(5)
      Button { text: view.strings.t("btnCancel"); focusable: true; onClicked: view.cancelEdit() }
      Button {
        text: view.strings.t("btnSaveProvider")
        foreground: view.accent
        bordered: true
        focusable: true
        onClicked: view.submitProvider(false)
      }
      Button {
        visible: view.ha
        text: view.strings.t("btnOAuthSignIn")
        bordered: true
        focusable: true
        onClicked: view.submitProvider(true)
      }
      Button {
        visible: !!view.original && view.confirm === ""
        text: view.strings.t("btnRemove")
        foreground: Commons.Color.urgent
        focusable: true
        onClicked: view.confirm = "one"
      }
    }
  }
  RowLayout {
    id: confirmation
    width: parent.width
    visible: Boolean(view.confirm)
    onVisibleChanged: if (visible) Qt.callLater(() => view.reveal(confirmation))
    HomeLabel {
      Layout.fillWidth: true
      wrapMode: Text.WordWrap
      text: view.strings.t(view.confirm === "all" ? "confirmSignout" : "confirmRemove")
      color: Commons.Color.urgent
    }
    Button { text: view.strings.t("btnCancel"); onClicked: view.confirm = "" }
    Button {
      text: view.strings.t("btnConfirmActuate")
      foreground: Commons.Color.urgent
      onClicked: {
        view.clearSecrets()
        if (view.confirm === "all") view.ctrl.signOutAll()
        else if (view.original) view.ctrl.removeProvider(view.original.id)
        view.confirm = ""
      }
    }
  }
}
