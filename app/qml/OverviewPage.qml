import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// OVERVIEW — answers one question first: "Can Plex stream from the remote
// library right now?"  Visual hierarchy is strictly: banner verdict ▸
// pipeline stages ▸ diagnostics ▸ controls ▸ system metrics ▸ events.
Page {
    id: root
    objectName: "overviewPage"
    property string statusJson: "{}"
    property string historyJson: "{}"
    property string eventText: ""
    property string busyJson: "{}"
    property string versionsJson: "{}"
    property var requestPage: function (i) {}

    readonly property var st: {
        var d = {}
        try { d = JSON.parse(statusJson) } catch (e) {}
        // A malformed/empty payload can parse to null (not {}); coerce so no
        // downstream binding throws and blanks the page.
        return (d && typeof d === "object") ? d : {}
    }
    readonly property var ver: {
        var d = {}
        try { d = JSON.parse(versionsJson) } catch (e) {}
        return d
    }
    readonly property var hist: {
        var d = {}
        try { d = JSON.parse(historyJson) } catch (e) {}
        return d
    }
    readonly property var busy: {
        var d = {}
        try { d = JSON.parse(busyJson) } catch (e) {}
        return d
    }

    background: null
    padding: 14

    function gaugeColor(v) {
        return v >= 90 ? T.danger : v >= 75 ? T.warning : T.accent
    }

    // ── health verdict (backend-computed, honest fallbacks) ──
    // hState is "unknown" until the first real status payload arrives. The
    // backend seeds _status_json from the first poll, and Main.qml pulls it
    // on load, so this "unknown" window is brief — but it must never be
    // reported as a false "disconnected" (red "REMOTE SOURCE UNAVAILABLE"),
    // which used to happen on every cold start before the status arrived.
    //
    // Defensive: root.st / root.h are ALWAYS objects. If statusJson parses to
    // null (e.g. a transient backend error), coerce to {} so no binding throws
    // and blanks the whole page.
    readonly property var stSafe: {
        var d = root.st
        return (d && typeof d === "object") ? d : {}
    }
    readonly property var h: (stSafe.health || {})
    readonly property bool hHasData: !!h.state
                                || Object.keys(stSafe).length > 0
    readonly property string hState: {
        if (h.state) return String(h.state)
        if (!hHasData) return "unknown"   // blank payload — probing, not down
        // old payload without health block — derive coarsely
        return (stSafe.mount || {}).healthy === true ? "ok" : "disconnected"
    }
    readonly property string hTitle:
        String(h.title ||
               (hState === "ok" ? "SYSTEM READY"
              : hState === "slow" || hState === "degraded" ? "ATTENTION REQUIRED"
              : hState === "reconnecting" ? "RECONNECTING"
              : hState === "unknown" ? "CHECKING"
              : "REMOTE SOURCE UNAVAILABLE"))
    readonly property string hWhy: String(h.why ||
                                          (hState === "ok"
                                           ? "Remote library is mounted and responding."
                                           : "Media pipeline is not fully operational."))
    readonly property color hColor:
        hState === "ok" ? T.success
      : hState === "reconnecting" ? T.accent
      : hState === "unknown" ? T.fgDim
      : hState === "slow" || hState === "degraded" ? T.warning
      : T.danger
    readonly property var hActions: (h.actions || [])

    readonly property bool plexReady:
        (stSafe.plex || {}).running === true &&
        (stSafe.plex || {}).reachable === true
    readonly property bool streamReady: hState === "ok" && plexReady

    function fmtAgo(s) {
        if (s === null || s === undefined) return "--"
        var v = Number(s)
        if (!isFinite(v)) return "--"
        if (v < 90) return Math.round(v) + "s ago"
        if (v < 5400) return Math.round(v / 60) + "m ago"
        return Math.round(v / 3600) + "h ago"
    }
    function fmtDur(sec) {
        if (sec === null || sec === undefined || !isFinite(Number(sec))) return "--"
        var v = Math.max(0, Math.floor(Number(sec)))
        if (v < 60) return v + "s"
        if (v < 7200) return Math.floor(v / 60) + "m " + (v % 60) + "s"
        if (v < 172800) return Math.floor(v / 3600) + "h " + Math.floor((v % 3600) / 60) + "m"
        return Math.floor(v / 86400) + "d " + Math.floor((v % 86400) / 3600) + "h"
    }

    // ── pipeline stages (Remote Source → rclone → Media Mount → Plex
    //    → Streaming) — every value below comes from live state; the
    //    STREAMING stage is derived, never fabricated. Before the first
    //    status payload arrives, `st` is empty: show each stage as
    //    neutral/unknown rather than a false red "down" ──
    readonly property bool probing: Object.keys(root.st).length === 0
    readonly property var stages: {
        var rc = root.st.rclone || {}
        var mo = root.st.mount || {}
        var px = root.st.plex || {}
        var lat = root.h.latency_ms
        var up = root.h.rclone_uptime_s
        var slow = hState === "slow"
        return [
            { name: "REMOTE SOURCE",
              color: probing ? T.fgDim : hState === "disconnected" ? T.danger : slow ? T.warning : T.success,
              info: probing ? "checking…"
                  : hState === "disconnected" ? "unreachable"
                  : slow ? "responding slowly" : "reachable · " +
                    (root.h.remote_errors > 0
                     ? root.h.remote_errors + " err/5m" : "no recent errors") },
            { name: "RCLONE",
              color: probing ? T.fgDim : rc.running === true ? T.success : T.danger,
              info: probing ? "checking…"
                  : rc.running === true
                    ? "pid " + (rc.pids && rc.pids.length ? rc.pids[0] : "--") +
                      " · up " + fmtDur(up)
                    : "not running" },
            { name: "MEDIA MOUNT",
              color: probing ? T.fgDim : mo.healthy === true ? (slow ? T.warning : T.success) : T.danger,
              info: probing ? "checking…"
                  : mo.healthy === true
                    ? (lat !== null && lat !== undefined
                        ? Math.round(lat) + " ms listing" : "responding")
                    : "unavailable" },
            { name: "PLEX",
              color: probing ? T.fgDim : plexReady ? T.success
                   : (px.running === true ? T.warning : T.danger),
              info: probing ? "checking…"
                  : plexReady ? "ready for clients"
                  : px.running === true ? "process up · api silent" : "not running" },
            { name: "STREAMING",
              color: probing ? T.fgDim : streamReady ? T.success
                   : (px.running === true ? T.warning : T.danger),
              info: probing ? "checking…"
                  : streamReady ? "ready"
                  : px.running === true
                      ? ((px.reachable === true && hState !== "ok")
                         ? "blocked · pipeline degraded"
                         : "blocked · api silent")
                      : "server down" }
        ]
    }

    // ── compact metric tile ──
    component MetricTile: Rectangle {
        id: mt
        property string label: "---"
        property real value: 0
        property variant series: []
        property string subText: ""

        radius: T.radiusCard
        color: T.bgElevated
        border.color: T.border
        border.width: 1
        clip: true

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 12
            spacing: 4

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Text {
                    text: mt.label
                    color: T.fgMuted
                    font.pixelSize: T.fsCap
                    font.bold: true
                    font.letterSpacing: T.lsTitle
                }
                Item { Layout.fillWidth: true }
                Text {
                    text: Math.round(mt.value) + "%"
                    color: root.gaugeColor(mt.value)
                    font.family: T.fontMono
                    font.pixelSize: T.fsDisplay
                    font.bold: true
                }
            }

            Sparkline {
                Layout.fillWidth: true
                Layout.preferredHeight: 30
                values: mt.series
                lineColor: root.gaugeColor(mt.value)
            }

            Text {
                text: mt.subText
                color: T.fgMuted
                font.family: T.fontMono
                font.pixelSize: T.fsMicro
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }
    }

    // ── diagnostics row: label … value ──
    component DiagRow: RowLayout {
        property string dLabel: ""
        property string dValue: "--"
        property color dColor: T.fgMuted
        spacing: 8
        Text {
            text: dLabel
            color: T.fgDim
            font.pixelSize: T.fsCap
            Layout.preferredWidth: 148
            elide: Text.ElideRight
        }
        Text {
            text: dValue
            color: dColor
            font.family: T.fontMono
            font.pixelSize: T.fsCap
            elide: Text.ElideRight
            Layout.fillWidth: true
            horizontalAlignment: Qt.AlignRight
        }
    }

    // ── version chip (About section) ──
    component VersionChip: Rectangle {
        id: vchip
        property string chipText: ""
        radius: 8
        color: "#0DFFFFFF"
        border.color: T.glassBorder
        border.width: 1
        implicitWidth: chipTxt.width + 14
        implicitHeight: 20
        Text {
            id: chipTxt
            anchors.centerIn: parent
            text: vchip.chipText
            color: T.fgMuted
            font.family: T.fontMono
            font.pixelSize: T.fsCap
        }
    }

    // ── service row ──
    component ServiceRow: Rectangle {
        id: sr
        property string svcName: "---"
        property bool running: false
        property string extra: ""
        property bool isBusy: false
        property variant actions: []

        height: 64
        radius: 10
        color: srMa.containsMouse ? T.bgHover : T.bg
        border.color: running ? Qt.alpha(T.success, 0.25)
                              : Qt.alpha(T.danger, 0.30)
        border.width: 1
        Behavior on color { ColorAnimation { duration: 140 } }

        MouseArea { id: srMa; anchors.fill: parent; hoverEnabled: true }

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 12
            spacing: 12

                Rectangle {
                    width: 9; height: 9; radius: 4.5
                    Layout.alignment: Qt.AlignVCenter
                    color: sr.running ? T.success : T.danger

                    SequentialAnimation on opacity {
                        running: sr.running
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.3; duration: 800 }
                        NumberAnimation { to: 1; duration: 800 }
                    }
                }

                ColumnLayout {
                    spacing: 1
                    Text {
                        text: sr.svcName
                        color: T.fg
                        font.pixelSize: T.fsBody
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                    }
                    Text {
                        text: sr.running ? ("running" + (sr.extra !== "" ? " · " + sr.extra : ""))
                                         : "stopped"
                        color: sr.running ? T.fgMuted : T.fgDim
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                    }
                }

                Item { Layout.fillWidth: true }

                Repeater {
                    model: sr.actions
                    delegate: GlowButton {
                        required property var modelData
                        required property int index
                        Layout.alignment: Qt.AlignVCenter
                        text: modelData.label
                        kind: modelData.kind
                        showBusy: sr.isBusy && modelData.primary === true
                        enabled: !sr.isBusy
                        onClicked: backend.requestAction(modelData.action)
                    }
                }
            }
        }

        // Scrollable so the full hierarchy survives small windows — the banner
        // verdict always sits at the top, metrics/log simply scroll below.
        Flickable {
            id: flick
            anchors.fill: parent
            contentWidth: width
            contentHeight: contentCol.implicitHeight + 10
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            flickDeceleration: 6000

            ScrollBar.vertical: ScrollBar { }

            ColumnLayout {
                id: contentCol
                width: flick.width
                spacing: 12

            // ══ PRIMARY VERDICT BANNER ═══════════════════════════════════
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: bannerCol.implicitHeight + 26
                radius: T.radiusCard
                color: T.bgElevated
                border.width: 1
                border.color: root.hColor

                RowLayout {
                    id: bannerRow
                    anchors.fill: parent
                    anchors.margins: 13
                    spacing: 14

                    // pulsing verdict dot
                    Item {
                        Layout.preferredWidth: 16
                        Layout.alignment: Qt.AlignVCenter
                        Rectangle {
                            anchors.centerIn: parent
                            width: 14; height: 14; radius: 7
                            color: root.hColor
                            SequentialAnimation on opacity {
                                running: root.hState !== "ok" && root.hState !== "unknown"
                                loops: Animation.Infinite
                                NumberAnimation { to: 0.35; duration: 700 }
                                NumberAnimation { to: 1; duration: 700 }
                            }
                        }
                    }

                    ColumnLayout {
                        id: bannerCol
                        Layout.fillWidth: true
                        spacing: 3

                        Text {
                            text: root.hTitle
                            color: root.hColor
                            font.pixelSize: T.fsHero
                            font.bold: true
                            font.letterSpacing: T.lsDisplay
                        }
                        Text {
                            Layout.fillWidth: true
                            text: root.streamReady
                                  ? "Ready for streaming · " + root.hWhy
                                  : root.hWhy
                            color: T.fgMuted
                            font.pixelSize: T.fsBody
                            wrapMode: Text.Wrap
                        }
                        Text {
                            visible: ((root.st.heal || {}).attempts || 0) > 0
                            Layout.fillWidth: true
                            text: {
                                var hl = root.st.heal || {}
                                return "Auto-recovery: attempt " + (hl.attempts || 0) +
                                       " of " + (hl.max || 3) +
                                       (hl.enabled === false ? " · auto-heal off" : "")
                            }
                            color: T.accent
                            font.family: T.fontMono
                            font.pixelSize: T.fsCap
                        }
                    }

                    // direct action buttons from the health verdict
                    RowLayout {
                        spacing: 8
                        Layout.alignment: Qt.AlignVCenter

                        GlowButton {
                            visible: root.hActions.indexOf("start_rclone") >= 0
                            text: "Start Mount"
                            kind: "success"
                            showBusy: root.busy.rclone === true
                            enabled: root.busy.rclone !== true
                            onClicked: backend.requestAction("start_rclone")
                        }
                        GlowButton {
                            visible: root.hActions.indexOf("open_logs") >= 0 ||
                                     root.hState !== "ok"
                            text: "View Logs"
                            kind: "ghost"
                            onClicked: root.requestPage(3)
                        }
                        GlowButton {
                            visible: root.hState === "ok"
                            text: "Scan Libraries"
                            kind: "accent"
                            showBusy: root.busy.scan === true
                            enabled: root.busy.scan !== true
                            onClicked: backend.requestAction("scan_all")
                        }
                    }
                }
            }

            // ══ PIPELINE FLOW + DIAGNOSTICS ═══════════════════════════════
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 250
                Layout.preferredHeight: 260
                spacing: 12

                Card {
                    title: "MEDIA PIPELINE"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    accentColor: root.hColor

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 6
                        spacing: 4

                        Repeater {
                            model: root.stages

                            delegate: RowLayout {
                                id: stageRow
                                required property var modelData
                                required property int index
                                readonly property color stageColor: stageRow.modelData.color
                                Layout.fillWidth: true
                                spacing: 10

                                // flow column: stage dot + connector segment
                                // toward the next stage, so the card reads
                                // as a flow, not a list
                                Item {
                                    width: 10
                                    implicitHeight: 24
                                    Layout.alignment: Qt.AlignVCenter

                                    Rectangle {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        y: 0
                                        width: 10; height: 10; radius: 5
                                        color: stageRow.stageColor
                                    }
                                    Rectangle {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        y: 10
                                        width: 2; height: 14
                                        color: index < root.stages.length - 1
                                               ? Qt.rgba(stageRow.stageColor.r,
                                                         stageRow.stageColor.g,
                                                         stageRow.stageColor.b, 0.55)
                                               : "transparent"
                                    }
                                }
                                Text {
                                    text: stageRow.modelData.name
                                    color: T.fg
                                    font.pixelSize: T.fsBody2
                                    font.bold: true
                                    font.letterSpacing: T.lsLabel
                                    Layout.preferredWidth: 130
                                }
                                Rectangle {
                                    Layout.fillWidth: true
                                    height: 1
                                    color: index < root.stages.length - 1
                                           ? T.border : "transparent"
                                }
                                Text {
                                    text: stageRow.modelData.info
                                    color: T.fgMuted
                                    font.family: T.fontMono
                                    font.pixelSize: T.fsCap
                                    horizontalAlignment: Qt.AlignRight
                                }
                            }
                        }

                        Item { Layout.fillHeight: true }

                        Rectangle {
                            Layout.fillWidth: true
                            height: 1
                            color: T.border
                        }

                        Text {
                            Layout.fillWidth: true
                            text: {
                                var mo = root.st.mount || {}
                                return (mo.path || "M:\\PLEX\\media-mount")
                            }
                            color: T.fgDim
                            font.family: T.fontMono
                            font.pixelSize: T.fsMicro
                            elide: Text.ElideMiddle
                        }
                    }
                }

                Card {
                    title: "DIAGNOSTICS"
                    Layout.preferredWidth: 340
                    Layout.maximumWidth: 380
                    Layout.fillHeight: true
                    accentColor: T.accent

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 9

                        DiagRow {
                            Layout.fillWidth: true
                            dLabel: "Listing response"
                            dValue: root.h.latency_ms !== null && root.h.latency_ms !== undefined
                                    ? Math.round(root.h.latency_ms) + " ms" : "--"
                            dColor: root.h.latency_ms > 2000 ? T.warning : T.fgMuted
                        }
                        DiagRow {
                            Layout.fillWidth: true
                            dLabel: "Last healthy check"
                            dValue: fmtAgo(root.h.last_ok_ago_s)
                        }
                        DiagRow {
                            Layout.fillWidth: true
                            dLabel: "rclone process uptime"
                            dValue: fmtDur(root.h.rclone_uptime_s)
                        }
                        DiagRow {
                            Layout.fillWidth: true
                            dLabel: "Remote errors (5 min)"
                            dValue: String(root.h.remote_errors !== undefined
                                           ? root.h.remote_errors : "--")
                            dColor: (root.h.remote_errors || 0) > 0 ? T.warning : T.fgMuted
                        }

                        Rectangle { Layout.fillWidth: true; height: 1; color: T.border }

                        // cache usage vs configured cap (real measured scan;
                        // hidden entirely when the measurement was over budget)
                        ColumnLayout {
                            visible: (root.h.cache || {}) !== undefined &&
                                     (root.h.cache || null) !== null
                            Layout.fillWidth: true
                            spacing: 4

                            DiagRow {
                                Layout.fillWidth: true
                                dLabel: "VFS cache"
                                dValue: {
                                    var c = root.h.cache
                                    if (!c || c.used_gb === undefined) return "--"
                                    return c.used_gb + " GB" +
                                           (c.limit_gb !== null && c.limit_gb !== undefined
                                            ? " / " + c.limit_gb + " GB cap" : "")
                                }
                                dColor: (root.h.cache || {}).pct >= 90 ? T.warning : T.fgMuted
                            }
                            Rectangle {
                                Layout.fillWidth: true
                                height: 5
                                radius: 2.5
                                color: T.bg
                                visible: ((root.h.cache || {}).pct) !== null &&
                                         ((root.h.cache || {}).pct) !== undefined
                                Rectangle {
                                    width: parent.width * Math.min(
                                               ((root.h.cache || {}).pct || 0), 100) / 100
                                    height: parent.height
                                    radius: 2.5
                                    color: root.gaugeColor((root.h.cache || {}).pct || 0)
                                    Behavior on width { NumberAnimation { duration: 300 } }
                                }
                            }
                        }

                        DiagRow {
                            Layout.fillWidth: true
                            dLabel: "Dir cache setting"
                            dValue: String(root.st.cache_time || "--")
                        }

                        Item { Layout.fillHeight: true }

                        HealthStrip {
                            Layout.fillWidth: true
                            ticks: root.hist.mount || []
                        }
                        Text {
                            Layout.fillWidth: true
                            text: ((root.hist.mount || []).length) +
                                  " health samples · newest at right"
                            color: T.fgDim
                            font.family: T.fontMono
                            font.pixelSize: T.fsMicro
                        }
                    }
                }
            }

            // ══ SERVICE CONTROLS ═════════════════════════════════════════
            Card {
                title: "SERVICE CONTROLS"
                Layout.fillWidth: true
                accentColor: T.success
                autoHeight: true

                ColumnLayout {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    spacing: 10

                    ServiceRow {
                        Layout.fillWidth: true
                        svcName: "RCLONE MOUNT"
                        running: (root.st.rclone || {}).running === true &&
                                 (root.st.mount || {}).healthy === true
                        extra: (root.st.mount || {}).healthy ? "mounted" : "unhealthy"
                        isBusy: root.busy.rclone === true
                        actions: [
                            { label: "Start",   kind: "success", action: "start_rclone", primary: true },
                            { label: "Remount", kind: "accent",  action: "remount",      primary: false },
                            { label: "Stop",    kind: "danger",  action: "stop_rclone",  primary: false }
                        ]
                    }
                    ServiceRow {
                        Layout.fillWidth: true
                        svcName: "PLEX MEDIA SERVER"
                        running: (root.st.plex || {}).running === true
                        extra: (root.st.plex || {}).reachable ? "api responding"
                              : ((root.st.plex || {}).running ? "api not responding" : "")
                        isBusy: root.busy.plex === true
                        actions: [
                            { label: "Start",   kind: "success", action: "start_plex",   primary: true },
                            { label: "Restart", kind: "warning", action: "restart_plex", primary: false },
                            { label: "Stop",    kind: "danger",  action: "stop_plex",    primary: false }
                        ]
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: T.border }

                    Text {
                        Layout.fillWidth: true
                        text: {
                            var d = root.st.disk || {}
                            if (d.free_gb === undefined || d.total_gb === undefined)
                                return "Local M: drive · -- free"
                            return "Local M: drive · " + d.free_gb + " GB free of " +
                                   d.total_gb + " GB"
                        }
                        color: T.fgDim
                        font.family: T.fontMono
                        font.pixelSize: T.fsMicro
                    }
                }
            }

            // ══ SECONDARY: SYSTEM METRICS ════════════════════════════════
            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                MetricTile {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 104
                    label: "CPU"
                    value: (root.st.system || {}).cpu_pct || 0
                    series: root.hist.cpu || []
                    subText: {
                        var s = root.st.system || {}
                        var h = s.uptime_hours || 0
                        return (s.hostname || "--") + " · up " +
                               Math.floor(h / 24) + "d " + Math.round(h % 24) + "h"
                    }
                }
                MetricTile {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 104
                    label: "MEMORY"
                    value: ((root.st.system || {}).memory || {}).used_pct || 0
                    series: root.hist.ram || []
                    subText: {
                        var m = (root.st.system || {}).memory || {}
                        if (m.used_gb === undefined || m.total_gb === undefined)
                            return "-- GB"
                        return m.used_gb + " / " + m.total_gb + " GB"
                    }
                }
                MetricTile {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 104
                    label: "DISK M:"
                    value: (root.st.disk || {}).used_pct || 0
                    series: root.hist.disk || []
                    subText: {
                        var d = root.st.disk || {}
                        if (d.free_gb === undefined || d.total_gb === undefined)
                            return "-- GB free"
                        return d.free_gb + " GB free of " + d.total_gb + " GB"
                    }
                }
            }

            // ══ EVENT PREVIEW ════════════════════════════════════════════
            Card {
                title: "EVENT LOG"
                Layout.fillWidth: true
                // preferred must be non-zero: layouts share extra space among
                // fill items proportionally to preferred size (0 would earn 0)
                Layout.fillHeight: true
                Layout.minimumHeight: 110
                Layout.preferredHeight: 200
                accentColor: T.purple

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 6

                    Text {
                        id: evPreview
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        text: {
                            var lines = root.eventText.split("\n")
                            return lines.slice(Math.max(0, lines.length - 10)).join("\n")
                        }
                        color: T.fgMuted
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        wrapMode: Text.NoWrap
                        elide: Text.ElideRight
                        verticalAlignment: Text.AlignTop
                    }

                    Text {
                        text: "OPEN LOGS ▸"
                        color: T.accent
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsLabel
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.requestPage(3)
                        }
                    }
                }
            }

            // ══ ABOUT ════════════════════════════════════════════════════
            Card {
                title: "ABOUT"
                accentColor: T.purple
                autoHeight: true
                Layout.fillWidth: true

                RowLayout {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    spacing: 14

                    Text {
                        text: "◈"
                        color: T.accent
                        font.pixelSize: 22
                    }

                    ColumnLayout {
                        spacing: 1
                        Text {
                            text: "LANFLIX"
                            color: T.fg
                            font.pixelSize: T.fsBody
                            font.bold: true
                            font.letterSpacing: T.lsTitle
                        }
                        Text {
                            text: "LOCAL ISP PLEX SERVER"
                            color: T.fgDim
                            font.pixelSize: T.fsTiny
                            font.letterSpacing: T.lsTitle
                            font.family: T.fontMono
                        }
                    }

                    Rectangle {
                        width: 1
                        height: 30
                        color: T.border
                        Layout.alignment: Qt.AlignVCenter
                    }

                    Row {
                        spacing: 6

                        VersionChip { chipText: "APP v" + APP_VERSION }
                        VersionChip { chipText: "PYTHON " + (root.ver.python || "?") }
                        VersionChip { chipText: "PYSIDE " + (root.ver.pyside6 || "?") }
                        VersionChip { chipText: "RCLONE " + (root.ver.rclone || "?") }
                    }

                    Item { Layout.fillWidth: true }

                    Row {
                        spacing: 6

                        Text {
                            text: "made with"
                            color: T.fgDim
                            font.pixelSize: T.fsCap
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        Text {
                            text: "♥"
                            color: T.danger
                            font.pixelSize: T.fsH
                            anchors.verticalCenter: parent.verticalCenter
                            SequentialAnimation on scale {
                                loops: Animation.Infinite
                                NumberAnimation { to: 1.3; duration: 700; easing.type: Easing.OutQuad }
                                NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.OutQuad }
                            }
                        }
                        Text {
                            text: "by"
                            color: T.fgDim
                            font.pixelSize: T.fsCap
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        Text {
                            text: "TANVIR BIN ZAHID"
                            color: T.fgMuted
                            font.pixelSize: T.fsCap
                            font.bold: true
                            font.letterSpacing: T.lsMicro
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                }
            }
        }
    }
}