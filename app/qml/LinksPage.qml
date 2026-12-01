import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

Page {
    id: root
    objectName: "linksPage"

    property string statusJson: "{}"
    property string busyJson: "{}"
    property string mountLinksJson: "[]"
    property string sourcesJson: "[]"

    readonly property var st: {
        var d = {}
        try { d = JSON.parse(statusJson) } catch (e) {}
        return d
    }

    // ── the active link and the folder Plex actually scans ────────────
    // Named here so the page can say "Mount folder" in one place instead of
    // making the user infer it from a remote→target string.
    readonly property string activeName: String(root.reg.active || "")
    function activeLink() {
        for (var i = 0; i < root.reg.links.length; i++)
            if (String((root.reg.links[i] || {}).name || "") === root.activeName)
                return root.reg.links[i]
        return null
    }
    readonly property string mountFolder: {
        var l = root.activeLink()
        return l ? String(l.target || "") : ""
    }
    readonly property bool mountHealthy: (root.st.mount || {}).healthy === true

    // Running rclone mounts that match NO registry link — the genuinely useful
    // part of the old LIVE MOUNTS card (e.g. a mount left from a registry edit).
    readonly property var unlistedMounts: {
        var out = []
        for (var i = 0; i < root.mounts.length; i++) {
            var m = root.mounts[i] || {}
            if (root.regNameFor(m.remote, m.target) === "") out.push(m)
        }
        return out
    }
    readonly property bool showInspector: root.mounts.length > 0

    // Whether the running mount's pairing matches what the registry says
    // should be mounted — a mismatch is why a link can be ACTIVE but not live.
    function isLive(lName, lRemote, lTarget) {
        return root.liveFor(lRemote, lTarget) !== null
    }
    readonly property var busy: {
        var d = {}
        try { d = JSON.parse(busyJson) } catch (e) {}
        return d
    }

    // ── mount-link registry {active, links:[{name,remote,target}]} ────
    readonly property var parsedReg: {
        var d = {}
        try { d = JSON.parse(mountLinksJson) } catch (e) {}
        if (!d || typeof d !== "object" || !Array.isArray(d.links)) d = { active: "", links: [] }
        return d
    }
    readonly property var reg: root.parsedReg
    readonly property int linkCount: root.reg.links.length

    // ── LIVE mounts — ground truth from running rclone processes ──────
    // statusJson.mounts = [{pid, remote, target}] parsed off real command
    // lines; independent of this registry (an old mount still shows here).
    readonly property var mounts: Array.isArray(root.st.mounts) ? root.st.mounts : []

    function normPath(p) {
        return String(p || "").replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase()
    }

    function sameMount(aRemote, aTarget, bRemote, bTarget) {
        return String(aRemote || "").toLowerCase() === String(bRemote || "").toLowerCase()
               && root.normPath(aTarget) === root.normPath(bTarget)
    }

    // The live mount (or null) matching a registry entry's remote+target.
    function liveFor(remote, target) {
        for (var i = 0; i < root.mounts.length; i++) {
            var m = root.mounts[i] || {}
            if (root.sameMount(remote, target, m.remote, m.target)) return m
        }
        return null
    }

    // Registry link name mounted right now at a live mount's pairing ("" = none).
    function regNameFor(lRemote, lTarget) {
        for (var i = 0; i < root.reg.links.length; i++) {
            var l = root.reg.links[i] || {}
            if (root.sameMount(l.remote, l.target, lRemote, lTarget))
                return String(l.name || "")
        }
        return ""
    }

    function isActive(name) { return String(root.reg.active || "") === String(name || "") }

    // ── remote SOURCES — the rclone remotes configured in rclone.conf ─
    // {name, type?, url?} — non-secret details only (whitelist backend-side).
    readonly property var sources: {
        var d = []
        try { d = JSON.parse(sourcesJson) } catch (e) {}
        return Array.isArray(d) ? d : []
    }

    // True when any LIVE mount serves this source remote right now.
    function sourceMounted(sName) {
        var want = (String(sName || "") + ":").toLowerCase()
        for (var i = 0; i < root.mounts.length; i++)
            if (String((root.mounts[i] || {}).remote || "").toLowerCase() === want)
                return true
        return false
    }

    // Open the add-link dialog with this remote pre-filled (user adds the
    // local folder and saves — nothing is written without that step).
    function openMlDialogFor(remote) {
        root.openMlDialog(null)
        mlRemoteField.text = String(remote || "")
    }

    // ── dialog plumbing ──────────────────────────────────────────────
    function openMlDialog(entry) {
        var known = !!entry && String(entry.name || "") !== ""
        mlDialog.editIndex = known ? root.indexOf(entry.name) : -1
        mlNameField.text = known ? String(entry.name || "") : ""
        mlRemoteField.text = known ? String(entry.remote || "") : ""
        mlTargetField.text = known ? String(entry.target || "") : ""
        mlDialog.open()
    }

    function closeMlDialog() {
        mlDialog.close()
    }

    // Test hook: fill the form programmatically, exactly like a user would.
    function fillMlDraft(name, remote, target) {
        mlNameField.text = String(name || "")
        mlRemoteField.text = String(remote || "")
        mlTargetField.text = String(target || "")
    }

    function submitMlDialog() {
        mlDialog.submit()
    }

    function indexOf(name) {
        for (var i = 0; i < root.reg.links.length; i++)
            if (String(root.reg.links[i].name || "") === String(name || ""))
                return i
        return -1
    }

    function removeLink(name) {
        // The ACTIVE link cannot be removed from here — switch first. That
        // keeps "which pairing is mounted" and "which row is active" in sync.
        if (root.isActive(name)) return
        var entries = []
        for (var i = 0; i < root.reg.links.length; i++)
            if (String(root.reg.links[i].name || "") !== String(name || ""))
                entries.push(root.reg.links[i])
        backend.saveMountLinks(JSON.stringify(
                                   { active: root.reg.active, links: entries }))
    }

    background: null
    padding: 14

    // Sources can change (rclone config edits outside the app) — refresh
    // each time the user opens this page.
    // Fetched on a worker thread (rclone config show can take seconds). A reply
    // only applies if nothing else replaced sourcesJson meanwhile.
    property int sourcesTok: 0
    property string sourcesBase: ""
    onVisibleChanged: if (visible) {
        sourcesTok += 1
        sourcesBase = sourcesJson
        backend.requestAsync("sources", String(sourcesTok), "")
    }
    Connections {
        target: backend
        function onAsyncResult(kind, token, data) {
            if (kind === "sources") {
                if (token === String(root.sourcesTok) && root.sourcesJson === root.sourcesBase)
                    root.sourcesJson = data
            } else if (kind === "remotes") {
                if (token !== String(mlDialog.remotesTok)) return
                var r = []
                try { r = JSON.parse(data) } catch (e) {}
                mlDialog.remotes = Array.isArray(r) ? r : []
            } else if (kind === "targetFolder") {
                if (token === String(mlDialog.targetTok)) mlDialog.targetCheckJson = data
            }
        }
    }

    // Tiny square glyph button — same pattern as LibrariesPage's.
    component LinkIconButton: Rectangle {
        id: icBtn
        property string glyph: ""
        property bool danger: false
        signal activated()
        width: 22
        height: 22
        radius: 6
        opacity: enabled ? 1 : 0.3
        color: icbMa.containsMouse
               ? (icBtn.danger ? Qt.alpha(T.danger, 0.28) : T.glassActive)
               : T.glass
        border.color: icbMa.containsMouse ? (icBtn.danger ? T.danger : T.fgMuted)
                                          : T.glassBorderStrong
        border.width: 1
        Behavior on color { ColorAnimation { duration: 110 } }
        Behavior on border.color { ColorAnimation { duration: 110 } }
        Text {
            anchors.centerIn: parent
            text: icBtn.glyph
            color: icBtn.danger && icbMa.containsMouse ? T.danger : T.fgMuted
            font.pixelSize: T.fsCap
            font.bold: true
        }
        MouseArea {
            id: icbMa
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: icBtn.activated()
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 12

        // ── Header ──
        RowLayout {
            Layout.fillWidth: true
            spacing: 12

            Text {
                text: "LINKS"
                color: T.fg
                font.pixelSize: T.fsDisplay
                font.bold: true
                font.letterSpacing: T.lsTitle
            }
            Text {
                text: root.linkCount + " mount link" + (root.linkCount === 1 ? "" : "s")
                      + " · active: " + (root.activeName !== "" ? root.activeName : "—")
                color: T.fgDim
                font.family: T.fontMono
                font.pixelSize: T.fsCap
            }
            Item { Layout.fillWidth: true }

            GlowButton {
                text: "+ Add Link"
                kind: "primary"
                enabled: root.busy.rclone !== true
                onClicked: root.openMlDialog(null)
            }
        }

        // ── Current mount: the one folder Plex scans, named ──────────────
        // This replaces the old separate LIVE MOUNTS card. That card showed the
        // same remote→target string as MOUNT LINKS below, so the page looked
        // like two copies of one list and nothing was labelled "this is the
        // folder Plex reads". One card, one answer.
        Card {
            id: currentCard
            Layout.fillWidth: true
            autoHeight: true
            title: "CURRENT MOUNT"
            accentColor: root.mountHealthy ? T.success : T.warning

            ColumnLayout {
                anchors.left: parent.left
                anchors.right: parent.right
                spacing: 10

                GridLayout {
                    Layout.fillWidth: true
                    columns: 2
                    columnSpacing: 14
                    rowSpacing: 8

                    Text {
                        text: "MOUNT FOLDER"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.mountFolder !== "" ? root.mountFolder : "—"
                        color: T.fg
                        font.family: T.fontMono
                        font.pixelSize: T.fsBody2
                        elide: Text.ElideMiddle
                    }

                    Text {
                        text: "SERVING REMOTE"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    Text {
                        Layout.fillWidth: true
                        text: {
                            var l = root.activeLink()
                            return l ? String(l.remote || "—") : "—"
                        }
                        color: T.fg
                        font.family: T.fontMono
                        font.pixelSize: T.fsBody2
                        elide: Text.ElideMiddle
                    }

                    Text {
                        text: "STATUS"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    RowLayout {
                        spacing: 8
                        StatusPill {
                            label: root.mountHealthy ? "MOUNTED" : "NOT MOUNTED"
                            state: root.mountHealthy ? "ok" : "warn"
                        }
                        Text {
                            Layout.fillWidth: true
                            text: {
                                if (root.mountHealthy) {
                                    var live = root.liveFor(
                                        root.activeLink() ? root.activeLink().remote : "",
                                        root.mountFolder)
                                    return live ? "pid " + String(live.pid || "?") : ""
                                }
                                if (!root.reg.links.length) return "no links defined"
                                if (root.activeName === "") return "no active link"
                                var la = root.activeLink()
                                if (la && root.liveFor(la.remote, la.target) === null
                                        && root.mounts.length > 0)
                                    return "a different pairing is mounted — press Activate to apply this one"
                                if (root.mounts.length === 0) return "rclone is not running"
                                return ""
                            }
                            color: T.fgDim
                            font.family: T.fontMono
                            font.pixelSize: T.fsMicro
                            elide: Text.ElideRight
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Plex libraries scan the mount folder above. Changing a "
                          + "link's folder does NOT move existing libraries — "
                          + "re-point them on the Library page."
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                }
            }
        }

        // ── Mount inspector (collapsed by default) ───────────────────────
        // Ground truth from the running rclone processes. Only interesting when
        // something is mounted that no link describes, so it stays folded away
        // and auto-opens in that case.
        Card {
            id: inspectCard
            Layout.fillWidth: true
            autoHeight: true
            visible: root.showInspector
            title: "RUNNING MOUNTS"
            accentColor: root.unlistedMounts.length > 0 ? T.warning : T.fgDim

            ColumnLayout {
                anchors.left: parent.left
                anchors.right: parent.right
                spacing: 8

                // Only worth shouting about when rclone is serving something no
                // link describes (e.g. left over from an earlier registry edit).
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    visible: root.unlistedMounts.length > 0
                    text: root.unlistedMounts.length + " running mount"
                          + (root.unlistedMounts.length === 1 ? " is" : "s are")
                          + " not described by any link below. That is normal right "
                          + "after editing a link — press Activate to apply it."
                    color: T.warning
                    font.pixelSize: T.fsCap
                }

                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    visible: root.unlistedMounts.length === 0
                    text: "rclone is serving the active link exactly as saved — "
                          + "nothing to reconcile."
                    color: T.fgDim
                    font.pixelSize: T.fsCap
                }

                Repeater {
                    model: root.mounts

                    delegate: Rectangle {
                        id: liveRow
                        objectName: "liveMountRow"
                        required property int index
                        required property var modelData
                        readonly property string lRemote: String((modelData || {}).remote || "")
                        readonly property string lTarget: String((modelData || {}).target || "")
                        readonly property string lPid: String((modelData || {}).pid || "?")
                        readonly property string matchedLink: root.regNameFor(lRemote, lTarget)

                        Layout.fillWidth: true
                        implicitHeight: 40
                        radius: 8
                        color: "#0DFFFFFF"
                        border.color: matchedLink !== "" ? T.glassBorder : T.warningDim
                        border.width: 1

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 12
                            anchors.rightMargin: 12
                            spacing: 10

                            Rectangle {
                                width: 7; height: 7; radius: 3.5
                                color: liveRow.matchedLink !== "" ? T.success : T.warning
                            }
                            Text {
                                Layout.fillWidth: true
                                text: liveRow.lRemote + "  →  " + liveRow.lTarget
                                color: T.fgMuted
                                font.family: T.fontMono
                                font.pixelSize: T.fsCap
                                elide: Text.ElideMiddle
                            }
                            Text {
                                text: "pid " + liveRow.lPid
                                color: T.fgDim
                                font.family: T.fontMono
                                font.pixelSize: T.fsMicro
                            }
                            StatusPill {
                                label: liveRow.matchedLink !== ""
                                       ? "LINK: " + liveRow.matchedLink : "NOT IN REGISTRY"
                                state: liveRow.matchedLink !== "" ? "ok" : "warn"
                            }
                        }
                    }
                }
            }
        }

        // ── Remote sources (every rclone remote configured in rclone.conf) ──
        Card {
            id: srcCard
            Layout.fillWidth: true
            autoHeight: true
            title: "REMOTE SOURCES"
            accentColor: T.purple

            ColumnLayout {
                anchors.left: parent.left
                anchors.right: parent.right
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    Text {
                        Layout.fillWidth: true
                        text: "Every rclone remote on this machine (credentials are "
                              + "never shown). Add your ISP's HTTP or FTP server, then "
                              + "“Use in Link” to pair it with a local folder."
                        color: T.fgDim
                        font.pixelSize: T.fsCap
                        wrapMode: Text.WordWrap
                    }
                    GlowButton {
                        objectName: "addServerButton"
                        text: "+ Add server"
                        kind: "accent"
                        onClicked: addServerDlg.openFor("http")
                    }
                }

                Repeater {
                    model: root.sources
                    objectName: "sourceRepeater"

                    delegate: Rectangle {
                        id: srcRow
                        objectName: "sourceRow"
                        required property int index
                        required property var modelData
                        readonly property string sName: String((modelData || {}).name || "")
                        readonly property string sType: String((modelData || {}).type || "")
                        readonly property string sUrl: String((modelData || {}).url || (modelData || {}).host || "")
                        readonly property bool mounted: root.sourceMounted(sName)

                        Layout.fillWidth: true
                        implicitHeight: 56
                        radius: 10
                        color: srcMa.containsMouse ? T.glassHover : "#0DFFFFFF"
                        border.color: srcMa.containsMouse ? T.glassBorderStrong : T.glassBorder
                        border.width: 1
                        Behavior on color { ColorAnimation { duration: 120 } }
                        Behavior on border.color { ColorAnimation { duration: 120 } }

                        MouseArea {
                            id: srcMa
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 12
                            anchors.topMargin: 8
                            anchors.bottomMargin: 8
                            spacing: 12

                            Rectangle {   // mounted-now dot
                                width: 8
                                height: 8
                                radius: 4
                                color: srcRow.mounted ? T.success : T.fgDim
                            }

                            ColumnLayout {
                                spacing: 2
                                Layout.fillWidth: true
                                Row {
                                    spacing: 8
                                    Text {
                                        text: srcRow.sName
                                        color: T.fg
                                        font.pixelSize: T.fsBody2
                                        font.bold: true
                                    }
                                    Rectangle {
                                        visible: srcRow.sType !== ""
                                        radius: 8
                                        implicitWidth: srcTypeTxt.width + 12
                                        implicitHeight: 17
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: T.glass
                                        border.color: T.glassBorder
                                        Text {
                                            id: srcTypeTxt
                                            anchors.centerIn: parent
                                            text: srcRow.sType
                                            color: T.fgMuted
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsMicro
                                        }
                                    }
                                    Rectangle {
                                        visible: srcRow.mounted
                                        radius: 8
                                        implicitWidth: srcMntTxt.width + 12
                                        implicitHeight: 17
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: Qt.alpha(T.success, 0.14)
                                        border.color: Qt.alpha(T.success, 0.4)
                                        Text {
                                            id: srcMntTxt
                                            anchors.centerIn: parent
                                            text: "MOUNTED"
                                            color: T.success
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsMicro
                                            font.bold: true
                                        }
                                    }
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: srcRow.sUrl !== ""
                                    text: srcRow.sUrl
                                    color: T.fgMuted
                                    font.family: T.fontMono
                                    font.pixelSize: T.fsCap
                                    elide: Text.ElideMiddle
                                    ToolTip.visible: srcMa.containsMouse && srcRow.sUrl !== ""
                                    ToolTip.text: srcRow.sUrl
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: srcRow.sUrl === ""
                                    text: "no endpoint reported for this remote type"
                                    color: T.fgDim
                                    font.pixelSize: T.fsMicro
                                }
                            }

                            GlowButton {
                                text: "Use in Link"
                                kind: "ghost"
                                enabled: root.busy.rclone !== true
                                onClicked: root.openMlDialogFor(srcRow.sName + ":")
                            }
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    objectName: "noSources"
                    visible: root.sources.length === 0
                    text: "No servers yet. Press “+ Add server” to add your "
                          + "ISP's HTTP or FTP server."
                    color: T.fgDim
                    font.pixelSize: T.fsCap
                    wrapMode: Text.WordWrap
                }
            }
        }

        // ── Link rows ──
        Card {
            Layout.fillWidth: true
            Layout.fillHeight: true
            title: "MOUNT LINKS"

            Text {
                anchors.top: parent.top
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.margins: 14
                visible: root.linkCount > 0
                text: "Each link pairs a serving remote with a mount folder. "
                      + "ACTIVATE remounts rclone onto that pairing; your Plex "
                      + "libraries keep scanning whatever folder they already use, "
                      + "so the folder you pick here should be the one they scan."
                color: T.fgDim
                font.pixelSize: T.fsCap
                wrapMode: Text.WordWrap
            }

            ColumnLayout {
                anchors.fill: parent
                anchors.topMargin: 44
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                anchors.bottomMargin: 10
                spacing: 8

                Repeater {
                    model: root.reg.links

                    delegate: Rectangle {
                        id: mlRow
                        required property int index
                        required property var modelData
                        readonly property string mName: String(modelData.name || "")
                        readonly property string mRemote: String(modelData.remote || "")
                        readonly property string mTarget: String(modelData.target || "")
                        readonly property bool active: root.isActive(mName)
                        // LIVE-verified: a real rclone process serves this exact
                        // pairing right now (not just "this is the saved active")
                        readonly property var liveMount: root.liveFor(mRemote, mTarget)
                        readonly property bool mountedNow: liveMount !== null

                        Layout.fillWidth: true
                        implicitHeight: 64
                        radius: 10
                        color: mlMa.containsMouse ? T.glassHover : "#0DFFFFFF"
                        border.color: mlRow.active
                                      ? Qt.alpha(T.accent, 0.5)
                                      : (mlMa.containsMouse ? T.glassBorderStrong : T.glassBorder)
                        border.width: 1
                        Behavior on color { ColorAnimation { duration: 120 } }
                        Behavior on border.color { ColorAnimation { duration: 120 } }

                        MouseArea {
                            id: mlMa
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.openMlDialog(mlRow.modelData)
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 12
                            anchors.topMargin: 8
                            anchors.bottomMargin: 8
                            spacing: 12

                            Text {
                                text: mlRow.active ? "◉" : "○"
                                color: mlRow.active ? T.accent : T.fgDim
                                font.pixelSize: 20
                            }

                            ColumnLayout {
                                spacing: 2
                                Layout.fillWidth: true
                                Row {
                                    spacing: 8
                                    Text {
                                        text: mlRow.mName
                                        color: T.fg
                                        font.pixelSize: T.fsBody2
                                        font.bold: true
                                    }
                                    Rectangle {
                                        visible: mlRow.active
                                        radius: 8
                                        implicitWidth: activeTxt.width + 14
                                        implicitHeight: 18
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: Qt.alpha(T.accent, 0.14)
                                        border.color: Qt.alpha(T.accent, 0.45)
                                        Text {
                                            id: activeTxt
                                            anchors.centerIn: parent
                                            text: "ACTIVE"
                                            color: T.accent
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsMicro
                                            font.bold: true
                                        }
                                    }
                                    Rectangle {
                                        visible: mlRow.mountedNow
                                        radius: 8
                                        implicitWidth: mountedTxt.width + 14
                                        implicitHeight: 18
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: Qt.alpha(T.success, 0.14)
                                        border.color: Qt.alpha(T.success, 0.4)
                                        Text {
                                            id: mountedTxt
                                            anchors.centerIn: parent
                                            text: "MOUNTED NOW · pid " + String((mlRow.liveMount || {}).pid || "?")
                                            color: T.success
                                            font.family: T.fontMono
                                            font.pixelSize: T.fsMicro
                                            font.bold: true
                                        }
                                    }
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: mlRow.mRemote + "  →  " + mlRow.mTarget
                                    color: T.fgMuted
                                    font.family: T.fontMono
                                    font.pixelSize: T.fsCap
                                    elide: Text.ElideMiddle
                                    ToolTip.visible: mlMa.containsMouse
                                    ToolTip.text: mlRow.mRemote + "  →  " + mlRow.mTarget
                                }
                            }

                            Item { Layout.fillWidth: false }

                            GlowButton {
                                text: "Activate"
                                kind: mlRow.active ? "ghost" : "accent"
                                showBusy: root.busy.rclone === true
                                enabled: root.busy.rclone !== true
                                onClicked: backend.activateMountLink(mlRow.mName)
                            }

                            Row {
                                spacing: 4
                                LinkIconButton {
                                    glyph: "✎"
                                    enabled: root.busy.rclone !== true
                                    onActivated: root.openMlDialog(mlRow.modelData)
                                }
                                LinkIconButton {
                                    glyph: "✕"
                                    danger: true
                                    enabled: !mlRow.active && root.busy.rclone !== true
                                             && root.linkCount > 1
                                    ToolTip.visible: !enabled && mlMa.containsMouse
                                    ToolTip.text: mlRow.active
                                                  ? "Activate another link first"
                                                  : "At least one link must remain"
                                    onActivated: root.removeLink(mlRow.mName)
                                }
                            }
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    visible: root.linkCount === 0
                    text: "No mount links defined. Add one to pair a remote with a local folder."
                    color: T.fgDim
                    font.pixelSize: T.fsCap
                    wrapMode: Text.WordWrap
                }

                Item { Layout.fillHeight: true }

                Text {
                    Layout.fillWidth: true
                    text: "Saving edits updates the registry only — press ACTIVATE "
                          + "to apply them to the live mount. Boot-time mounting "
                          + "(start-rclone-mount.ps1) mounts this same active link."
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    wrapMode: Text.WordWrap
                }
            }
        }
    }

    // ── add / edit mount link ────────────────────────────────────────
    Popup {
        id: mlDialog
        objectName: "mountLinkDialog"

        parent: Overlay.overlay
        anchors.centerIn: parent
        width: 500
        modal: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: 0

        property int editIndex: -1
        readonly property bool editing: editIndex >= 0 && editIndex < root.linkCount
        property var remotes: []

        // Remote chips refresh on every open (a remote added later now shows)
        // and are fetched off the GUI thread.
        property int remotesTok: 0
        property int targetTok: 0
        onAboutToShow: {
            remotesTok += 1
            backend.requestAsync("remotes", String(remotesTok), "")
            targetCheckJson = "{}"          // never show the previous target's warning
            recheckNow()
        }

        readonly property string nameVal: mlNameField.text.trim()
        readonly property string remoteVal: mlRemoteField.text.trim()
        readonly property string targetVal: mlTargetField.text.trim()

        // mirrors app/links.py validation exactly
        readonly property bool nameOk: /^[A-Za-z0-9_\- ]{1,40}$/.test(nameVal)
        readonly property bool nameFree: {
            for (var i = 0; i < root.reg.links.length; i++) {
                if (i === editIndex) continue
                if (String((root.reg.links[i] || {}).name || "").toLowerCase()
                        === nameVal.toLowerCase()) return false
            }
            return true
        }
        readonly property bool remoteOk:
            /^[A-Za-z0-9_\- .]+:(?:\/[^*?"<>|]*)?$/.test(remoteVal)
        readonly property bool targetOk:
            /^(?:[A-Za-z]:[\\\/].+|\\\\.+)$/.test(targetVal)
        // mirrors app/links.py: validate_entry() target ≠ app-folder check
        readonly property bool targetNotApp:
            root.normPath(mlTargetField.text.trim()) !== root.normPath(backend.appFolder())

        // The destructive-folder guard, via the same backend slot the wizard
        // uses (single source of truth for "is this folder safe to mount on").
        // Advisory only — it warns, it does not block, because mounting over a
        // folder is sometimes exactly what the user wants.
        property string targetCheckJson: "{}"
        readonly property var targetCheck: {
            var d = {}
            try { d = JSON.parse(targetCheckJson) } catch (e) {}
            return (d && typeof d === "object") ? d : {}
        }
        readonly property bool targetInUse:
            targetCheck.exists === true
            && targetCheck.empty === false
            && targetCheck.is_mount !== true
        // Debounced: typing a path no longer hits the disk on every keystroke.
        function recheckTarget() { mlTargetTimer.restart() }
        function recheckNow() {
            var t = mlTargetField.text.trim()
            targetTok += 1
            if (t === "") { targetCheckJson = "{}"; return }
            backend.requestAsync("targetFolder", String(targetTok), t)
        }
        Timer { id: mlTargetTimer; interval: 250; onTriggered: mlDialog.recheckNow() }

        readonly property bool canSave: nameOk && nameFree && remoteOk && targetOk && targetNotApp

        // friendly live summary for the hint row / READY pill
        readonly property string firstProblem: {
            if (nameVal === "" || remoteVal === "" || targetVal === "") return "fill all fields"
            if (!nameOk) return "name: letters/digits/space/_/-"
            if (!nameFree) return "duplicate link name"
            if (!remoteOk) return "remote must look like 'name:'"
            if (!targetOk) return "target must be an absolute path"
            if (!targetNotApp) return "target can't be the app folder"
            return ""
        }

        function submit() {
            if (!canSave) return
            if (root.busy.rclone === true) return
            var entry = { name: nameVal, remote: remoteVal, target: targetVal }
            var entries = []
            for (var i = 0; i < root.reg.links.length; i++) {
                if (i === editIndex) entries.push(entry)
                else entries.push(root.reg.links[i])
            }
            if (!editing) entries.push(entry)
            // Renaming the ACTIVE link must carry the new name, or save_registry
            // rejects it ("Active link 'old' is not in the list").
            var act = root.reg.active
            if (editing && root.reg.links[editIndex]
                    && root.reg.links[editIndex].name === act)
                act = nameVal
            backend.saveMountLinks(JSON.stringify({ active: act, links: entries }))
            close()
        }

        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 160 }
            NumberAnimation { property: "scale"; from: 0.96; to: 1.0; duration: 200; easing.type: Easing.OutCubic }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; to: 0; duration: 120 }
            NumberAnimation { property: "scale"; to: 0.97; duration: 130; easing.type: Easing.InCubic }
        }

        // scrim: dim the backdrop so the dialog pops (flat, crash-safe)
        Overlay.modal: Rectangle {
            color: "#99070b14"
            Behavior on opacity { NumberAnimation { duration: 150 } }
        }

        background: Rectangle {
            radius: 18
            color: T.bgDialog
            border.color: T.glassBorderStrong
            border.width: 1
            // NOTE (2026-08-28): MultiEffect drop-shadow crash policy — keep
            // this surface FLAT. No layer.enabled / MultiEffect on purpose.
            // top accent hairline
            Rectangle {
                anchors.top: parent.top; anchors.left: parent.left; anchors.right: parent.right
                height: 2
                radius: 2
                gradient: Gradient {
                    GradientStop { position: 0.0; color: T.accent }
                    GradientStop { position: 1.0; color: T.purple }
                }
            }
        }

        contentItem: ColumnLayout {
            id: mlPanel
            objectName: "mountLinkPanel"
            // mirrored for the offscreen test harness (Popup itself is not
            // part of the visual item tree)
            readonly property bool dlgEditing: mlDialog.editing
            readonly property bool dlgCanSave: mlDialog.canSave
            readonly property string dlgRemote: mlDialog.remoteVal

            spacing: 12
            Layout.leftMargin: 20
            Layout.rightMargin: 20
            Layout.topMargin: 18
            Layout.bottomMargin: 18

            // ── header: icon tile + title + live READY pill ─────────────
            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                Rectangle {
                    width: 38; height: 38; radius: 11
                    color: Qt.alpha(T.accent, 0.14)
                    border.color: Qt.alpha(T.accent, 0.4)
                    border.width: 1
                    Text {
                        anchors.centerIn: parent
                        text: mlDialog.editing ? "✎" : "＋"
                        color: T.accent
                        font.pixelSize: T.fsBody
                        font.bold: true
                    }
                }

                ColumnLayout {
                    spacing: 1
                    Layout.fillWidth: true
                    Text {
                        text: mlDialog.editing ? "EDIT MOUNT LINK" : "ADD MOUNT LINK"
                        color: T.fg
                        font.pixelSize: T.fsBody2
                        font.bold: true
                        font.letterSpacing: T.lsTitle
                    }
                    Text {
                        text: "Pair an rclone remote with a local folder"
                        color: T.fgDim
                        font.pixelSize: T.fsCap
                    }
                }

                Rectangle {
                    radius: 12
                    implicitWidth: readyPillTxt.width + 20
                    implicitHeight: 22
                    visible: mlDialog.canSave
                    color: Qt.alpha(T.success, 0.12)
                    border.color: Qt.alpha(T.success, 0.4)
                    Text {
                        id: readyPillTxt
                        anchors.centerIn: parent
                        text: "✓ READY"
                        color: T.success
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        font.bold: true
                    }
                }
            }

            // ── live validity checklist ─────────────────────────────────
            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                visible: mlDialog.nameVal !== "" || mlDialog.remoteVal !== ""
                          || mlDialog.targetVal !== ""

                Rectangle {
                    id: nameChk
                    property bool r: mlDialog.nameOk && mlDialog.nameFree
                    radius: 10
                    implicitWidth: nameChkTxt.width + 18
                    implicitHeight: 20
                    color: nameChk.r ? Qt.alpha(T.success, 0.10) : "transparent"
                    border.color: nameChk.r ? Qt.alpha(T.success, 0.35) : T.glassBorder
                    border.width: 1
                    Text {
                        id: nameChkTxt
                        anchors.centerIn: parent
                        text: (nameChk.r ? "✓ " : "○ ") + "NAME"
                        color: nameChk.r ? T.success : T.fgDim
                        font.family: T.fontMono
                        font.pixelSize: T.fsMicro
                    }
                }
                Rectangle {
                    id: remoteChk
                    property bool r: mlDialog.remoteOk
                    radius: 10
                    implicitWidth: remoteChkTxt.width + 18
                    implicitHeight: 20
                    color: remoteChk.r ? Qt.alpha(T.success, 0.10) : "transparent"
                    border.color: remoteChk.r ? Qt.alpha(T.success, 0.35) : T.glassBorder
                    border.width: 1
                    Text {
                        id: remoteChkTxt
                        anchors.centerIn: parent
                        text: (remoteChk.r ? "✓ " : "○ ") + "REMOTE"
                        color: remoteChk.r ? T.success : T.fgDim
                        font.family: T.fontMono
                        font.pixelSize: T.fsMicro
                    }
                }
                Rectangle {
                    id: targetChk
                    property bool r: mlDialog.targetOk && mlDialog.targetNotApp
                    radius: 10
                    implicitWidth: targetChkTxt.width + 18
                    implicitHeight: 20
                    color: targetChk.r ? Qt.alpha(T.success, 0.10) : "transparent"
                    border.color: targetChk.r ? Qt.alpha(T.success, 0.35) : T.glassBorder
                    border.width: 1
                    Text {
                        id: targetChkTxt
                        anchors.centerIn: parent
                        text: (targetChk.r ? "✓ " : "○ ") + "TARGET"
                        color: targetChk.r ? T.success : T.fgDim
                        font.family: T.fontMono
                        font.pixelSize: T.fsMicro
                    }
                }
                Item { Layout.fillWidth: true }
            }

            // NAME —───────────────
            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                Rectangle {
                    width: 30; height: 30; radius: 8
                    color: T.glass
                    border.color: T.glassBorder
                    Text {
                        anchors.centerIn: parent
                        text: "N"
                        color: mlDialog.nameOk ? T.accent : T.fgDim
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        font.bold: true
                    }
                }

                ColumnLayout {
                    spacing: 4
                    Layout.fillWidth: true
                    Text {
                        text: "LINK NAME"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    TextField {
                        id: mlNameField
                        Layout.fillWidth: true
                        placeholderText: "e.g. main or tvbox"
                        placeholderTextColor: T.fgDim
                        maximumLength: 40
                        selectByMouse: true
                        font.pixelSize: T.fsBody2
                        color: T.fg
                        leftPadding: 12
                        rightPadding: 12
                        topPadding: 9
                        bottomPadding: 9
                        background: Rectangle {
                            radius: T.radiusCtl
                            color: mlNameField.activeFocus ? "#1EFFFFFF" : "#14FFFFFF"
                            border.color: mlNameField.activeFocus
                                          ? T.accent
                                          : ((mlDialog.nameVal !== "" && !mlDialog.nameOk)
                                             ? T.danger
                                             : T.glassBorderStrong)
                            border.width: mlNameField.activeFocus ? 1.6 : 1
                            Behavior on color { ColorAnimation { duration: 130 } }
                            Behavior on border.color { ColorAnimation { duration: 130 } }
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.nameVal !== "" && !mlDialog.nameOk
                        text: "1–40 letters, digits, space, _ or -"
                        color: T.danger
                        font.pixelSize: T.fsMicro
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.nameOk && !mlDialog.nameFree
                        text: "A link with this name already exists"
                        color: T.warning
                        font.pixelSize: T.fsMicro
                    }
                }
            }

            // REMOTE —─────────────
            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                Rectangle {
                    width: 30; height: 30; radius: 8
                    color: T.glass
                    border.color: T.glassBorder
                    Text {
                        anchors.centerIn: parent
                        text: "↗"
                        color: mlDialog.remoteOk ? T.accent : T.fgDim
                        font.pixelSize: T.fsBody
                        font.bold: true
                    }
                }

                ColumnLayout {
                    spacing: 4
                    Layout.fillWidth: true
                    Text {
                        text: "RCLONE REMOTE"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    TextField {
                        id: mlRemoteField
                        Layout.fillWidth: true
                        placeholderText: "name: or name:/sub/path   e.g. DhakaFlixAll:"
                        placeholderTextColor: T.fgDim
                        maximumLength: 260
                        selectByMouse: true
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        color: T.fg
                        leftPadding: 12
                        rightPadding: 12
                        topPadding: 9
                        bottomPadding: 9
                        background: Rectangle {
                            radius: T.radiusCtl
                            color: mlRemoteField.activeFocus ? "#1EFFFFFF" : "#14FFFFFF"
                            border.color: mlRemoteField.activeFocus
                                          ? T.accent
                                          : ((mlDialog.remoteVal !== "" && !mlDialog.remoteOk)
                                             ? T.danger
                                             : T.glassBorderStrong)
                            border.width: mlRemoteField.activeFocus ? 1.6 : 1
                            Behavior on color { ColorAnimation { duration: 130 } }
                            Behavior on border.color { ColorAnimation { duration: 130 } }
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.remoteVal !== "" && !mlDialog.remoteOk
                        text: "Use rclone remote syntax: name: or name:/sub/path (no wildcards)"
                        color: T.danger
                        font.pixelSize: T.fsMicro
                        wrapMode: Text.WordWrap
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 6
                        visible: mlDialog.remotes.length > 0

                        Repeater {
                            model: mlDialog.remotes

                            Rectangle {
                                required property int index
                                required property var modelData
                                property bool sel: mlRemoteField.text === (modelData + ":")
                                width: chipTxt.implicitWidth + (mountedDot.visible ? 22 : 18)
                                height: 26
                                radius: 13
                                color: chipMa.containsMouse ? T.glassHover
                                      : (sel ? Qt.alpha(T.accent, 0.16) : T.glass)
                                border.color: sel ? Qt.alpha(T.accent, 0.55)
                                                  : T.glassBorder
                                border.width: 1
                                Behavior on color { ColorAnimation { duration: 110 } }
                                Behavior on border.color { ColorAnimation { duration: 110 } }

                                Rectangle {
                                    id: mountedDot
                                    width: 6; height: 6; radius: 3
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.left: parent.left; anchors.leftMargin: 9
                                    visible: root.sourceMounted(modelData)
                                    color: T.success
                                }

                                Text {
                                    id: chipTxt
                                    anchors.centerIn: parent
                                    text: modelData + ":"
                                    color: sel ? T.fg : T.fgDim
                                    font.family: T.fontMono
                                    font.pixelSize: T.fsMicro
                                }
                                MouseArea {
                                    id: chipMa
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: mlRemoteField.text = modelData + ":"
                                }
                            }
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.remotes.length === 0
                        text: "No configured remotes detected — type one manually "
                              + "(check `rclone listremotes`). Credentials stay in "
                              + "rclone.conf; this app never reads them."
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        wrapMode: Text.WordWrap
                    }
                }
            }

            // TARGET —─────────────
            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                Rectangle {
                    width: 30; height: 30; radius: 8
                    color: T.glass
                    border.color: T.glassBorder
                    Text {
                        anchors.centerIn: parent
                        text: "▣"
                        color: mlDialog.targetOk ? T.accent : T.fgDim
                        font.pixelSize: T.fsBody
                        font.bold: true
                    }
                }

                ColumnLayout {
                    spacing: 4
                    Layout.fillWidth: true
                    Text {
                        text: "MOUNT FOLDER"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    TextField {
                        id: mlTargetField
                        Layout.fillWidth: true
                        placeholderText: "e.g. M:\\PLEX\\media-mount"
                        placeholderTextColor: T.fgDim
                        maximumLength: 260
                        selectByMouse: true
                        onTextEdited: mlDialog.recheckTarget()
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        color: T.fg
                        leftPadding: 12
                        rightPadding: 12
                        topPadding: 9
                        bottomPadding: 9
                        background: Rectangle {
                            radius: T.radiusCtl
                            color: mlTargetField.activeFocus ? "#1EFFFFFF" : "#14FFFFFF"
                            border.color: mlTargetField.activeFocus
                                          ? T.accent
                                          : ((mlDialog.targetVal !== "" && !mlDialog.targetOk)
                                             ? T.danger
                                             : T.glassBorderStrong)
                            border.width: mlTargetField.activeFocus ? 1.6 : 1
                            Behavior on color { ColorAnimation { duration: 130 } }
                            Behavior on border.color { ColorAnimation { duration: 130 } }
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.targetVal !== "" && !mlDialog.targetOk
                        text: "Enter an absolute folder path (drive or \\\\server share)"
                        color: T.danger
                        font.pixelSize: T.fsMicro
                        wrapMode: Text.WordWrap
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.targetNotApp && mlDialog.targetVal !== ""
                        text: "Must not be the app folder itself"
                        color: T.danger
                        font.pixelSize: T.fsMicro
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        GlowButton {
                            text: "Browse…"
                            kind: "ghost"
                            onClicked: mlFolderDialog.open()
                        }
                        Text {
                            Layout.fillWidth: true
                            text: "The folder is created if missing. Nothing on disk is "
                                  + "ever deleted by switching links."
                            color: T.fgDim
                            font.pixelSize: T.fsMicro
                            wrapMode: Text.WordWrap
                        }
                    }

                    // Non-empty, non-mount folder = the destructive case. The
                    // boot script renames such a folder aside to mount over it,
                    // so this must warn instead of silently proceeding.
                    Rectangle {
                        Layout.fillWidth: true
                        visible: mlDialog.targetInUse
                        implicitHeight: warnRow.implicitHeight + 16
                        radius: 8
                        color: Qt.alpha(T.warning, 0.10)
                        border.color: Qt.alpha(T.warning, 0.45)
                        border.width: 1

                        RowLayout {
                            id: warnRow
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 8
                            Text {
                                text: "⚠"
                                color: T.warning
                                font.pixelSize: T.fsBody2
                            }
                            Text {
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                                text: "This folder already contains files. rclone mounts "
                                      + "OVER it, so those files would be hidden while the "
                                      + "mount is up. Choose an empty folder unless that is "
                                      + "what you want."
                                color: T.warning
                                font.pixelSize: T.fsMicro
                            }
                        }
                    }
                }
            }

            // ── footer ─────────────
            Rectangle {
                Layout.fillWidth: true
                Layout.topMargin: 2
                height: 52
                radius: 12
                color: "#0AFFFFFF"
                border.color: T.glassBorder
                border.width: 1

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    spacing: 10

                    Text {
                        Layout.fillWidth: true
                        visible: !mlDialog.canSave
                                 && (mlDialog.nameVal !== "" || mlDialog.remoteVal !== ""
                                     || mlDialog.targetVal !== "")
                        text: mlDialog.firstProblem
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        wrapMode: Text.WordWrap
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: mlDialog.canSave
                        text: "Registry updated — press ACTIVATE to apply"
                        color: T.fgDim
                        font.pixelSize: T.fsMicro
                        wrapMode: Text.WordWrap
                    }
                    Item { Layout.fillWidth: true }

                    GlowButton {
                        text: "Cancel"
                        kind: "ghost"
                        onClicked: mlDialog.close()
                    }
                    GlowButton {
                        text: mlDialog.editing ? "Save Changes" : "Add Link"
                        kind: "primary"
                        enabled: mlDialog.canSave && root.busy.rclone !== true
                        onClicked: mlDialog.submit()
                    }
                }
            }
        }
    }

    // Add an HTTP/FTP server as an rclone remote, then offer to link it.
    function openAddServer(kind) { addServerDlg.openFor(kind) }
    function addServerFill(o) { addServerDlg.fill(o) }          // test hooks
    function addServerSubmit() { addServerDlg.submit() }
    AddServerDialog {
        id: addServerDlg
        onServerAdded: function (remote) {
            root.sourcesTok += 1
            root.sourcesBase = root.sourcesJson
            backend.requestAsync("sources", String(root.sourcesTok), "")
            root.openMlDialogFor(remote)
        }
    }

    // Native folder picker for the mount folder. Declared on the page (not the
    // popup) so it needs no parent-window plumbing; on close it writes straight
    // into the dialog's target field.
    FolderDialog {
        id: mlFolderDialog
        title: "Choose the mount folder"
        onAccepted: {
            var p = String(selectedFolder)
            if (p.indexOf("file:///") === 0) p = p.substring(8)   // file:///M:/x -> M:/x
            mlTargetField.text = p.replace(/\//g, "\\")
            mlDialog.recheckTarget()
        }
    }
}
