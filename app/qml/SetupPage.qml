import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

// First-run onboarding wizard (release-plan §5, built out from the original
// detect-and-confirm screen).
//
// Steps:
//   0 WELCOME    — the two doors (fresh setup / I already have one)
//   1 GREETING   — what LANflix will and will not touch, then the system check
//   2 RCLONE     — detect, or explicitly download (SHA-256 verified)
//   3 SOURCE     — pick the rclone remote; optional Plex API override
//   4 DESTINATION— where to mount, with a picker and suggestions
//   5 REVIEW     — final probe pass, then confirm
//
// Every value shown is real: probe rows come from backend.runSetupProbe(),
// environment rows from backend.getWizardEnv(), and the validity chips from the
// check* slots. A missing piece renders its failure text — never a fake tick.
//
// Probe fetch state lives HERE (not in Main.qml) so the wizard is self-contained
// and the selftest can drive one screen; save/refresh still flows through the
// backend's sanctioned slots.
Item {
    id: root
    objectName: "setupPage"

    property string mode: ""          // "" = welcome · "started" · "existing"
    property string probeJson: "{}"
    property bool checking: false
    property int step: 0
    readonly property int lastStep: 5

    // callbacks (same pattern as the pages' requestPage)
    property var requestBegin: null   // function(mode)
    property var requestDone: null    // function()
    property var requestBack: null    // function()

    // ── parsed probe rows (from backend.getSetupProbe / setupProbeChanged) ──
    readonly property var parsedProbe: {
        var d = {}
        try { d = JSON.parse(probeJson) } catch (e) {}
        return (d && typeof d === "object") ? d : {}
    }
    readonly property var rows: Array.isArray(parsedProbe.rows) ? parsedProbe.rows : []
    readonly property bool hasRows: rows.length > 0
    // True only when the payload arrived but carried no rows — the honest
    // "probe ran and found nothing" state. An empty initial "{}" is NOT this.
    readonly property bool missingProbe:
        probeJson !== "{}" && Object.keys(parsedProbe).length > 0 && !hasRows

    // ── live probe fetch (self-contained) ──
    property bool probing: false
    Component.onCompleted: refreshProbe()
    function refreshProbe() {
        probing = true
        backend.runSetupProbe()
    }
    Connections {
        target: backend
        function onSetupProbeChanged(data) {
            root.probeJson = data
            root.probing = false
        }
    }
    function rowFor(label) {
        for (var i = 0; i < rows.length; i++)
            if (String(rows[i].label || "") === label) return rows[i]
        return null
    }
    readonly property var rcloneRow: rowFor("RCLONE")
    readonly property var remoteRow: rowFor("REMOTE SOURCE")
    readonly property var mountRow: rowFor("MEDIA MOUNT")
    readonly property var plexRow: rowFor("PLEX MEDIA SERVER")

    // ── wizard environment (drives, remotes, suggestions) ──
    property string envJson: "{}"
    readonly property var env: {
        var d = {}
        try { d = JSON.parse(envJson) } catch (e) {}
        return (d && typeof d === "object") ? d : {}
    }
    // Parse explicitly and hand the object to the prefill. Reading the `env`
    // binding from inside a change handler is unreliable: QML re-evaluates
    // dependent bindings lazily, so the handler can observe the PREVIOUS value
    // and prefill from "{}" — which is exactly the bug this avoids.
    // Off the GUI thread: getWizardEnv runs rclone version/config/listremotes
    // and a drive scan. The reply lands in onAsyncResult below.
    property int envTok: 0
    function loadEnv() {
        envTok += 1
        backend.requestAsync("wizardEnv", String(envTok), "")
    }
    function applyEnv(raw) {
        envJson = raw
        var e = {}
        try { e = JSON.parse(raw) } catch (err) {}
        prefillFrom((e && typeof e === "object") ? e : {})
    }

    // ── user choices, pre-filled from the environment ──
    property string fRemote: ""
    property string fTarget: ""
    property string fPlexUrl: ""
    property bool prefillDone: false
    function prefillFrom(e) {
        if (prefillDone) return
        var names = e.remote_names || []
        if (!fRemote) {
            if ((e.remotes || []).length > 0)
                fRemote = String(e.remotes[0].name || "") + ":"
            else if (names.length > 0)
                fRemote = String(names[0]) + ":"
        }
        if (!fTarget) fTarget = String(e.suggested_target || "")
        if (!fPlexUrl) fPlexUrl = String(e.plex_base_url || "")
        prefillDone = true
    }

    // ── validation results (from the backend check slots) ──
    property string targetResultJson: "{}"
    readonly property var targetResult: {
        var d = {}
        try { d = JSON.parse(targetResultJson) } catch (e) {}
        return (d && typeof d === "object") ? d : {}
    }
    property string remoteResultJson: "{}"
    readonly property var remoteResult: {
        var d = {}
        try { d = JSON.parse(remoteResultJson) } catch (e) {}
        return (d && typeof d === "object") ? d : {}
    }
    // Checks run on a worker thread (debounced per keystroke). While a check
    // is in flight the result is "pending", so Continue can never act on the
    // PREVIOUS value's verdict.
    property int targetTok: 0
    property int remoteTok: 0
    function requestTarget() {
        targetTok += 1
        backend.requestAsync("targetFolder", String(targetTok), fTarget)
    }
    function requestRemote() {
        remoteTok += 1
        backend.requestAsync("remote", String(remoteTok), fRemote)
    }
    function revalidate() {
        if (fTarget.trim() !== "") requestTarget()
        if (fRemote.trim() !== "") requestRemote()
    }
    Timer { id: targetCheckTimer; interval: 100; onTriggered: root.requestTarget() }
    Timer { id: remoteCheckTimer; interval: 100; onTriggered: root.requestRemote() }
    onFTargetChanged: { targetResultJson = '{"pending":true}'; targetCheckTimer.restart() }
    onFRemoteChanged: { remoteResultJson = '{"pending":true}'; remoteCheckTimer.restart() }

    // ── rclone download ──
    property bool downloading: false
    property real dlPct: 0
    property string dlMsg: ""
    property string dlReason: ""
    property bool dlDone: false
    property bool dlOk: false
    Connections {
        target: backend
        function onAsyncResult(kind, token, data) {
            if (kind === "wizardEnv" && token === String(root.envTok)) root.applyEnv(data)
            else if (kind === "targetFolder" && token === String(root.targetTok)) root.targetResultJson = data
            else if (kind === "remote" && token === String(root.remoteTok)) root.remoteResultJson = data
        }
        function onDownloadProgress(data) {
            try { root.dlPct = JSON.parse(data).pct || 0 } catch (e) {}
        }
        function onDownloadFinished(data) {
            var d = {}
            try { d = JSON.parse(data) } catch (e) {}
            root.downloading = false
            root.dlDone = true
            root.dlOk = d.ok === true
            root.dlMsg = String(d.msg || "")
            root.dlReason = String(d.reason || "")
            root.loadEnv()
            root.refreshProbe()
        }
    }
    function startDownload() {
        dlDone = false; dlOk = false; dlMsg = ""; dlReason = ""; dlPct = 0
        downloading = true
        backend.startRcloneDownload()
    }

    // ── navigation ──
    function begin(m) {
        mode = m
        prefillDone = false          // a fresh entry re-reads the environment
        loadEnv()
        step = 1
        refreshProbe()
    }
    function next() { if (step < lastStep) step += 1 }
    function back() {
        if (step <= 1) { mode = ""; step = 0; return }
        step -= 1
    }
    // Can the user leave the current step? Only Destination and Source gate.
    readonly property bool canAdvance: {
        if (step === 3) return fRemote.trim() !== "" && remoteResult.ok === true
        if (step === 4) return fTarget.trim() !== "" && targetResult.ok === true
        return true
    }
    function finishAndSave() {
        // Persist the user's choices through the sanctioned paths, then hand
        // back to the dashboard. The mount link registry is written with
        // links.save_registry via saveMountLinks; settings via saveSettings.
        var e = env
        // MERGE into the existing registry: replacing it wholesale silently
        // deleted every other mount link (lost "Plex Media" 2026-10-25).
        var name = "main"
        var links = []
        try { links = JSON.parse(backend.getMountLinks()).links || [] } catch (err) {}
        links = links.filter(function (l) { return l.name !== name })
        links.push({name: name, remote: fRemote.trim(), target: fTarget.trim()})
        backend.saveMountLinks(JSON.stringify({active: name, links: links}))
        if (fPlexUrl.trim() !== "")
            backend.saveSettings({plex_base_url: fPlexUrl.trim()})
        backend.completeSetup()          // → setupComplete → showingSetup = false
    }

    // ── step chrome ──
    readonly property var stepTitles: [
        "", "SYSTEM CHECK", "RCLONE", "REMOTE SOURCE", "MOUNT FOLDER", "REVIEW"
    ]

    // centred content column
    ColumnLayout {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        width: Math.min(760, parent.width - 80)
        spacing: 18

        // ══════════════════ STEP 0 — WELCOME ══════════════════
        ColumnLayout {
            Layout.fillWidth: true
            visible: root.step === 0
            spacing: 14

            Text {
                Layout.alignment: Qt.AlignHCenter
                text: "◈"
                color: T.accent
                font.pixelSize: 44
            }
            Text {
                Layout.alignment: Qt.AlignHCenter
                text: "LANFLIX"
                color: T.fg
                font.pixelSize: T.fsDisplay
                font.bold: true
                font.letterSpacing: T.lsDisplay
            }
            Text {
                Layout.alignment: Qt.AlignHCenter
                text: "Your home media, one dashboard"
                color: T.fgMuted
                font.pixelSize: T.fsBody
            }
            Text {
                Layout.alignment: Qt.AlignHCenter
                text: "Everything is checked locally. Nothing runs without your say-so."
                color: T.fgDim
                font.pixelSize: T.fsBody2
            }
            RowLayout {
                Layout.alignment: Qt.AlignHCenter
                spacing: 12
                GlowButton {
                    text: "Get Started"
                    kind: "primary"
                    onClicked: root.begin("started")
                }
                GlowButton {
                    text: "I already have a setup"
                    kind: "ghost"
                    onClicked: root.begin("existing")
                }
            }
        }

        // ══════════════════ STEPS 1..5 — WIZARD BODY ══════════════════
        ColumnLayout {
            Layout.fillWidth: true
            visible: root.step > 0
            spacing: 16

            WizardStepHeader {
                visible: root.step >= 1 && root.step <= 5
                step: root.step + 1
                total: 6
                title: root.stepTitles[root.step]
                subtitle: {
                    if (root.step === 1)
                        return root.mode === "existing"
                            ? "You said you already have a setup — verifying what's actually here."
                            : "Looking for the pieces LANflix needs: rclone, your remote source, and Plex."
                    if (root.step === 2)
                        return "LANflix mounts your media with rclone. This checks whether rclone is ready, or offers to fetch it."
                    if (root.step === 3)
                        return "Pick the rclone remote that holds your media. Its endpoint lives in rclone.conf — credentials are never read or shown."
                    if (root.step === 4)
                        return "Choose the local folder rclone mounts onto. Plex libraries scan this folder, so changing it later means re-pointing them."
                    return "Here is exactly what will be saved. Nothing is applied until you press Finish."
                }
            }

            // ─────────── STEP 1: system check ───────────
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.step === 1
                spacing: 14

                RowLayout {
                    Layout.alignment: Qt.AlignHCenter
                    visible: root.probing
                    spacing: 8
                    Text {
                        text: "⚙"
                        color: T.accent
                        font.pixelSize: T.fsBody
                        RotationAnimator on rotation {
                            from: 0; to: 360; duration: 900
                            loops: Animation.Infinite
                            running: root.probing
                        }
                    }
                    Text {
                        text: "Probing this machine…"
                        color: T.fgMuted
                        font.pixelSize: T.fsBody2
                    }
                }

                Card {
                    Layout.fillWidth: true
                    autoHeight: true
                    visible: !root.probing && root.hasRows

                    ColumnLayout {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 0

                        Repeater {
                            model: root.hasRows ? root.rows : []

                            delegate: Item {
                                required property int index
                                required property var modelData

                                Layout.fillWidth: true
                                implicitHeight: rowContent.implicitHeight + 18

                                Rectangle {
                                    anchors.top: parent.top
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    height: 1
                                    color: T.border
                                    visible: index > 0
                                }

                                RowLayout {
                                    id: rowContent
                                    anchors.top: parent.top
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    spacing: 12

                                    Text {
                                        text: modelData.label
                                        color: T.fg
                                        font.pixelSize: T.fsH
                                        font.bold: true
                                        Layout.preferredWidth: 170
                                    }

                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 3
                                        Text {
                                            width: parent.width
                                            wrapMode: Text.WordWrap
                                            text: modelData.detail
                                            color: T.fgMuted
                                            font.pixelSize: T.fsBody2
                                        }
                                        Text {
                                            width: parent.width
                                            wrapMode: Text.WordWrap
                                            visible: modelData.hint !== undefined
                                            text: modelData.hint || ""
                                            color: T.warning
                                            font.pixelSize: T.fsBody2
                                        }
                                        Text {
                                            width: parent.width
                                            visible: modelData.link !== undefined
                                            text: "↗ " + (modelData.link || "")
                                                    .replace(/^https?:\/\//, "").split("/")[0]
                                            color: T.accent
                                            font.pixelSize: T.fsBody2
                                            font.bold: true
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: backend.openLink(modelData.link)
                                            }
                                        }
                                    }

                                    StatusPill {
                                        label: modelData.chip
                                        state: modelData.ok ? "ok"
                                             : (modelData.chip === "NOT MOUNTED"
                                                || modelData.chip === "STOPPED"
                                                || modelData.chip === "PARTIAL") ? "warn"
                                             : "down"
                                        Layout.alignment: Qt.AlignVCenter
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // ─────────── STEP 2: rclone ───────────
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.step === 2
                spacing: 14

                Card {
                    Layout.fillWidth: true
                    autoHeight: true

                    ColumnLayout {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 10

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 10
                            Text {
                                text: root.env.rclone_found ? "✓" : "◌"
                                color: root.env.rclone_found ? T.success : T.warning
                                font.pixelSize: T.fsH
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    text: root.env.rclone_found
                                        ? "rclone is ready"
                                        : "rclone was not found"
                                    color: T.fg
                                    font.pixelSize: T.fsBody2
                                    font.bold: true
                                }
                                Text {
                                    Layout.fillWidth: true
                                    wrapMode: Text.WordWrap
                                    text: root.env.rclone_found
                                        ? String(root.env.rclone_version || "detected")
                                          + "  ·  " + String(root.env.rclone_path || "")
                                        : "LANflix needs rclone to serve your media. "
                                          + "You can download it now, or install it yourself."
                                    color: T.fgMuted
                                    font.pixelSize: T.fsMicro
                                }
                            }
                        }

                        // Download affordance — only when rclone is absent and
                        // this is not the sandbox.
                        ColumnLayout {
                            Layout.fillWidth: true
                            visible: !root.env.rclone_found && root.env.rclone_available !== false
                            spacing: 8

                            RowLayout {
                                spacing: 10
                                GlowButton {
                                    text: root.downloading ? "Downloading…" : "Download rclone"
                                    kind: "primary"
                                    showBusy: root.downloading
                                    enabled: !root.downloading
                                    onClicked: root.startDownload()
                                }
                                GlowButton {
                                    text: "Cancel"
                                    kind: "ghost"
                                    visible: root.downloading
                                    onClicked: backend.cancelRcloneDownload()
                                }
                                GlowButton {
                                    text: "Open download page"
                                    kind: "ghost"
                                    visible: !root.downloading
                                    onClicked: backend.openLink("https://rclone.org/downloads/")
                                }
                            }

                            // progress bar (only while downloading)
                            Rectangle {
                                Layout.fillWidth: true
                                height: 6
                                radius: 3
                                color: "#14FFFFFF"
                                visible: root.downloading
                                Rectangle {
                                    width: parent.width * Math.max(0, Math.min(1, root.dlPct / 100))
                                    height: parent.height
                                    radius: parent.radius
                                    color: T.accent
                                    Behavior on width { NumberAnimation { duration: 120 } }
                                }
                            }

                            Text {
                                Layout.fillWidth: true
                                visible: root.downloading
                                text: "Downloading… " + root.dlPct.toFixed(1) + "%  (verifying against rclone's published SHA-256)"
                                color: T.fgMuted
                                font.pixelSize: T.fsMicro
                            }

                            Text {
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                                visible: root.dlDone && root.dlMsg !== ""
                                text: root.dlMsg
                                color: root.dlOk ? T.success : T.danger
                                font.pixelSize: T.fsMicro
                            }

                            // On failure the guided path stays available.
                            Text {
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                                visible: root.dlDone && !root.dlOk
                                text: "You can also install rclone yourself and press Re-check — "
                                      + "LANflix will pick it up from PATH or a standard location."
                                color: T.fgDim
                                font.pixelSize: T.fsMicro
                            }
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    GlowButton {
                        text: "Re-check"
                        kind: "ghost"
                        showBusy: root.probing
                        enabled: !root.probing && !root.downloading
                        onClicked: { root.loadEnv(); root.refreshProbe() }
                    }
                    Item { Layout.fillWidth: true }
                }
            }

            // ─────────── STEP 3: remote source ───────────
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.step === 3
                spacing: 14

                // Remote chips — same affordance as the Links page dialog.
                Card {
                    Layout.fillWidth: true
                    autoHeight: true
                    visible: (root.env.remotes || []).length > 0

                    ColumnLayout {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 8

                        Text {
                            text: "CONFIGURED REMOTES"
                            color: T.fgDim
                            font.pixelSize: T.fsMicro
                            font.bold: true
                            font.letterSpacing: T.lsLabel
                        }

                        Flow {
                            Layout.fillWidth: true
                            spacing: 8

                            Repeater {
                                model: root.env.remotes || []

                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property string rname: String(modelData.name || "")
                                    readonly property string rt: String(modelData.type || "")
                                    readonly property string ru: String(modelData.url || modelData.host || "")

                                    radius: 8
                                    implicitWidth: chipRow.implicitWidth + 20
                                    implicitHeight: 30
                                    color: root.fRemote === (rname + ":")
                                           ? Qt.alpha(T.accent, 0.18)
                                           : (chipMa.containsMouse ? T.glassHover : "#12FFFFFF")
                                    border.color: root.fRemote === (rname + ":")
                                                  ? Qt.alpha(T.accent, 0.55)
                                                  : T.glassBorder
                                    border.width: 1

                                    RowLayout {
                                        id: chipRow
                                        anchors.centerIn: parent
                                        spacing: 7
                                        Text {
                                            text: parent.parent.rname + ":"
                                            color: T.fg
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsBody2
                                            font.bold: true
                                        }
                                        Text {
                                            visible: rt !== ""
                                            text: rt
                                            color: T.purple
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsMicro
                                        }
                                    }

                                    MouseArea {
                                        id: chipMa
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: root.fRemote = parent.rname + ":"
                                    }

                                    ToolTip.visible: chipMa.containsMouse && ru !== ""
                                    ToolTip.text: ru
                                }
                            }
                        }
                    }
                }

                WizardField {
                    id: remoteField
                    label: "RCLONE REMOTE"
                    glyph: "↗"
                    mono: true
                    placeholder: "name: or name:/sub/path   e.g. DhakaFlixAll:"
                    Binding on text { value: root.fRemote }
                    onTextEdited: root.fRemote = text
                    errorText: (root.fRemote.trim() !== "" && root.remoteResult.ok !== true)
                               ? String(root.remoteResult.problem || "") : ""
                    helpText: "Only the remote NAME is stored — credentials stay in rclone.conf."
                }

                Card {
                    Layout.fillWidth: true
                    autoHeight: true

                    ColumnLayout {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 8

                        Text {
                            text: "OPTIONAL — PLEX API ADDRESS"
                            color: T.fgDim
                            font.pixelSize: T.fsMicro
                            font.bold: true
                            font.letterSpacing: T.lsLabel
                        }
                        WizardField {
                            id: plexField
                            label: "PLEX BASE URL"
                            glyph: "◈"
                            mono: true
                            placeholder: "http://127.0.0.1:32400"
                            Binding on text { value: root.fPlexUrl }
                            onTextEdited: root.fPlexUrl = text
                            helpText: "Leave blank unless Plex listens somewhere other than this machine."
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    visible: (root.env.remotes || []).length === 0
                    text: "No rclone remotes are configured yet. Run `rclone config` in a "
                          + "terminal to add one, then press Re-check — or type a remote "
                          + "name if you have one configured elsewhere."
                    color: T.warning
                    font.pixelSize: T.fsBody2
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    GlowButton {
                        text: "Re-check remotes"
                        kind: "ghost"
                        onClicked: { root.loadEnv(); root.revalidate() }
                    }
                    Item { Layout.fillWidth: true }
                }
            }

            // ─────────── STEP 4: destination ───────────
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.step === 4
                spacing: 12

                // Drive suggestions, each with real free space.
                Card {
                    Layout.fillWidth: true
                    autoHeight: true
                    visible: (root.env.drives || []).length > 0

                    ColumnLayout {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 8

                        Text {
                            text: "AVAILABLE DRIVES"
                            color: T.fgDim
                            font.pixelSize: T.fsMicro
                            font.bold: true
                            font.letterSpacing: T.lsLabel
                        }

                        Flow {
                            Layout.fillWidth: true
                            spacing: 8

                            Repeater {
                                model: root.env.drives || []

                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property string droot: String(modelData.root || "")
                                    radius: 8
                                    implicitWidth: dRow.implicitWidth + 20
                                    implicitHeight: 34
                                    color: driveMa.containsMouse ? T.glassHover : "#12FFFFFF"
                                    border.color: T.glassBorder
                                    border.width: 1

                                    RowLayout {
                                        id: dRow
                                        anchors.centerIn: parent
                                        spacing: 7
                                        Text {
                                            text: parent.parent.droot
                                            color: T.fg
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsBody2
                                            font.bold: true
                                        }
                                        Text {
                                            text: String(modelData.free_gb || 0) + " GB free"
                                                  + (modelData.label === "network" ? " · net" : "")
                                            color: T.fgDim
                                            font.pixelSize: T.fsMicro
                                        }
                                    }

                                    MouseArea {
                                        id: driveMa
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        // Append the standard folder name to the
                                        // drive root rather than mounting at the
                                        // root itself.
                                        onClicked: root.fTarget = parent.droot + "PlexMedia"
                                    }
                                }
                            }
                        }
                    }
                }

                WizardField {
                    id: targetField
                    label: "MOUNT FOLDER (MOUNT TARGET)"
                    glyph: "▣"
                    mono: true
                    placeholder: "e.g. M:\\PlexMedia"
                    Binding on text { value: root.fTarget }
                    onTextEdited: root.fTarget = text
                    errorText: (root.fTarget.trim() !== "" && root.targetResult.ok !== true)
                               ? String(root.targetResult.problem || "") : ""
                    warnText: {
                        if (!root.targetResult.exists) return ""
                        if (root.targetResult.empty === true)
                            return "This folder exists and is empty — ideal for a mount."
                        if (root.targetResult.is_mount === true)
                            return "This is the folder rclone is already serving — its contents are your media."
                        return ""
                    }
                    helpText: "The folder is created if missing. Nothing on disk is deleted by mounting."
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    GlowButton {
                        text: "Choose folder…"
                        kind: "ghost"
                        onClicked: folderDialog.open()
                    }
                    GlowButton {
                        text: "Use suggested"
                        kind: "ghost"
                        visible: String(root.env.suggested_target || "") !== ""
                        onClicked: root.fTarget = String(root.env.suggested_target || "")
                    }
                    Item { Layout.fillWidth: true }
                }

                // free space at the chosen target, when measurable
                Text {
                    Layout.fillWidth: true
                    visible: root.targetResult.free_gb !== undefined
                             && root.targetResult.free_gb !== null
                    text: "Free space where this folder will live: "
                          + String(root.targetResult.free_gb || 0) + " GB"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                }

                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    visible: root.targetResult.is_mount === true
                    text: "This is the folder Plex is already pointed at, so your existing "
                          + "libraries will keep working."
                    color: T.success
                    font.pixelSize: T.fsMicro
                }
            }

            // ─────────── STEP 5: review ───────────
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.step === 5
                spacing: 12

                Card {
                    Layout.fillWidth: true
                    autoHeight: true

                    ColumnLayout {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 10

                        Repeater {
                            model: [
                                { k: "RCLONE",  v: root.env.rclone_found
                                       ? String(root.env.rclone_version || "ready")
                                       : "not found — mount will fail" },
                                { k: "REMOTE",  v: root.fRemote || "—" },
                                { k: "MOUNT FOLDER", v: root.fTarget || "—" },
                                { k: "PLEX API", v: (root.fPlexUrl || "").trim() !== ""
                                       ? root.fPlexUrl : "default (127.0.0.1:32400)" },
                                // A Plex setting, not one this wizard writes —
                                // but it decides whether a failed scan can drop
                                // items permanently, so it is stated up front.
                                // bridge._trash_guard() enforces it on start.
                                { k: "TRASH SAFETY", v: "Plex will not empty its trash "
                                       + "automatically, so removed items stay recoverable" }
                            ]

                            delegate: Item {
                                required property var modelData
                                Layout.fillWidth: true
                                implicitHeight: revRow.implicitHeight + 6

                                RowLayout {
                                    id: revRow
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    spacing: 12
                                    Text {
                                        text: parent.parent.modelData.k
                                        color: T.fgDim
                                        font.pixelSize: T.fsMicro
                                        font.bold: true
                                        font.letterSpacing: T.lsMicro
                                        Layout.preferredWidth: 140
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: parent.parent.modelData.v
                                        color: T.fg
                                        font.family: T.fontMono
                                        font.pixelSize: T.fsBody2
                                        elide: Text.ElideMiddle
                                    }
                                }
                            }
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Saving writes mount-links.json and settings.json through the app's "
                          + "own save path. Plex's database, its journals, and your media files "
                          + "are never written to."
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                }
            }

            // ─────────── footer navigation ───────────
            RowLayout {
                Layout.fillWidth: true
                visible: root.step >= 1
                spacing: 10

                GlowButton {
                    text: root.step <= 1 ? "Back to start" : "Back"
                    kind: "ghost"
                    onClicked: root.back()
                }

                Item { Layout.fillWidth: true }

                Text {
                    visible: !root.canAdvance && root.step < 5
                    text: root.step === 3 ? "Choose a configured remote to continue"
                                          : "Fix the folder path to continue"
                    color: T.warning
                    font.pixelSize: T.fsMicro
                }

                GlowButton {
                    text: "Skip setup"
                    kind: "ghost"
                    onClicked: root.requestDone ? root.requestDone() : null
                    ToolTip.visible: hovered
                    ToolTip.text: "Open the dashboard without changing anything"
                }

                GlowButton {
                    visible: root.step < 5
                    text: "Continue"
                    kind: "primary"
                    enabled: root.canAdvance
                    onClicked: root.next()
                }

                GlowButton {
                    visible: root.step === 5
                    text: "Finish"
                    kind: "primary"
                    onClicked: root.finishAndSave()
                }
            }
        }
    }

    // Native folder picker. Declared inside the wizard so it needs no parent
    // window plumbing; on close it hands the path straight to the field.
    FolderDialog {
        id: folderDialog
        title: "Choose the mount folder"
        onAccepted: {
            var p = String(selectedFolder)
            // file:///M:/PlexMedia -> M:/PlexMedia
            if (p.indexOf("file:///") === 0) p = p.substring(8)
            root.fTarget = p.replace(/\//g, "\\")
        }
    }
}
