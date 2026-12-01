import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Page {
    id: root
    objectName: "librariesPage"

    property string statusJson: "{}"
    property string busyJson: "{}"
    property string linksJson: "[]"

    readonly property var st: {
        var d = {}
        try { d = JSON.parse(statusJson) } catch (e) {}
        return d
    }
    readonly property var busy: {
        var d = {}
        try { d = JSON.parse(busyJson) } catch (e) {}
        return d
    }
    readonly property var libs: root.st.libraries || []

    // ── quick links (user-managed shortcuts) ─────────────────────────
    readonly property var parsedLinks: {
        var d = []
        try { d = JSON.parse(linksJson) } catch (e) {}
        return Array.isArray(d) ? d : []
    }
    // Local working copy; every mutation replaces the array so all
    // bindings (Flow repeaters, duplicate checks) re-evaluate.
    property var links: []
    onParsedLinksChanged: root.syncLinks()
    Component.onCompleted: root.syncLinks()

    function syncLinks() {
        root.links = root.parsedLinks.slice()
    }

    function persistLinks() {
        backend.saveLinks(JSON.stringify(root.links))
        // The linksChanged echo re-syncs `links` with the validated copy.
    }

    function addLink(entry) {
        var arr = root.links.slice()
        arr.push(entry)
        root.links = arr
        root.persistLinks()
    }

    function updateLink(i, entry) {
        if (i < 0 || i >= root.links.length) return
        var arr = root.links.slice()
        arr[i] = entry
        root.links = arr
        root.persistLinks()
    }

    function removeLink(i) {
        if (i < 0 || i >= root.links.length) return
        var arr = root.links.slice()
        arr.splice(i, 1)
        root.links = arr
        root.persistLinks()
    }

    function moveLink(i, delta) {
        var j = i + delta
        if (i < 0 || i >= root.links.length || j < 0 || j >= root.links.length) return
        var arr = root.links.slice()
        var tmp = arr[i]
        arr[i] = arr[j]
        arr[j] = tmp
        root.links = arr
        root.persistLinks()
    }

    function openLinkDialog(i) {
        var known = i >= 0 && i < root.links.length
        var entry = known ? root.links[i] : {}
        linkDialog.editIndex = known ? i : -1
        // ids are lexically scoped in this file — NOT properties of linkDialog
        nameField.text = String(entry.name || "")
        urlField.text = String(entry.url || "")
        iconField.text = String(entry.icon || "🔗")
        linkDialog.open()
    }

    function closeLinkDialog() {
        linkDialog.close()
    }

    // ── library section management ───────────────────────────────────
    // lib may be a real section object (edit/remove) or null/{} (create).
    function openLibDialog(lib) {
        var known = !!lib && String(lib.key || "") !== ""
        libDialog.editingKey = known ? String(lib.key) : ""
        libNameField.text = known ? String(lib.title || "") : ""
        libLangField.text = known ? (String(lib.language || "") || "en-US")
                                  : "en-US"
        libNewPathField.text = ""
        libDialog.typeIdx = 0
        var orig = (known && Array.isArray(lib.paths))
                   ? lib.paths.filter(function (p) { return String(p) !== "" })
                   : []
        libDialog.origPaths = orig
        libDialog.draftPaths = orig.slice()
        libDialog.open()
    }

    function closeLibDialog() {
        libDialog.close()
    }

    // Test hook: fill the create/edit form programmatically. Goes through
    // addPendingFolder() like a user, so validation runs identically.
    function fillLibDraft(name, newPath, typeIdx) {
        libNameField.text = String(name || "")
        if (typeIdx >= 0 && typeIdx < libDialog.typeNames.length)
            libDialog.typeIdx = typeIdx
        libNewPathField.text = String(newPath || "")
        if (String(newPath || "") !== "")
            libDialog.addPendingFolder()
    }

    function submitLibDialog() {
        libDialog.submit()
    }

    function askRemoveLibrary(lib) {
        if (!lib || String(lib.key || "") === "") return
        rmDialog.rmTitle = String(lib.title || "")
        rmDialog.rmKey = String(lib.key || "")
        rmDialog.open()
    }

    function closeRemoveDialog() {
        rmDialog.close()
    }

    // ── section filtering + totals ───────────────────────────────────
    readonly property var filteredLibs: {
        var q = searchField.text.trim().toLowerCase()
        if (q === "") return root.libs
        return root.libs.filter(function (l) {
            var paths = Array.isArray(l.paths) ? l.paths.join(" ") : ""
            var hay = (String(l.title || "") + " " + String(l.type || "")
                       + " " + paths).toLowerCase()
            return hay.indexOf(q) !== -1
        })
    }
    readonly property int totalItems: {
        var t = 0
        for (var i = 0; i < root.libs.length; i++)
            t += Number(root.libs[i].count || 0)
        return t
    }

    function iconFor(type) {
        if (type === "movie") return "🎬"
        if (type === "show") return "📺"
        if (type === "artist") return "🎵"
        if (type === "photo") return "🖼"
        return "📁"
    }

    // Tiny square glyph button (used by the link tiles' hover toolbar).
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

    background: null
    padding: 14

    ColumnLayout {
        anchors.fill: parent
        spacing: 12

        // ── Header row ──
        RowLayout {
            Layout.fillWidth: true
            spacing: 12

            Text {
                text: "LIBRARY"
                color: T.fg
                font.pixelSize: T.fsDisplay
                font.bold: true
                font.letterSpacing: T.lsTitle
            }
            Text {
                text: root.libs.length + " sections · "
                      + root.totalItems.toLocaleString() + " items"
                color: T.fgDim
                font.family: T.fontMono
                font.pixelSize: T.fsCap
            }
            Item { Layout.fillWidth: true }

            TextField {
                id: searchField
                Layout.preferredWidth: 175
                placeholderText: "Filter sections…"
                placeholderTextColor: T.fgDim
                selectByMouse: true
                font.pixelSize: T.fsCap
                font.family: T.fontUI
                color: T.fg
                leftPadding: 10
                rightPadding: 10
                topPadding: 6
                bottomPadding: 6
                background: Rectangle {
                    radius: T.radiusCtl
                    color: "#0DFFFFFF"
                    border.color: searchField.activeFocus
                                  ? Qt.alpha(T.accent, 0.55)
                                  : T.glassBorder
                    Behavior on border.color { ColorAnimation { duration: 120 } }
                }
                Keys.onEscapePressed: searchField.text = ""
            }

            Text {
                text: (root.st.plex || {}).reachable ? "" : "PLEX API UNREACHABLE — counts may be stale"
                color: T.warning
                font.family: T.fontMono
                font.pixelSize: T.fsMicro
            }

            GlowButton {
                text: "Scan All"
                kind: "accent"
                showBusy: root.busy.scan === true
                enabled: !root.busy.scan && (root.st.plex || {}).running === true
                onClicked: backend.requestAction("scan_all")
            }

            GlowButton {
                text: "+ Add Library"
                kind: "primary"
                enabled: !root.busy.scan && !root.busy.plex
                         && (root.st.plex || {}).running === true
                onClicked: root.openLibDialog(null)
            }
        }

        // ── Quick links ──
        Card {
            Layout.fillWidth: true
            autoHeight: true
            title: "QUICK LINKS"

            ColumnLayout {
                anchors.left: parent.left
                anchors.right: parent.right
                spacing: 8

                Flow {
                    Layout.fillWidth: true
                    spacing: 8

                    Repeater {
                        model: root.links
                        delegate: linkTileComp
                    }

                    // add-tile (always last)
                    Rectangle {
                        width: 112
                        height: 38
                        radius: 10
                        color: addMa.containsMouse ? T.glassHover : "transparent"
                        border.color: addMa.containsMouse
                                      ? Qt.alpha(T.accent, 0.6)
                                      : T.glassBorder
                        border.width: 1
                        Behavior on color { ColorAnimation { duration: 120 } }
                        Behavior on border.color { ColorAnimation { duration: 120 } }
                        Text {
                            anchors.centerIn: parent
                            text: "＋ ADD LINK"
                            color: addMa.containsMouse ? T.accent : T.fgDim
                            font.pixelSize: T.fsCap
                            font.bold: true
                            font.letterSpacing: T.lsMicro
                        }
                        MouseArea {
                            id: addMa
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.openLinkDialog(-1)
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    visible: root.links.length === 0
                    text: "No links yet — add shortcuts to Plex Web, *arr apps, or media folders."
                    color: T.fgDim
                    font.pixelSize: T.fsCap
                    wrapMode: Text.WordWrap
                }
            }
        }

        // ── Sections grid ──
        Card {
            Layout.fillWidth: true
            Layout.fillHeight: true

            GridView {
                id: grid
                anchors.fill: parent
                clip: true
                cellWidth: Math.floor(width / Math.max(1, Math.floor(width / 240)))
                cellHeight: 128
                model: root.filteredLibs.length

                ScrollBar.vertical: ScrollBar {
                    policy: ScrollBar.AsNeeded
                    contentItem: Rectangle {
                        implicitWidth: 6
                        radius: 3
                        color: Qt.alpha(T.accent, 0.35)
                    }
                }

                delegate: Item {
                    id: libCell
                    required property int index
                    readonly property var lib: root.filteredLibs[libCell.index] || {}

                    // Real data only — everything below comes straight from the
                    // Plex /library/sections payload (no synthesized values).
                    readonly property string libPath: {
                        var p = libCell.lib.paths
                        return (Array.isArray(p) && p.length > 0) ? String(p[0]) : ""
                    }
                    readonly property bool onMount: {
                        var mp = String(((root.st.mount || {}).path) || "")
                        var lp = libCell.libPath
                        if (mp === "" || lp === "") return false
                        var a = mp.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase()
                        var b = lp.replace(/\\/g, "/").toLowerCase()
                        return b === a || b.indexOf(a + "/") === 0
                    }
                    readonly property color mountDotColor: {
                        if (!libCell.onMount) return T.purple
                        var hs = String(((root.st.health || {}).state) || "unknown")
                        if (hs === "ok") return T.success
                        if (hs === "disconnected" || hs === "unknown") return T.danger
                        return T.warning
                    }
                    readonly property string scannedAgo: {
                        var ms = Number(libCell.lib.last_scanned || 0)
                        if (ms <= 0) return "never scanned"
                        var diff = Date.now() - ms
                        if (diff < 0) diff = 0
                        var m = Math.floor(diff / 60000)
                        if (m < 1) return "scanned just now"
                        if (m < 60) return "scanned " + m + "m ago"
                        var h = Math.floor(m / 60)
                        if (h < 48) return "scanned " + h + "h ago"
                        return "scanned " + Math.floor(h / 24) + "d ago"
                    }

                    width: grid.cellWidth
                    height: grid.cellHeight

                    Rectangle {
                        id: libCard
                        anchors.fill: parent
                        anchors.margins: 5
                        radius: 10
                        color: libMa.containsMouse ? T.glassHover : "#0DFFFFFF"
                        border.color: libMa.containsMouse
                                      ? Qt.alpha(T.accent, 0.5)
                                      : T.glassBorder
                        border.width: 1
                        Behavior on color { ColorAnimation { duration: 120 } }
                        Behavior on border.color { ColorAnimation { duration: 120 } }

                        MouseArea {
                            id: libMa
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: backend.scanLibrary(String(libCell.lib.key))
                        }

                        ColumnLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 12
                            anchors.topMargin: 8
                            anchors.bottomMargin: 8
                            spacing: 8

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 12

                                Text {
                                    text: root.iconFor(libCell.lib.type)
                                    font.pixelSize: 26
                                }

                                ColumnLayout {
                                    spacing: 2
                                    Layout.fillWidth: true
                                    Text {
                                        text: libCell.lib.title || "---"
                                        color: T.fg
                                        font.pixelSize: T.fsBody2
                                        font.bold: true
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                    Text {
                                        text: String(libCell.lib.type || "?")
                                        color: T.fgDim
                                        font.family: T.fontMono
                                        font.pixelSize: T.fsMicro
                                        font.letterSpacing: T.lsMicro
                                    }
                                }

                                Item { Layout.fillWidth: true }

                                // Card actions — hover reveal, constant footprint:
                                // open in Plex Web · edit · remove
                                Row {
                                    spacing: 4
                                    opacity: libMa.containsMouse ? 1 : 0
                                    Behavior on opacity { NumberAnimation { duration: 130 } }

                                    LinkIconButton {
                                        glyph: "↗"
                                        onActivated: backend.openLibrary(
                                                         String(libCell.lib.key))
                                    }
                                    LinkIconButton {
                                        glyph: "✎"
                                        enabled: !root.busy.scan && !root.busy.plex
                                        onActivated: root.openLibDialog(libCell.lib)
                                    }
                                    LinkIconButton {
                                        glyph: "✕"
                                        danger: true
                                        enabled: !root.busy.scan && !root.busy.plex
                                        onActivated: root.askRemoveLibrary(libCell.lib)
                                    }
                                }

                                Rectangle {
                                    radius: 8
                                    color: Qt.alpha(T.accent, 0.12)
                                    border.color: Qt.alpha(T.accent, 0.35)
                                    implicitWidth: countTxt.width + 16
                                    implicitHeight: 20
                                    Text {
                                        id: countTxt
                                        anchors.centerIn: parent
                                        // null = Plex didn't answer the count lookup: say so, never "0"
                        text: (libCell.lib.count === null || libCell.lib.count === undefined)
                              ? "—" : Number(libCell.lib.count).toLocaleString()
                                        color: T.accent
                                        font.family: T.fontMono
                                        font.pixelSize: T.fsCap
                                        font.bold: true
                                    }
                                }
                            }

                            // Second row — real per-library data straight from
                            // the Plex payload: storage path, mount membership,
                            // last scan time. Nothing synthesized.
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Rectangle {
                                    width: 7
                                    height: 7
                                    radius: 3.5
                                    color: libCell.mountDotColor
                                    ToolTip.visible: libMa.containsMouse
                                    ToolTip.text: libCell.onMount
                                        ? "On the media mount — follows mount health"
                                        : "Outside the media mount"
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: libCell.libPath !== ""
                                          ? libCell.libPath
                                          : "no path reported by Plex"
                                    color: libCell.libPath !== "" ? T.fgMuted : T.fgDim
                                    font.family: T.fontMono
                                    font.pixelSize: T.fsMicro
                                    elide: Text.ElideRight
                                    ToolTip.visible: libMa.containsMouse && libCell.libPath !== ""
                                    ToolTip.text: libCell.libPath
                                }

                                Text {
                                    text: libCell.scannedAgo
                                    color: T.fgDim
                                    font.family: T.fontMono
                                    font.pixelSize: T.fsMicro
                                }
                            }
                        }
                    }
                }
            }

            // empty states
            Column {
                anchors.centerIn: parent
                spacing: 12
                visible: root.libs.length === 0

                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: (root.st.plex || {}).running
                          ? "No libraries reported yet…"
                          : "Plex Media Server is not running"
                    color: T.fgDim
                    font.pixelSize: T.fsBody
                    font.letterSpacing: T.lsMicro
                }
                Text {
                    id: emptyAddCta
                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: (root.st.plex || {}).running === true
                             && root.busy.scan !== true
                    text: "＋ ADD LIBRARY"
                    color: addCtaMa.containsMouse ? T.accent : T.fgMuted
                    font.pixelSize: T.fsCap
                    font.bold: true
                    font.letterSpacing: T.lsMicro

                    MouseArea {
                        id: addCtaMa
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.openLibDialog(null)
                    }
                }
            }
            Text {
                anchors.centerIn: parent
                visible: root.libs.length > 0 && root.filteredLibs.length === 0
                text: "No sections match \"" + searchField.text.trim() + "\""
                color: T.fgDim
                font.pixelSize: T.fsBody
                font.letterSpacing: T.lsMicro
            }
        }
    }

    // ── link tile template ───────────────────────────────────────────
    Component {
        id: linkTileComp

        Rectangle {
            id: ltile
            required property int index
            required property var modelData
            readonly property string lUrl: String(modelData.url || "")
            readonly property bool isEditing: linkDialog.visible
                                              && linkDialog.editIndex === ltile.index

            // constant width: reserves room for the hover toolbar so tiles
            // never reflow the Flow when buttons fade in
            width: 12 + tileRow.implicitWidth + 8 + 116
            height: 38
            radius: 10
            color: ltileMa.containsMouse || ltile.isEditing ? T.glassHover : "#0DFFFFFF"
            border.color: ltile.isEditing
                          ? Qt.alpha(T.accent, 0.55)
                          : (ltileMa.containsMouse ? T.glassBorderStrong : T.glassBorder)
            border.width: 1
            Behavior on color { ColorAnimation { duration: 120 } }
            Behavior on border.color { ColorAnimation { duration: 120 } }

            MouseArea {
                id: ltileMa
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: backend.openLink(ltile.lUrl)
            }

            Row {
                id: tileRow
                anchors.left: parent.left
                anchors.leftMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8

                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: String(ltile.modelData.icon || "🔗")
                    font.pixelSize: T.fsH
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: String(ltile.modelData.name || "")
                    color: T.fg
                    font.pixelSize: T.fsBody2
                    font.bold: true
                    elide: Text.ElideRight
                    width: Math.min(implicitWidth, 170)
                }
            }

            Row {
                anchors.right: parent.right
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                spacing: 4
                opacity: ltileMa.containsMouse ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 130 } }

                LinkIconButton {
                    glyph: "◀"
                    enabled: ltile.index > 0
                    onActivated: root.moveLink(ltile.index, -1)
                }
                LinkIconButton {
                    glyph: "▶"
                    enabled: ltile.index < root.links.length - 1
                    onActivated: root.moveLink(ltile.index, 1)
                }
                LinkIconButton {
                    glyph: "✎"
                    onActivated: root.openLinkDialog(ltile.index)
                }
                LinkIconButton {
                    glyph: "✕"
                    danger: true
                    onActivated: root.removeLink(ltile.index)
                }
            }
        }
    }

    // ── add / edit dialog ────────────────────────────────────────────
    Popup {
        id: linkDialog
        objectName: "linkDialog"

        parent: Overlay.overlay
        anchors.centerIn: parent
        width: 450
        modal: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: 18

        property int editIndex: -1
        readonly property bool editing: editIndex >= 0 && editIndex < root.links.length
        readonly property string urlVal: urlField.text.trim()

        readonly property bool nameOk: nameField.text.trim().length >= 1
                                       && nameField.text.trim().length <= 60
        readonly property bool urlOk: /^(https?:\/\/\S+|file:\/\/\/\S+|[a-zA-Z]:[\\\/].+|\\\\.+)$/.test(urlVal)
        readonly property bool dupFree: {
            var u = urlField.text.trim().toLowerCase()
            if (u === "") return true
            for (var i = 0; i < root.links.length; i++) {
                if (i === editIndex) continue
                if (String((root.links[i] || {}).url || "").trim().toLowerCase() === u)
                    return false
            }
            return true
        }
        readonly property bool canSave: nameOk && urlOk && dupFree

        function saveDraft() {
            if (!canSave) return
            var entry = {
                name: nameField.text.trim(),
                url: urlField.text.trim(),
                icon: iconField.text.trim() || "🔗"
            }
            if (editing) root.updateLink(editIndex, entry)
            else root.addLink(entry)
            close()
        }

        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 150 }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: 170; easing.type: Easing.OutCubic }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; to: 0; duration: 120 }
        }

        background: Rectangle {
            radius: 14
            color: T.bgDialog
            border.color: T.glassBorderStrong
            border.width: 1
            // NOTE (2026-08-28): MultiEffect drop-shadow removed here and on
            // every other page — see Card.qml. MultiEffect's GPU shader path
            // is the prime suspect in the qwindows.dll stack-overflow
            // crashes. Do NOT re-add without a long crash-free run.
        }

        contentItem: ColumnLayout {
            spacing: 12

            Text {
                text: linkDialog.editing ? "EDIT LINK" : "ADD LINK"
                color: T.accent
                font.pixelSize: T.fsBody2
                font.bold: true
                font.letterSpacing: T.lsTitle
            }

            ColumnLayout {
                spacing: 4
                Text {
                    text: "NAME"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                TextField {
                    id: nameField
                    Layout.fillWidth: true
                    placeholderText: "e.g. Overseerr"
                    placeholderTextColor: T.fgDim
                    maximumLength: 60
                    selectByMouse: true
                    font.pixelSize: T.fsBody2
                    color: T.fg
                    leftPadding: 10
                    rightPadding: 10
                    topPadding: 7
                    bottomPadding: 7
                    background: Rectangle {
                        radius: T.radiusCtl
                        color: "#0DFFFFFF"
                        border.color: nameField.activeFocus
                                      ? Qt.alpha(T.accent, 0.55)
                                      : T.glassBorderStrong
                    }
                }
            }

            ColumnLayout {
                spacing: 4
                Text {
                    text: "URL OR PATH"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                TextField {
                    id: urlField
                    Layout.fillWidth: true
                    placeholderText: "https://…  ·  file:///…  ·  D:\\folder"
                    placeholderTextColor: T.fgDim
                    maximumLength: 500
                    selectByMouse: true
                    font.pixelSize: T.fsBody2
                    font.family: T.fontMono
                    color: T.fg
                    leftPadding: 10
                    rightPadding: 10
                    topPadding: 7
                    bottomPadding: 7
                    background: Rectangle {
                        radius: T.radiusCtl
                        color: "#0DFFFFFF"
                        border.color: urlField.activeFocus
                                      ? Qt.alpha(T.accent, 0.55)
                                      : ((urlField.text.trim() !== "" && !linkDialog.urlOk)
                                         ? Qt.alpha(T.danger, 0.55)
                                         : T.glassBorderStrong)
                    }
                }
                Text {
                    Layout.fillWidth: true
                    visible: urlField.text.trim() !== "" && !linkDialog.urlOk
                    text: "Must be http(s)://, file:/// , a drive path, or \\\\server share"
                    color: T.danger
                    font.pixelSize: T.fsMicro
                    wrapMode: Text.WordWrap
                }
                Text {
                    Layout.fillWidth: true
                    visible: linkDialog.urlOk && !linkDialog.dupFree
                    text: "Another link already uses this URL"
                    color: T.warning
                    font.pixelSize: T.fsMicro
                }
            }

            ColumnLayout {
                spacing: 4
                Text {
                    text: "ICON"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                RowLayout {
                    spacing: 8
                    Layout.fillWidth: true

                    TextField {
                        id: iconField
                        Layout.preferredWidth: 56
                        maximumLength: 8
                        horizontalAlignment: TextInput.AlignHCenter
                        selectByMouse: true
                        font.pixelSize: T.fsDisplay
                        color: T.fg
                        topPadding: 6
                        bottomPadding: 6
                        background: Rectangle {
                            radius: T.radiusCtl
                            color: "#0DFFFFFF"
                            border.color: iconField.activeFocus
                                          ? Qt.alpha(T.accent, 0.55)
                                          : T.glassBorderStrong
                        }
                    }

                    Flow {
                        Layout.fillWidth: true
                        spacing: 4

                        Repeater {
                            model: ["🔗", "▶", "📁", "🎬", "📺", "🎵", "🌐", "⭐", "🚀", "💬", "☁"]

                            Rectangle {
                                required property int index
                                required property var modelData
                                width: 28
                                height: 28
                                radius: 7
                                color: iconField.text === modelData ? T.glassActive : T.glass
                                border.color: iconField.text === modelData
                                              ? T.accent : T.glassBorder
                                border.width: 1
                                Behavior on border.color { ColorAnimation { duration: 110 } }
                                Text {
                                    anchors.centerIn: parent
                                    text: parent.modelData
                                    font.pixelSize: T.fsH
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: iconField.text = parent.modelData
                                }
                            }
                        }
                    }
                }
            }

            // footer
            RowLayout {
                spacing: 10
                Layout.topMargin: 4

                Text {
                    visible: !linkDialog.canSave
                             && (nameField.text.trim() !== "" || linkDialog.urlVal !== "")
                    text: !linkDialog.nameOk ? "Name is required"
                          : !linkDialog.urlOk ? "URL is invalid"
                          : "Duplicate URL"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                }
                Item { Layout.fillWidth: true }

                GlowButton {
                    text: "Cancel"
                    kind: "ghost"
                    onClicked: linkDialog.close()
                }
                GlowButton {
                    text: linkDialog.editing ? "Save Changes" : "Add Link"
                    kind: "primary"
                    enabled: linkDialog.canSave
                    onClicked: linkDialog.saveDraft()
                }
            }
        }
    }

    // ── add / edit library section ───────────────────────────────────
    // Talks to Plex through backend.addLibrary/updateLibrary only. Edits
    // carry the full replacement folder list (the API has no delta call).
    Popup {
        id: libDialog
        objectName: "libDialog"

        parent: Overlay.overlay
        anchors.centerIn: parent
        width: 470
        modal: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: 18

        property string editingKey: ""
        readonly property bool editing: editingKey !== ""
        property int typeIdx: 0
        readonly property var typeNames: [
            { t: "movie", label: "🎬 MOVIES" },
            { t: "show", label: "📺 TV SHOWS" },
            { t: "artist", label: "🎵 MUSIC" },
            { t: "photo", label: "🖼 PHOTOS" }
        ]
        property var origPaths: []
        property var draftPaths: []

        readonly property string newPathVal: libNewPathField.text.trim()
        readonly property bool pathShapeOk:
            /^(?:[a-zA-Z]:[\\\/].+|\/.+|\\\\.+)$/.test(newPathVal)
        readonly property bool dupInDrafts: {
            var n = ""
            for (var i = 0; i < draftPaths.length; i++) {
                n = String(draftPaths[i]).toLowerCase()
                for (var j = i + 1; j < draftPaths.length; j++)
                    if (String(draftPaths[j]).toLowerCase() === n) return true
            }
            return false
        }
        readonly property bool draftsValid: {
            var any = false
            for (var i = 0; i < draftPaths.length; i++)
                if (String(draftPaths[i]).trim() !== "") any = true
            return any && !dupInDrafts
        }
        readonly property bool nameOk: libNameField.text.trim().length >= 1
                                       && libNameField.text.trim().length <= 60
        readonly property bool dirty: {
            if (!editing) return true
            if (libNameField.text.trim() !== String(rootLibTitle(editingKey)))
                return true
            if (draftPaths.length !== origPaths.length) return true
            for (var i = 0; i < origPaths.length; i++)
                if (draftPaths.indexOf(origPaths[i]) === -1) return true
            return false
        }
        readonly property bool canSave: editing
                                        ? (draftsValid && dirty)
                                        : (nameOk && draftsValid)

        function rootLibTitle(key) {
            for (var i = 0; i < root.libs.length; i++)
                if (String(root.libs[i].key || "") === key)
                    return String(root.libs[i].title || "")
            return ""
        }

        function addPendingFolder() {
            var p = libNewPathField.text.trim()
            if (!pathShapeOk) return
            for (var i = 0; i < draftPaths.length; i++)
                if (String(draftPaths[i]).toLowerCase() === p.toLowerCase())
                    return
            var arr = draftPaths.slice()
            arr.push(p)
            draftPaths = arr
            libNewPathField.text = ""
        }

        function dropDraftFolder(i) {
            if (i < 0 || i >= draftPaths.length || draftPaths.length <= 1) return
            var arr = draftPaths.slice()
            arr.splice(i, 1)
            draftPaths = arr
        }

        function submit() {
            if (!canSave) return
            if (root.busy.scan === true || root.busy.plex === true) return
            if (editing) {
                var adds = [], removes = []
                for (var i = 0; i < draftPaths.length; i++)
                    if (origPaths.indexOf(draftPaths[i]) === -1)
                        adds.push(draftPaths[i])
                for (var j = 0; j < origPaths.length; j++)
                    if (draftPaths.indexOf(origPaths[j]) === -1)
                        removes.push(origPaths[j])
                backend.updateLibrary(JSON.stringify({
                    key: editingKey,
                    name: libNameField.text.trim(),
                    add_paths: adds,
                    remove_paths: removes
                }))
            } else {
                // Send EVERY folder (was: only the first, the rest dropped).
                var paths = []
                for (var k = 0; k < draftPaths.length; k++)
                    if (String(draftPaths[k]).trim() !== "")
                        paths.push(String(draftPaths[k]).trim())
                backend.addLibrary(JSON.stringify({
                    name: libNameField.text.trim(),
                    type: typeNames[typeIdx].t,
                    paths: paths,
                    path: paths.length > 0 ? paths[0] : "",
                    language: libLangField.text.trim() || "en-US"
                }))
            }
            close()
        }

        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 150 }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: 170; easing.type: Easing.OutCubic }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; to: 0; duration: 120 }
        }

        background: Rectangle {
            radius: 14
            color: T.bgDialog
            border.color: T.glassBorderStrong
            border.width: 1
            // NOTE (2026-08-28): MultiEffect drop-shadow removed here and on
            // every other page — see Card.qml. MultiEffect's GPU shader path
            // is the prime suspect in the qwindows.dll stack-overflow
            // crashes. Do NOT re-add without a long crash-free run.
        }

        contentItem: ColumnLayout {
            id: libPanel
            objectName: "libDialogPanel"
            // mirrored for the offscreen test harness (Popup itself is not
            // part of the visual item tree)
            readonly property bool dlgEditing: libDialog.editing
            readonly property bool dlgCanSave: libDialog.canSave

            spacing: 12

            Text {
                text: libDialog.editing ? "EDIT LIBRARY" : "ADD LIBRARY"
                color: T.accent
                font.pixelSize: T.fsBody2
                font.bold: true
                font.letterSpacing: T.lsTitle
            }

            // NAME
            ColumnLayout {
                spacing: 4
                Layout.fillWidth: true
                Text {
                    text: "NAME"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                TextField {
                    id: libNameField
                    Layout.fillWidth: true
                    placeholderText: "e.g. Movies 4K"
                    placeholderTextColor: T.fgDim
                    maximumLength: 60
                    selectByMouse: true
                    font.pixelSize: T.fsBody2
                    color: T.fg
                    leftPadding: 10
                    rightPadding: 10
                    topPadding: 7
                    bottomPadding: 7
                    background: Rectangle {
                        radius: T.radiusCtl
                        color: "#0DFFFFFF"
                        border.color: libNameField.activeFocus
                                      ? Qt.alpha(T.accent, 0.55)
                                      : T.glassBorderStrong
                    }
                }
            }

            // TYPE — fixed once created, so only offered in create mode
            ColumnLayout {
                spacing: 4
                Layout.fillWidth: true
                visible: !libDialog.editing
                Text {
                    text: "TYPE"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                Row {
                    spacing: 6

                    Repeater {
                        model: libDialog.typeNames

                        delegate: Rectangle {
                            required property int index
                            required property var modelData
                            width: typeLbl.implicitWidth + 20
                            height: 28
                            radius: 7
                            color: libDialog.typeIdx === index ? T.bgActive
                                                               : T.glass
                            border.color: libDialog.typeIdx === index
                                          ? Qt.alpha(T.accent, 0.55)
                                          : T.glassBorder
                            border.width: 1
                            Behavior on border.color { ColorAnimation { duration: 110 } }
                            Text {
                                id: typeLbl
                                anchors.centerIn: parent
                                text: parent.modelData.label
                                color: libDialog.typeIdx === parent.index
                                       ? T.fg : T.fgDim
                                font.pixelSize: T.fsMicro
                                font.bold: true
                                font.letterSpacing: T.lsMicro
                            }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: libDialog.typeIdx = parent.index
                            }
                        }
                    }
                }
            }
            Text {
                Layout.fillWidth: true
                visible: libDialog.editing
                text: "Type and metadata agent are fixed after creation."
                color: T.fgDim
                font.pixelSize: T.fsMicro
                wrapMode: Text.WordWrap
            }

            // FOLDERS — full replacement list, edited row by row
            ColumnLayout {
                spacing: 4
                Layout.fillWidth: true
                Text {
                    text: "FOLDERS"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }

                Repeater {
                    model: libDialog.draftPaths

                    delegate: RowLayout {
                        id: draftRow
                        required property int index
                        required property var modelData
                        Layout.fillWidth: true
                        spacing: 6

                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: pathTxt.implicitHeight + 12
                            radius: T.radiusCtl
                            color: "#0DFFFFFF"
                            border.color: T.glassBorder
                            Text {
                                id: pathTxt
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: 6
                                text: String(draftRow.modelData)
                                color: T.fgMuted
                                font.family: T.fontMono
                                font.pixelSize: T.fsCap
                                elide: Text.ElideMiddle
                            }
                        }
                        LinkIconButton {
                            glyph: "✕"
                            danger: true
                            enabled: libDialog.draftPaths.length > 1
                            onActivated: libDialog.dropDraftFolder(draftRow.index)
                        }
                    }
                }
                Text {
                    Layout.fillWidth: true
                    visible: libDialog.dupInDrafts
                    text: "Duplicate folder path"
                    color: T.warning
                    font.pixelSize: T.fsMicro
                }

                RowLayout {
                    spacing: 6
                    Layout.fillWidth: true

                    TextField {
                        id: libNewPathField
                        Layout.fillWidth: true
                        placeholderText: "Add folder — e.g. M:\\PLEX\\media-mount\\Movies"
                        placeholderTextColor: T.fgDim
                        selectByMouse: true
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        color: T.fg
                        leftPadding: 10
                        rightPadding: 10
                        topPadding: 7
                        bottomPadding: 7
                        background: Rectangle {
                            radius: T.radiusCtl
                            color: "#0DFFFFFF"
                            border.color: libNewPathField.activeFocus
                                          ? Qt.alpha(T.accent, 0.55)
                                          : ((libNewPathField.text.trim() !== ""
                                              && !libDialog.pathShapeOk)
                                             ? Qt.alpha(T.danger, 0.55)
                                             : T.glassBorderStrong)
                        }
                        Keys.onReturnPressed: libDialog.addPendingFolder()
                        Keys.onEnterPressed: libDialog.addPendingFolder()
                    }
                    GlowButton {
                        text: "Add Folder"
                        kind: "ghost"
                        enabled: libDialog.pathShapeOk
                        onClicked: libDialog.addPendingFolder()
                    }
                }
                Text {
                    Layout.fillWidth: true
                    visible: libNewPathField.text.trim() !== ""
                             && !libDialog.pathShapeOk
                    text: "Enter an absolute folder path"
                    color: T.danger
                    font.pixelSize: T.fsMicro
                }
            }

            // LANGUAGE — create mode only
            ColumnLayout {
                spacing: 4
                Layout.fillWidth: true
                visible: !libDialog.editing
                Text {
                    text: "METADATA LANGUAGE"
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    font.bold: true
                    font.letterSpacing: T.lsLabel
                }
                TextField {
                    id: libLangField
                    Layout.preferredWidth: 160
                    Layout.alignment: Qt.AlignLeft
                    placeholderText: "en-US"
                    placeholderTextColor: T.fgDim
                    maximumLength: 12
                    selectByMouse: true
                    font.family: T.fontMono
                    font.pixelSize: T.fsCap
                    color: T.fg
                    leftPadding: 10
                    rightPadding: 10
                    topPadding: 7
                    bottomPadding: 7
                    background: Rectangle {
                        radius: T.radiusCtl
                        color: "#0DFFFFFF"
                        border.color: libLangField.activeFocus
                                      ? Qt.alpha(T.accent, 0.55)
                                      : T.glassBorderStrong
                    }
                }
            }

            // footer
            RowLayout {
                spacing: 10
                Layout.topMargin: 4
                Layout.fillWidth: true

                Text {
                    Layout.fillWidth: true
                    visible: !libDialog.canSave
                             && (libNameField.text !== "" || libDialog.newPathVal !== "")
                    text: libDialog.editing
                          ? (libDialog.dirty ? "A library needs at least one folder"
                                             : "No changes to save")
                          : (!libDialog.nameOk ? "Name is required"
                          : "At least one folder path is required")
                    color: T.fgDim
                    font.pixelSize: T.fsMicro
                    wrapMode: Text.WordWrap
                }
                Item { Layout.fillWidth: true }

                GlowButton {
                    text: "Cancel"
                    kind: "ghost"
                    onClicked: libDialog.close()
                }
                GlowButton {
                    text: libDialog.editing ? "Save Changes" : "Create Library"
                    kind: "primary"
                    showBusy: root.busy.scan === true
                    enabled: libDialog.canSave && root.busy.scan !== true
                    onClicked: libDialog.submit()
                }
            }
        }
    }

    // ── remove-library confirmation ──────────────────────────────────
    Popup {
        id: rmDialog
        objectName: "removeConfirm"

        parent: Overlay.overlay
        anchors.centerIn: parent
        width: 430
        modal: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: 18

        property string rmTitle: ""
        property string rmKey: ""

        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 150 }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: 170; easing.type: Easing.OutCubic }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; to: 0; duration: 120 }
        }

        background: Rectangle {
            radius: 14
            color: T.bgDialog
            border.color: Qt.alpha(T.danger, 0.45)
            border.width: 1
            // NOTE (2026-08-28): MultiEffect drop-shadow removed here and on
            // every other page — see Card.qml. MultiEffect's GPU shader path
            // is the prime suspect in the qwindows.dll stack-overflow
            // crashes. Do NOT re-add without a long crash-free run.
        }

        contentItem: ColumnLayout {
            id: rmPanel
            objectName: "removePanel"
            readonly property string panelKey: rmDialog.rmKey
            spacing: 10

            Text {
                text: "REMOVE LIBRARY"
                color: T.danger
                font.pixelSize: T.fsBody2
                font.bold: true
                font.letterSpacing: T.lsTitle
            }
            Text {
                Layout.fillWidth: true
                text: "Remove \"" + rmDialog.rmTitle + "\" from Plex?"
                color: T.fg
                font.pixelSize: T.fsBody
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                text: "Its Plex metadata and watch-history entries are removed. "
                      + "Media files on disk are NOT deleted. This cannot be "
                      + "undone without a full rescan and metadata rebuild."
                color: T.warning
                font.pixelSize: T.fsCap
                wrapMode: Text.WordWrap
            }

            RowLayout {
                spacing: 10
                Layout.topMargin: 4
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }

                GlowButton {
                    text: "Cancel"
                    kind: "ghost"
                    onClicked: rmDialog.close()
                }
                GlowButton {
                    text: "Remove Library"
                    kind: "danger"
                    showBusy: root.busy.scan === true
                    enabled: rmDialog.rmKey !== "" && root.busy.scan !== true
                    onClicked: {
                        backend.removeLibrary(rmDialog.rmKey)
                        rmDialog.close()
                    }
                }
            }
        }
    }
}
