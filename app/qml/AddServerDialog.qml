import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// "Add server" dialog: turns a LAN media server (HTTP index such as h5ai, or
// FTP) into an rclone remote. The backend tests the connection first and only
// saves when the server answers (app/remotes.py). On success it emits
// serverAdded(remote) so the page can offer "Use in Link".
Popup {
    id: dlg
    objectName: "addServerDialog"

    signal serverAdded(string remote)

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 460
    modal: true
    closePolicy: busy ? Popup.NoAutoClose : (Popup.CloseOnEscape | Popup.CloseOnPressOutside)
    padding: 22
    topPadding: 20

    property string kind: "http"            // "http" | "ftp"
    property bool anonymous: true
    property bool tls: false
    property bool busy: false
    property string resultMsg: ""
    property bool resultOk: false
    property int tok: 0

    readonly property string nameVal: nameField.text.trim()
    readonly property bool nameOk: /^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,39}$/.test(nameVal)
    readonly property bool canSubmit: nameOk && addrField.text.trim() !== ""
                                      && (kind === "http" || anonymous || userField.text.trim() !== "")
                                      && !busy

    function openFor(k) {
        kind = k || "http"
        anonymous = true; tls = false; busy = false; resultMsg = ""; resultOk = false
        nameField.text = ""; addrField.text = ""; portField.text = ""
        userField.text = ""; passField.text = ""
        open()
    }

    // Test hook + the button: fill from an object, then submit.
    function fill(o) {
        if (o.kind) kind = o.kind
        nameField.text = String(o.name || "")
        addrField.text = String(o.address || "")
        portField.text = String(o.port || "")
        anonymous = !o.user
        userField.text = String(o.user || "")
        passField.text = String(o.password || "")
    }

    function submit() {
        if (!canSubmit) return
        busy = true; resultMsg = ""; tok += 1
        var spec = { name: nameVal, kind: kind, address: addrField.text.trim() }
        if (kind === "ftp") {
            spec.port = portField.text.trim()
            spec.tls = tls
            if (!anonymous) { spec.user = userField.text.trim(); spec.password = passField.text }
        }
        backend.requestAsync("addServer", String(tok), JSON.stringify(spec))
    }

    Connections {
        target: backend
        function onAsyncResult(kind, token, data) {
            if (kind !== "addServer" || token !== String(dlg.tok)) return
            var r = {}
            try { r = JSON.parse(data) } catch (e) {}
            dlg.busy = false
            dlg.resultOk = r.ok === true
            dlg.resultMsg = String(r.msg || r.problem || "Unknown result")
            if (dlg.resultOk) {
                passField.text = ""                 // don't keep the password around
                dlg.close()
                dlg.serverAdded(String(r.remote || ""))
            }
        }
    }

    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { property: "scale"; from: 0.96; to: 1.0; duration: 200; easing.type: Easing.OutCubic }
    }
    exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: 120 } }

    Overlay.modal: Rectangle { color: "#99070b14" }

    // Flat surface on purpose: no layer.effect / MultiEffect (crash policy).
    background: Rectangle {
        radius: 18
        color: T.bgDialog
        border.color: T.glassBorderStrong
        border.width: 1
        Rectangle {
            anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right
            height: 2; radius: 2
            gradient: Gradient {
                GradientStop { position: 0.0; color: T.accent }
                GradientStop { position: 1.0; color: T.purple }
            }
        }
    }

    // segmented choice chip
    component Chip: Rectangle {
        id: chip
        property string label: ""
        property bool on: false
        signal picked()
        radius: 8
        implicitHeight: 30
        implicitWidth: chipTxt.width + 26
        color: on ? Qt.alpha(T.accent, 0.18) : (chipMa.containsMouse ? T.glassHover : "#0DFFFFFF")
        border.color: on ? Qt.alpha(T.accent, 0.6) : T.glassBorder
        border.width: 1
        Text {
            id: chipTxt
            anchors.centerIn: parent
            text: chip.label
            color: chip.on ? T.fg : T.fgMuted
            font.pixelSize: T.fsCap
            font.bold: chip.on
        }
        MouseArea {
            id: chipMa
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: chip.picked()
        }
    }

    contentItem: ColumnLayout {
        id: panel
        objectName: "addServerPanel"
        // mirrored for the offscreen test harness
        readonly property bool dlgBusy: dlg.busy
        readonly property bool dlgCanSubmit: dlg.canSubmit
        readonly property string dlgKind: dlg.kind
        readonly property string dlgResult: dlg.resultMsg

        spacing: 12

        ColumnLayout {
            spacing: 2
            Text {
                text: "Add a media server"
                color: T.fg
                font.pixelSize: T.fsH
                font.bold: true
            }
            Text {
                Layout.fillWidth: true
                text: "Your ISP's local server, as an rclone source. LANflix tests the "
                      + "connection before saving anything."
                color: T.fgDim
                font.pixelSize: T.fsCap
                wrapMode: Text.WordWrap
            }
        }

        RowLayout {
            spacing: 8
            Chip { label: "HTTP / h5ai index"; on: dlg.kind === "http"; onPicked: if (!dlg.busy) dlg.kind = "http" }
            Chip { label: "FTP"; on: dlg.kind === "ftp"; onPicked: if (!dlg.busy) dlg.kind = "ftp" }
        }

        WizardField {
            id: nameField
            label: "NAME"
            glyph: "N"
            placeholder: "e.g. CircleFTP"
            maxLen: 40
            errorText: (text.trim() !== "" && !dlg.nameOk)
                       ? "Letters, digits, _ . - only (no spaces)" : ""
            helpText: "How the server appears in LANflix and rclone"
        }

        WizardField {
            id: addrField
            label: "ADDRESS"
            glyph: dlg.kind === "ftp" ? "F" : "H"
            mono: true
            placeholder: dlg.kind === "ftp" ? "ftp://10.16.100.244/Movies"
                                            : "http://172.16.50.14/DHAKA-FLIX-14/"
            helpText: dlg.kind === "ftp"
                      ? "Host or ftp:// URL; a /folder at the end mounts only that folder"
                      : "The page you open in the browser to browse the server"
            onAccepted: dlg.submit()
        }

        RowLayout {
            visible: dlg.kind === "ftp"
            Layout.fillWidth: true
            spacing: 10
            WizardField {
                id: portField
                Layout.preferredWidth: 110
                Layout.fillWidth: false
                label: "PORT"
                glyph: "#"
                mono: true
                placeholder: "21"
                maxLen: 5
                valid: /^\d{0,5}$/.test(text.trim())
            }
            ColumnLayout {
                spacing: 6
                Text { text: "LOGIN"; color: T.fg; font.pixelSize: T.fsCap; font.bold: true; font.letterSpacing: T.lsLabel }
                RowLayout {
                    spacing: 8
                    Chip { label: "Anonymous"; on: dlg.anonymous; onPicked: if (!dlg.busy) dlg.anonymous = true }
                    Chip { label: "Username"; on: !dlg.anonymous; onPicked: if (!dlg.busy) dlg.anonymous = false }
                    Chip { label: "FTPS"; on: dlg.tls; onPicked: if (!dlg.busy) dlg.tls = !dlg.tls }
                }
            }
        }

        RowLayout {
            visible: dlg.kind === "ftp" && !dlg.anonymous
            Layout.fillWidth: true
            spacing: 10
            WizardField { id: userField; label: "USERNAME"; glyph: "U"; placeholder: "user" }
            WizardField {
                id: passField
                label: "PASSWORD"
                glyph: "*"
                placeholder: "password"
                valid: true
                Component.onCompleted: fieldItem.echoMode = TextInput.Password
                helpText: "Stored obscured in rclone.conf"
            }
        }

        Text {
            Layout.fillWidth: true
            visible: dlg.resultMsg !== "" || dlg.busy
            text: dlg.busy ? "Testing the connection..." : dlg.resultMsg
            color: dlg.busy ? T.fgMuted : (dlg.resultOk ? T.success : T.danger)
            font.pixelSize: T.fsCap
            wrapMode: Text.WordWrap
        }

        RowLayout {
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            GlowButton { text: "Cancel"; kind: "ghost"; enabled: !dlg.busy; onClicked: dlg.close() }
            GlowButton {
                text: dlg.busy ? "Testing..." : "Test & Add"
                kind: "primary"
                showBusy: dlg.busy
                enabled: dlg.canSubmit
                onClicked: dlg.submit()
            }
        }
    }
}
