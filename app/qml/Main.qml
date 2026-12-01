import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

ApplicationWindow {
    id: app
    title: "LANflix"
    width: 1280
    height: 820
    minimumWidth: 1020
    minimumHeight: 700
    visible: true
    color: T.bg

    font.family: T.fontUI

    // ── shared state (fed by Python signals) ──────────────────────────
    property string statusJson: "{}"
    property string historyJson: "{}"
    property string logsJson: "{}"
    property string eventLogText: ""
    property string busyJson: "{}"
    property string versionsJson: "{}"
    property string linksJson: "[]"
    property string mountLinksJson: "[]"
    property var settingsMap: ({})
    property int currentPage: 0

    // ── first-run wizard (release-plan §5) ───────────────────────────
    // The wizard owns its own probe fetch and step state (SetupPage.qml), so
    // only the door choice and the open/closed flags live here.
    property bool showingSetup: false
    property string setupMode: ""        // "" = welcome · "started" · "existing"

    // ── dev mode (hidden gesture: 5 clicks on the version text) ──────
    property bool devMode: false
    property int _versionTaps: 0
    // The 5-click must be QUICK to avoid accidental triggering; a slow click
    // train on the tiny version label is not a deliberate gesture. The window
    // resets 2 s after the last tap.
    Timer {
        id: tapReset
        interval: 2000
        onTriggered: app._versionTaps = 0
    }
    function versionTap() {
        app._versionTaps += 1
        tapReset.restart()
        if (app._versionTaps >= 5) {
            app._versionTaps = 0
            tapReset.stop()
            app.devMode = backend.toggleDevMode()
            if (app.devMode) toastHost.show(0, "Dev mode",
                "Enabled — tap the version again to turn off")
        }
    }

    readonly property var parsedStatus: {
        var d = {}
        try { d = JSON.parse(statusJson) } catch (e) {}
        return d
    }
    readonly property var parsedBusy: {
        var d = {}
        try { d = JSON.parse(busyJson) } catch (e) {}
        return d
    }
    function goto(pageIndex) {
        currentPage = pageIndex
    }

    // ── first-run setup flow ──
    function openSetup() {               // later re-entry to the setup screen
        showingSetup = true
    }
    function beginSetup(mode) {          // a door was chosen on the welcome view
        setupMode = mode                 // the wizard fetches its own probe
    }
    function completeSetup() {           // "Skip setup" / "Finish"
        backend.completeSetup()          // → setupComplete → showingSetup = false
    }

    Component.onCompleted: {
        // First-run gate before anything else: a fresh install lands on the
        // welcome screen; existing setups (flag set) go straight to dashboard.
        showingSetup = backend.isFirstRun()
        devMode = backend.devModeEnabled()
        settingsMap = backend.getSettings()
        // Pull the one-shot payloads: their signals may have been emitted
        // before this window existed (backend is created before engine.load).
        versionsJson = backend.getVersions()
        statusJson = backend.getStatus()
        historyJson = backend.getHistory()
        linksJson = backend.getLinks()
        mountLinksJson = backend.getMountLinks()
    }

    Connections {
        target: backend
        function onStatusChanged(data)      { app.statusJson = data }
        function onHistoryChanged(data)     { app.historyJson = data }
        function onLogsChanged(data)        { app.logsJson = data }
        function onEventLogChanged(log)     { app.eventLogText = log }
        function onBusyChanged(data)        { app.busyJson = data }
        function onVersionsChanged(data)    { app.versionsJson = data }
        function onLinksChanged(data)       { app.linksJson = data }
        function onMountLinksChanged(data)  { app.mountLinksJson = data }
        function onSettingsChanged(data) {
            try { app.settingsMap = JSON.parse(data) } catch (e) {}
        }
        function onPageRequested(i)         { app.currentPage = i }
        function onSetupComplete() {
            app.showingSetup = false
            app.setupMode = ""
        }
        function onActionStarted(name) {
            toastHost.show(0, "Working…", name.replace(/_/g, " "))
        }
        function onToastRequested(kind, title, msg) {
            toastHost.show(kind, title, msg)
        }
    }

    // ── chrome: vertical gradient + soft ambient glows ────────────────
    Rectangle {
        id: chrome
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: T.bgGradientTop }
            GradientStop { position: 1.0; color: T.bgGradientBottom }
        }

        // Soft accent blob, top-left. No offscreen layer: an enabled layer
        // keeps a per-item render target alive that, on the RHI/Direct3D11
        // path, has been implicated in qwindows.dll stack-overflow crashes on
        // long-running sessions. A flat translucent fill (opacity animated
        // directly on the item) reads identically to the old blurred blob at a
        // fraction of the rendering cost, on any backend.
        //
        // Each blob is two concentric circles: a wide faint one and a tighter
        // brighter core. That gives a soft falloff edge without any blur.
        Item {
            x: -160; y: -140
            width: 560; height: 560
            opacity: 0.85
            SequentialAnimation on opacity {
                loops: Animation.Infinite
                NumberAnimation { to: 0.55; duration: 5200; easing.type: Easing.InOutSine }
                NumberAnimation { to: 0.85; duration: 5200; easing.type: Easing.InOutSine }
            }
            Rectangle {
                anchors.fill: parent
                radius: width / 2
                color: T.accentWash
            }
            Rectangle {
                width: parent.width * 0.62
                height: width
                anchors.centerIn: parent
                radius: width / 2
                color: T.accentSoft
                opacity: 0.7
            }
        }

        // Soft purple blob, bottom-right — same no-layer rationale as above.
        Item {
            x: parent.width - 400; y: parent.height - 440
            width: 600; height: 600
            SequentialAnimation on opacity {
                loops: Animation.Infinite
                NumberAnimation { to: 0.9; duration: 6400; easing.type: Easing.InOutSine }
                NumberAnimation { to: 0.5; duration: 6400; easing.type: Easing.InOutSine }
            }
            Rectangle {
                anchors.fill: parent
                radius: width / 2
                color: T.purpleSoft
                opacity: 0.55
            }
            Rectangle {
                width: parent.width * 0.55
                height: width
                anchors.centerIn: parent
                radius: width / 2
                color: T.purpleSoft
            }
        }

        // Faint grid texture keeps the HUD feel under the glass panels
        Canvas {
            anchors.fill: parent
            opacity: 0.045
            onPaint: {
                var ctx = getContext("2d")
                ctx.strokeStyle = "#ffffff"
                ctx.lineWidth = 1
                for (var gx = 0; gx < width; gx += 44) {
                    ctx.beginPath(); ctx.moveTo(gx + 0.5, 0); ctx.lineTo(gx + 0.5, height); ctx.stroke()
                }
                for (var gy = 0; gy < height; gy += 44) {
                    ctx.beginPath(); ctx.moveTo(0, gy + 0.5); ctx.lineTo(width, gy + 0.5); ctx.stroke()
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ── Header ──
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 58
            color: "#8C131C36"   // translucent — gradient + glows show through

            // Bottom edge: a plain hairline plus a slow accent sweep travelling
            // left→right, which keeps the header feeling alive without any
            // layer effect.
            Rectangle {
                anchors.bottom: parent.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                height: 1
                color: T.borderStrong
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: 180
                height: 1
                radius: 1
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: T.sheenBottom }
                    GradientStop { position: 0.5; color: Qt.alpha(T.accent, 0.75) }
                    GradientStop { position: 1.0; color: T.sheenBottom }
                }
                SequentialAnimation on x {
                    loops: Animation.Infinite
                    NumberAnimation {
                        from: -180
                        to: app.width
                        duration: 9000
                        easing.type: Easing.InOutSine
                    }
                }
                visible: !T.softwareRendering   // offscreen captures stay stable
            }

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 18
                anchors.rightMargin: 16
                spacing: 14

                Text {
                    text: "◈"
                    color: T.accent
                    font.pixelSize: 26
                    SequentialAnimation on opacity {
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.55; duration: 2600; easing.type: Easing.InOutSine }
                        NumberAnimation { to: 1.0;  duration: 2600; easing.type: Easing.InOutSine }
                    }
                }

                ColumnLayout {
                    spacing: 1
                    Text {
                        text: "LANFLIX"
                        color: T.fg
                        font.pixelSize: T.fsDisplay
                        font.bold: true
                        font.letterSpacing: T.lsDisplay
                    }
                    Text {
                        text: "LOCAL ISP PLEX SERVER"
                        color: T.fgDim
                        font.pixelSize: T.fsTiny
                        font.letterSpacing: T.lsTitle
                        font.family: T.fontMono
                    }
                }

                Item { Layout.fillWidth: true }

                StatusPill {
                    label: "RCLONE"
                    state: (app.parsedStatus.rclone || {}).running ? "ok" : "down"
                    detail: (app.parsedStatus.rclone || {}).running
                            ? ((app.parsedStatus.rclone.count || 0) > 1 ? "×" + app.parsedStatus.rclone.count : "") : ""
                }
                StatusPill {
                    label: "MOUNT"
                    state: (app.parsedStatus.mount || {}).healthy === true ? "ok" : "down"
                }
                StatusPill {
                    label: "PLEX"
                    state: (app.parsedStatus.plex || {}).running ? "ok" : "down"
                    detail: (app.parsedStatus.plex || {}).running
                            ? ((app.parsedStatus.plex.reachable) ? "" : "!api") : ""
                }

                Text {
                    id: clockTxt
                    text: ""
                    color: T.fgMuted
                    font.family: T.fontMono
                    font.pixelSize: T.fsBody
                    Timer {
                        interval: 1000
                        running: true
                        repeat: true
                        triggeredOnStart: true
                        onTriggered: clockTxt.text =
                            new Date().toLocaleTimeString(Qt.locale(), "HH:mm:ss")
                    }
                }
            }
        }

        // ── Body ──
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            // Nav rail (hidden while the first-run setup screen is up)
            Rectangle {
                id: navRail
                visible: !app.showingSetup
                Layout.preferredWidth: 92
                Layout.fillHeight: true
                color: "#66131C36"   // translucent — gradient + glows show through

                Rectangle {
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.right: parent.right
                    width: 1
                    color: T.border
                }

                property var navModel: [
                    { glyph: "◉", label: "OVERVIEW" },
                    { glyph: "▤", label: "LIBRARY" },
                    { glyph: "⇄", label: "LINKS" },
                    { glyph: "▥", label: "LOGS" },
                    { glyph: "⚙", label: "SYSTEM" }
                ]

                ColumnLayout {
                    anchors.top: parent.top
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.topMargin: 16
                    spacing: 4

                    Repeater {
                        model: navRail.navModel

                        delegate: Item {
                            id: navItem
                            required property int index
                            required property var modelData
                            readonly property bool selected: app.currentPage === index

                            Layout.fillWidth: true
                            Layout.preferredHeight: 64

                            // Selected tile: accent-washed fill + border. The
                            // fill is a plain colour (not a gradient layer) so
                            // it costs nothing on every repaint.
                            Rectangle {
                                anchors.fill: parent
                                anchors.margins: 5
                                radius: T.radiusCtl
                                color: navItem.selected ? T.accentSoft
                                                        : (navMa.containsMouse ? T.bgHover : "transparent")
                                border.color: navItem.selected
                                              ? Qt.alpha(T.accent, 0.45)
                                              : "transparent"
                                border.width: 1
                                Behavior on color { ColorAnimation { duration: 140 } }
                                Behavior on border.color { ColorAnimation { duration: 140 } }
                            }

                            // Left indicator bar: grows in from the centre so the
                            // selection reads as motion, not a hard swap.
                            Rectangle {
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.left: parent.left
                                anchors.leftMargin: 5
                                width: 3
                                height: navItem.selected ? 34 : 0
                                radius: 1.5
                                color: T.accent
                                Behavior on height { NumberAnimation { duration: 160; easing.type: Easing.OutQuad } }
                            }

                            Column {
                                anchors.centerIn: parent
                                spacing: 4
                                Text {
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    text: navItem.modelData.glyph
                                    color: navItem.selected ? T.accent
                                          : (navMa.containsMouse ? T.fgMuted : T.fgDim)
                                    font.pixelSize: 19
                                    scale: navItem.selected ? 1.06 : 1.0
                                    Behavior on color { ColorAnimation { duration: 140 } }
                                    Behavior on scale { NumberAnimation { duration: 160; easing.type: Easing.OutQuad } }
                                }
                                Text {
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    text: navItem.modelData.label
                                    color: navItem.selected ? T.fg : T.fgDim
                                    font.pixelSize: T.fsTiny
                                    font.bold: true
                                    font.letterSpacing: T.lsMicro
                                    Behavior on color { ColorAnimation { duration: 140 } }
                                }
                            }

                            MouseArea {
                                id: navMa
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: app.goto(navItem.index)
                            }
                        }
                    }
                }

                Column {
                    anchors.bottom: parent.bottom
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottomMargin: 10
                    spacing: 3

                    Row {
                        anchors.horizontalCenter: parent.horizontalCenter
                        spacing: 3
                        Text {
                            text: "made with"
                            color: T.fgDim
                            font.pixelSize: T.fsTiny
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        Text {
                            text: "♥"
                            color: T.danger
                            font.pixelSize: T.fsCap
                            anchors.verticalCenter: parent.verticalCenter
                            SequentialAnimation on scale {
                                loops: Animation.Infinite
                                NumberAnimation { to: 1.35; duration: 700; easing.type: Easing.OutQuad }
                                NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.OutQuad }
                            }
                        }
                    }
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "TANVIR BIN ZAHID"
                        color: T.fgMuted
                        font.pixelSize: T.fsTiny
                        font.bold: true
                        font.letterSpacing: T.lsMicro
                    }
                    // Dev-mode gesture: click the version 5 times. It ships in
                    // the release build on purpose — it only opens an existing
                    // flow (the wizard) and a diagnostics strip, so a real
                    // install can be diagnosed in place.
                    //
                    // The MouseArea is a SIBLING wrapped around the Text via an
                    // Item deliberately: `anchors.fill` is illegal for a direct
                    // child of Column (QML warns and ignores it), so the tap
                    // target must not be anchored inside the Column itself.
                    Item {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: versionText.implicitWidth
                        height: versionText.implicitHeight

                        Text {
                            id: versionText
                            anchors.fill: parent
                            text: "v" + APP_VERSION + (app.devMode ? "  ·  DEV" : "")
                            color: app.devMode ? T.warning : T.fgDim
                            font.family: T.fontMono
                            font.pixelSize: T.fsMicro
                        }
                        MouseArea {
                            anchors.fill: parent
                            anchors.margins: -6
                            cursorShape: Qt.PointingHandCursor
                            onClicked: app.versionTap()
                        }
                    }
                }
            }

            // Pages — Loader-hosted with a soft crossfade/scale transition.
            // All four instantiate up front (same as the old StackLayout);
            // only the active one is enabled/visible.
            Item {
                id: pageHost
                visible: !app.showingSetup
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true

                Repeater {
                    model: [pgOverview, pgLibraries, pgLinks, pgLogs, pgSettings]

                    delegate: Loader {
                        required property int index
                        required property var modelData

                        anchors.fill: parent
                        sourceComponent: modelData

                        readonly property bool on: app.currentPage === index
                        opacity: on ? 1 : 0
                        scale: on ? 1 : 0.985
                        enabled: on
                        visible: opacity > 0.001

                        Behavior on opacity { NumberAnimation { duration: 190; easing.type: Easing.OutCubic } }
                        Behavior on scale   { NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
                    }
                }

                Component {
                    id: pgOverview
                    OverviewPage {
                        statusJson: app.statusJson
                        historyJson: app.historyJson
                        eventText: app.eventLogText
                        busyJson: app.busyJson
                        versionsJson: app.versionsJson
                        requestPage: app.goto
                    }
                }
                Component {
                    id: pgLibraries
                    LibrariesPage {
                        statusJson: app.statusJson
                        busyJson: app.busyJson
                        linksJson: app.linksJson
                    }
                }
                Component {
                    id: pgLinks
                    LinksPage {
                        statusJson: app.statusJson
                        busyJson: app.busyJson
                        mountLinksJson: app.mountLinksJson
                    }
                }
                Component {
                    id: pgLogs
                    LogsPage {
                        logsJson: app.logsJson
                        eventText: app.eventLogText
                    }
                }
                Component {
                    id: pgSettings
                    SettingsPage {
                        settingsMap: app.settingsMap
                        versionsJson: app.versionsJson
                    }
                }
            }

            // First-run setup screen — takes over the whole body while active
            SetupPage {
                id: setupPage
                visible: app.showingSetup
                Layout.fillWidth: true
                Layout.fillHeight: true
                // The wizard owns its own probe fetch and step state, so only
                // the door choice and the exit callback come from here.
                mode: app.setupMode
                requestBegin: app.beginSetup
                requestDone: app.completeSetup
            }
        }
    }

    // ── Toasts ──
    ToastHost { id: toastHost }

    // ── Dev panel (devMode only) ─────────────────────────────────────
    // A floating strip, not a page: dev actions must be reachable from
    // whatever page the problem is on. Deliberately plain — this is a
    // debugging aid, not part of the product surface.
    Rectangle {
        id: devPanel
        visible: app.devMode
        objectName: "devPanel"
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: 66
        anchors.rightMargin: 14
        width: 268
        height: devCol.implicitHeight + 24
        radius: T.radiusCard
        color: T.bgDialog
        border.color: T.warningDim
        border.width: 1
        z: 90

        ColumnLayout {
            id: devCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 12
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                Text {
                    text: "DEV MODE"
                    color: T.warning
                    font.family: T.fontMono
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                Item { Layout.fillWidth: true }
                Text {
                    text: "✕"
                    color: T.fgDim
                    font.pixelSize: T.fsBody2
                    MouseArea {
                        anchors.fill: parent
                        anchors.margins: -6
                        cursorShape: Qt.PointingHandCursor
                        onClicked: { app.devMode = false; backend.toggleDevMode() }
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "Diagnostics only. Temporary actions never touch Plex's database."
                color: T.fgDim
                font.pixelSize: T.fsTiny
            }

            GlowButton {
                Layout.fillWidth: true
                text: "Replay first-run wizard"
                kind: "accent"
                onClicked: {
                    backend.replaySetup()
                    app.openSetup()
                }
            }

            GlowButton {
                Layout.fillWidth: true
                text: "Jump to page…"
                kind: "ghost"
                onClicked: devJump.visible = !devJump.visible
            }

            RowLayout {
                id: devJump
                Layout.fillWidth: true
                visible: false
                spacing: 4
                Repeater {
                    model: ["OVR", "LIB", "LNK", "LOG", "SYS"]
                    delegate: GlowButton {
                        required property int index
                        required property var modelData
                        text: modelData
                        kind: "ghost"
                        onClicked: app.goto(index)
                    }
                }
            }

            GlowButton {
                Layout.fillWidth: true
                text: "Force-probe states"
                kind: "ghost"
                onClicked: {
                    backend.runSetupProbe()
                    app.openSetup()
                }
            }

            Text {
                Layout.fillWidth: true
                text: "flags: PLEXCTRL_SELFTEST · NO_AUTOSTART · DEV · VISUAL"
                color: T.fgDim
                font.family: T.fontMono
                font.pixelSize: T.fsTiny
                wrapMode: Text.WordWrap
            }

            Text {
                Layout.fillWidth: true
                text: "gesture: 5 clicks on \"v" + APP_VERSION + "\""
                color: T.fgDim
                font.family: T.fontMono
                font.pixelSize: T.fsTiny
                wrapMode: Text.WordWrap
            }
        }
    }

    // ── Close-to-tray behavior ──
    onClosing: function (close) {
        if (!backend.closeAllowed()) {
            close.accepted = false
            app.hide()
            backend.hiddenToTray()
        }
    }
}
