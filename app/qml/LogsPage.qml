import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Page {
    id: root
    objectName: "logsPage"
    property string logsJson: "{}"
    property string eventText: ""

    readonly property var parsedLogs: {
        var d = {}
        try { d = JSON.parse(logsJson) } catch (e) {}
        return d
    }

    property int currentTab: 0
    readonly property var tabs: ["RCLONE", "PLEX", "EVENT"]

    // ── troubleshooting controls (Task A §9) ──────────────────────────
    // sevFilter: 0 = ALL · 1 = WARN+ · 2 = ERRORS only.
    // Same regex families as lineColor(), so the filter and the coloring
    // can never disagree about what counts as which severity.
    property int sevFilter: 0
    property bool livePaused: false
    property bool copied: false

    readonly property var sevNames: ["ALL", "WARN+", "ERR"]

    function sevMatch(line, sev) {
        var t = String(line)
        if (sev === 2) return /error|critical|fatal|traceback/i.test(t)
        if (sev === 1) return /error|critical|fatal|traceback|warn|fail/i.test(t)
        return true
    }

    // Copies exactly what is on screen (after tab + text + severity
    // filters and the 400-line cap) to the clipboard.
    function copyVisible() {
        if (lineModel.count === 0) return
        var out = []
        for (var i = 0; i < lineModel.count; i++)
            out.push(lineModel.get(i).lineText)
        try {
            // Qt.application.clipboard is undefined in this build — the old
            // call threw and the catch hid it; go through the backend.
            if (!backend.copyText(out.join("\n"))) return
            copied = true
            copiedFlash.start()
        } catch (e) { /* clipboard unavailable — ignore */ }
    }

    // Test hook: rows currently shown after all filters.
    function visibleCount() { return lineModel.count }

    background: null
    padding: 14

    function lineColor(t) {
        if (/error|critical|traceback|fatal/i.test(t)) return T.danger
        if (/warn|fail/i.test(t)) return T.warning
        if (currentTab === 2 && /✓|scan|complete|mounted|started/i.test(t)) return T.successDim
        return currentTab === 2 ? T.fg : T.fgMuted
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 10

        // ── Toolbar ──
        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            Repeater {
                model: root.tabs

                delegate: Rectangle {
                    id: tabBtn
                    required property int index
                    required property string modelData
                    readonly property bool on: root.currentTab === index

                    width: tabRow.implicitWidth + 26
                    height: 30
                    radius: 7
                    color: on ? T.bgActive : (tabMa.containsMouse ? T.bgHover : "transparent")
                    border.color: on ? Qt.alpha(T.accent, 0.45)
                                     : T.border
                    border.width: 1
                    Behavior on color { ColorAnimation { duration: 130 } }

                    Row {
                        id: tabRow
                        anchors.centerIn: parent
                        spacing: 6
                        Rectangle {
                            anchors.verticalCenter: parent.verticalCenter
                            width: 6; height: 6; radius: 3
                            color: on ? T.accent : "transparent"
                            border.color: T.accent
                            border.width: on ? 0 : 1
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: tabBtn.modelData
                            color: on ? T.fg : T.fgMuted
                            font.pixelSize: T.fsCap
                            font.bold: true
                            font.letterSpacing: T.lsLabel
                        }
                    }

                    MouseArea {
                        id: tabMa
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.currentTab = index
                    }
                }
            }

            Item { Layout.fillWidth: true }

            Text {
                text: lineModel.count + " LINES" + (livePaused ? " · FROZEN" : "")
                color: livePaused ? T.warning : T.fgMuted
                font.pixelSize: T.fsMicro
                font.bold: true
                font.letterSpacing: T.lsMicro
            }

            // severity filter — segmented group
            Rectangle {
                id: sevGroup
                height: 28
                width: sevRow.implicitWidth + 16
                radius: 7
                color: T.bgElevated
                border.color: T.border
                border.width: 1

                Row {
                    id: sevRow
                    anchors.centerIn: parent
                    spacing: 2

                    Repeater {
                        model: root.sevNames

                        delegate: Rectangle {
                            required property int index
                            required property string modelData
                            readonly property bool on: root.sevFilter === index

                            width: sevLbl.implicitWidth + 14
                            height: 22
                            radius: 5
                            color: on ? T.bgActive : "transparent"
                            border.color: on ? Qt.alpha(T.accent, 0.45)
                                            : "transparent"
                            border.width: 1

                            Text {
                                id: sevLbl
                                anchors.centerIn: parent
                                text: modelData
                                color: on ? T.fg : T.fgDim
                                font.pixelSize: T.fsMicro
                                font.bold: true
                                font.letterSpacing: T.lsMicro
                            }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { root.sevFilter = index; rebuild() }
                            }
                        }
                    }
                }
            }

            TextField {
                id: filterField
                placeholderText: "filter…"
                placeholderTextColor: T.fgDim
                font.family: T.fontMono
                font.pixelSize: T.fsCap
                color: T.fg
                implicitWidth: 170
                implicitHeight: 28
                background: Rectangle {
                    radius: 7
                    color: T.bgElevated
                    border.color: filterField.activeFocus ? T.accentDim : T.border
                    border.width: 1
                }
            }

            // autoscroll toggle
            Rectangle {
                width: autoTxt.implicitWidth + 44
                height: 28
                radius: 7
                color: T.bgElevated
                border.color: autoScroll.checked ? Qt.alpha(T.success, 0.4) : T.border

                Row {
                    anchors.centerIn: parent
                    spacing: 8
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 9; height: 9; radius: 4.5
                        color: autoScroll.checked ? T.success : T.border
                    }
                    Text {
                        id: autoTxt
                        anchors.verticalCenter: parent.verticalCenter
                        text: "AUTOSCROLL"
                        color: autoScroll.checked ? T.fgMuted : T.fgDim
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsMicro
                    }
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: autoScroll.checked = !autoScroll.checked
                }
            }

            // live / pause toggle — while paused, new log data is ignored;
            // resuming triggers a full rebuild (catch-up)
            Rectangle {
                width: liveTxt.implicitWidth + 44
                height: 28
                radius: 7
                color: T.bgElevated
                border.color: livePaused ? Qt.alpha(T.warning, 0.45)
                                         : Qt.alpha(T.success, 0.4)
                Behavior on border.color { ColorAnimation { duration: 130 } }

                Row {
                    anchors.centerIn: parent
                    spacing: 8
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 9; height: 9; radius: 4.5
                        color: livePaused ? T.warning : T.success
                    }
                    Text {
                        id: liveTxt
                        anchors.verticalCenter: parent.verticalCenter
                        text: livePaused ? "PAUSED" : "LIVE"
                        color: livePaused ? T.warning : T.fgMuted
                        font.pixelSize: T.fsMicro
                        font.bold: true
                        font.letterSpacing: T.lsMicro
                    }
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        livePaused = !livePaused
                        if (!livePaused) rebuild()   // catch up on resume
                    }
                }
            }

            // copy what is currently visible
            Rectangle {
                width: copyTxt.implicitWidth + 22
                height: 28
                radius: 7
                color: copyMa.containsMouse ? T.bgHover : T.bgElevated
                border.color: copied ? Qt.alpha(T.success, 0.45)
                                      : T.border
                border.width: 1
                Behavior on color { ColorAnimation { duration: 110 } }
                Behavior on border.color { ColorAnimation { duration: 110 } }

                Text {
                    id: copyTxt
                    anchors.centerIn: parent
                    text: copied ? "COPIED ✓" : "COPY"
                    color: copied ? T.success : T.fgMuted
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsMicro
                }
                MouseArea {
                    id: copyMa
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.copyVisible()
                }
            }

            Switch {
                id: autoScroll
                checked: true
                visible: false
            }
        }

        // ── Log view ──
        Card {
            Layout.fillWidth: true
            Layout.fillHeight: true
            accentColor: root.currentTab === 0 ? T.accent
                        : root.currentTab === 1 ? T.purple : T.warning

            ListView {
                id: logList
                anchors.fill: parent
                clip: true

                model: ListModel { id: lineModel }

                ScrollBar.vertical: ScrollBar {
                    policy: ScrollBar.AsNeeded
                    contentItem: Rectangle {
                        implicitWidth: 6
                        radius: 3
                        color: Qt.alpha(T.accent, 0.35)
                    }
                }

                delegate: Text {
                    required property int index
                    required property string lineText
                    required property color lineColorRole
                    width: logList.width - 12
                    x: 6
                    height: 17
                    text: lineText
                    color: lineColorRole
                    font.family: T.fontMono
                    font.pixelSize: T.fsCap
                    elide: Text.ElideRight
                }

                // Scroll once per rebuild (rebuild() calls it), not once per
                // appended row — a rebuild used to trigger up to 400 scrolls.
                onCountChanged: {
                    if (autoScroll.checked && !root.rebuilding)
                        positionViewAtEnd()
                }
            }

            // empty state
            Text {
                anchors.centerIn: parent
                visible: lineModel.count === 0
                text: root.currentTab === 2 ? "No events recorded yet."
                                            : "No matching lines."
                color: T.fgDim
                font.pixelSize: T.fsBody2
            }
        }
    }

    // ── model rebuild ──
    function rebuild() {
        var src = []
        if (currentTab === 2) {
            src = eventText === "" ? [] : eventText.split("\n")
        } else {
            var key = currentTab === 0 ? "rclone" : "plex"
            src = parsedLogs[key] || []
        }
        var f = filterField.text.trim()
        if (f !== "") {
            var fl = f.toLowerCase()
            src = src.filter(function (s) {
                return String(s).toLowerCase().indexOf(fl) !== -1
            })
        }
        if (sevFilter !== 0) {
            var sf = sevFilter
            src = src.filter(function (s) {
                return sevMatch(s, sf)
            })
        }
        const MAX = 400
        if (src.length > MAX)
            src = src.slice(src.length - MAX)

        // Unchanged view → skip the clear+append entirely (polls re-send the
        // same tail every few seconds).
        var sig = currentTab + "|" + sevFilter + "|" + f + "|" + src.length
                  + "|" + (src.length ? String(src[src.length - 1]) : "")
        if (sig === lastSig && lineModel.count === src.length) return
        lastSig = sig
        dirty = false
        rebuilding = true
        lineModel.clear()
        for (var i = 0; i < src.length; i++) {
            var s = String(src[i])
            lineModel.append({ lineText: s, lineColorRole: lineColor(s) })
        }
        rebuilding = false
        if (autoScroll.checked) logList.positionViewAtEnd()
    }
    property bool rebuilding: false
    property bool dirty: false
    property string lastSig: ""

    // While paused, incoming data does NOT rebuild the model — the view is
    // frozen exactly as the user left it. Resuming (LIVE) rebuilds.
    // Hidden page or other tab's data → just mark dirty; rebuild when shown.
    function dataChanged(tabs) {
        if (livePaused) return
        if (!visible || tabs.indexOf(currentTab) === -1) { dirty = true; return }
        rebuild()
    }
    onLogsJsonChanged: dataChanged([0, 1])
    onEventTextChanged: dataChanged([2])
    onVisibleChanged: if (visible && dirty && !livePaused) rebuild()
    onCurrentTabChanged: rebuild()
    Component.onCompleted: rebuild()

    Connections {
        target: filterField
        function onTextChanged() { rebuildTimer.restart() }
    }
    Timer {
        id: rebuildTimer
        interval: 180
        onTriggered: root.rebuild()
    }

    Timer {
        id: copiedFlash
        interval: 1300
        onTriggered: root.copied = false
    }
}
