import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Page {
    id: root
    property var settingsMap: ({})
    property string versionsJson: "{}"
    property string presetsJson: "{\"presets\": [], \"active\": null}"

    readonly property var vers: {
        var d = {}
        try { d = JSON.parse(versionsJson) } catch (e) {}
        return d
    }
    readonly property var presetData: {
        var d = { presets: [], active: null }
        try { d = JSON.parse(presetsJson) } catch (e) {}
        return d && d.presets ? d : { presets: [], active: null }
    }

    background: null
    padding: 14

    // ── option sets ──
    readonly property var dirCacheOpts: ["1h", "6h", "12h", "24h", "48h", "72h", "168h"]
    readonly property var vfsModeOpts: ["minimal", "writes", "full", "off"]
    // Size/age also accept custom values (set via `lanflix cache`): a saved
    // value that is not in the menu is added to it, so Save keeps it.
    readonly property var vfsSizeBase: ["1G", "5G", "10G", "25G", "50G", "100G", "200G"]
    readonly property var vfsAgeBase: ["1h", "6h", "12h", "24h", "48h", "72h", "7d", "14d", "30d"]
    property var vfsSizeOpts: vfsSizeBase
    property var vfsAgeOpts: vfsAgeBase
    function withValue(base, v) {
        var s = String(v || "")
        return (s === "" || base.indexOf(s) >= 0) ? base : base.concat([s])
    }
    readonly property var bwOpts: ["off", "1M", "5M", "10M", "25M", "50M", "100M"]
    readonly property var bufOpts: ["8M", "16M", "32M", "64M", "128M", "256M"]

    function idxOf(arr, v) {
        var i = arr.indexOf(String(v))
        return i >= 0 ? i : arr.indexOf("24h") >= 0 ? arr.indexOf("24h")
             : arr.indexOf("16M") >= 0 ? arr.indexOf("16M")
             : arr.indexOf("10G") >= 0 ? arr.indexOf("10G")
             : arr.indexOf("off") >= 0 ? arr.indexOf("off") : 0
    }

    // Which preset (if any) the CURRENT DRAFT matches — live binding, so
    // tweaking any raw combo flips the selection to "Custom". Nothing here
    // writes settings; applying happens only through Save (validated backend).
    readonly property string draftPresetKey: {
        var list = presetData.presets || []
        for (var i = 0; i < list.length; i++) {
            var v = list[i].values || {}
            if (vfsModeOpts[vmCombo.curIndex] === String(v.vfs_cache_mode) &&
                vfsSizeOpts[vsCombo.curIndex] === String(v.vfs_cache_max_size) &&
                vfsAgeOpts[vaCombo.curIndex] === String(v.vfs_cache_max_age) &&
                dirCacheOpts[dcCombo.curIndex] === String(v.dir_cache_time) &&
                bufOpts[bfCombo.curIndex] === String(v.buffer_size))
                return list[i].key
        }
        return ""
    }

    // Fill the draft controls from a preset — preview only, nothing saved
    // until the user presses Save (which runs backend validation).
    function applyPresetToDraft(key) {
        var list = presetData.presets || []
        for (var i = 0; i < list.length; i++) {
            if (list[i].key !== key) continue
            var v = list[i].values || {}
            vmCombo.curIndex = vfsModeOpts.indexOf(String(v.vfs_cache_mode))
            vsCombo.curIndex = idxOf(vfsSizeOpts, v.vfs_cache_max_size)
            vaCombo.curIndex = idxOf(vfsAgeOpts, v.vfs_cache_max_age)
            dcCombo.curIndex = idxOf(dirCacheOpts, v.dir_cache_time)
            bfCombo.curIndex = bufOpts.indexOf(String(v.buffer_size))
            return
        }
    }

    function loadDraft() {
        pollSlider.value = Number(settingsMap.poll_interval !== undefined ? settingsMap.poll_interval : 2.5)
        ttlSpin.value = Number(settingsMap.mount_ttl !== undefined ? settingsMap.mount_ttl : 10)
        retrySpin.value = Number(settingsMap.mount_retries !== undefined ? settingsMap.mount_retries : 3)
        dcCombo.curIndex = idxOf(dirCacheOpts, settingsMap.dir_cache_time)
        vmCombo.curIndex = vfsModeOpts.indexOf(String(settingsMap.vfs_cache_mode || "minimal"))
        vfsSizeOpts = withValue(vfsSizeBase, settingsMap.vfs_cache_max_size)
        vfsAgeOpts = withValue(vfsAgeBase, settingsMap.vfs_cache_max_age)
        vsCombo.curIndex = idxOf(vfsSizeOpts, settingsMap.vfs_cache_max_size)
        vaCombo.curIndex = idxOf(vfsAgeOpts, settingsMap.vfs_cache_max_age)
        bwCombo.curIndex = bwOpts.indexOf(String(settingsMap.bwlimit || "off"))
        bfCombo.curIndex = bufOpts.indexOf(String(settingsMap.buffer_size || "16M"))
        traySwitch.checked = settingsMap.close_to_tray !== false
        notifSwitch.checked = settingsMap.notifications !== false
        mountAlertSwitch.checked = settingsMap.notify_mount !== false
        plexAlertSwitch.checked = settingsMap.notify_plex !== false
        healSwitch.checked = settingsMap.auto_heal !== false
    }
    onSettingsMapChanged: loadDraft()
    Component.onCompleted: {
        loadDraft()
        startupEnabled = backend.isStartupEnabled()
        presetsJson = backend.getPresets()
    }

    property bool startupEnabled: false

    function collect() {
        return {
            poll_interval: pollSlider.value,
            mount_ttl: ttlSpin.value,
            mount_retries: retrySpin.value,
            dir_cache_time: dirCacheOpts[dcCombo.curIndex],
            vfs_cache_mode: vfsModeOpts[vmCombo.curIndex],
            vfs_cache_max_size: vfsSizeOpts[vsCombo.curIndex],
            vfs_cache_max_age: vfsAgeOpts[vaCombo.curIndex],
            bwlimit: bwOpts[bwCombo.curIndex],
            buffer_size: bufOpts[bfCombo.curIndex],
            close_to_tray: traySwitch.checked,
            notifications: notifSwitch.checked,
            notify_mount: mountAlertSwitch.checked,
            notify_plex: plexAlertSwitch.checked,
            auto_heal: healSwitch.checked
        }
    }

    function doSave(thenRemount) {
        backend.saveSettings(collect())
        if (thenRemount === true)
            backend.requestAction("remount")
    }

    component RowLabel: Text {
        color: T.fgMuted
        font.pixelSize: T.fsCap
        font.bold: true
        font.letterSpacing: T.lsMicro
        Layout.preferredWidth: 190
        Layout.alignment: Qt.AlignVCenter
    }

    component SettingSlider: RowLayout {
        property string label: ""
        property real fromV: 0
        property real toV: 100
        property real stepV: 1
        property alias value: sli.value
        spacing: 10

        RowLabel { text: label }

        Item { Layout.fillWidth: true }

        Slider {
            id: sli
            Layout.preferredWidth: 170
            from: fromV
            to: toV
            stepSize: stepV

            background: Rectangle {
                x: sli.leftPadding
                y: sli.topPadding + sli.availableHeight / 2 - height / 2
                width: sli.availableWidth
                height: 4
                radius: 2
                color: T.bgActive

                Rectangle {
                    width: sli.visualPosition * parent.width
                    height: parent.height
                    radius: 2
                    color: T.accent
                }
            }
            handle: Rectangle {
                x: sli.leftPadding + sli.visualPosition * (sli.availableWidth - width)
                y: sli.topPadding + sli.availableHeight / 2 - height / 2
                width: 14; height: 14; radius: 7
                color: T.bgElevated
                border.color: T.accent
                border.width: 2
            }
        }

        Rectangle {
            implicitWidth: 52
            implicitHeight: 24
            radius: 6
            color: T.bgActive
            Text {
                anchors.centerIn: parent
                text: Number(sli.value).toFixed(1) + "s"
                color: T.accent
                font.family: T.fontMono
                font.pixelSize: T.fsCap
            }
        }
    }

    component SettingSpin: RowLayout {
        property string label: ""
        property int fromV: 1
        property int toV: 60
        property alias value: spn.value
        spacing: 10

        RowLabel { text: label }

        Item { Layout.fillWidth: true }

        SpinBox {
            id: spn
            Layout.preferredWidth: 170
            from: fromV
            to: toV
            editable: false

            background: Rectangle {
                radius: 7
                color: T.bgActive
                border.color: spn.activeFocus ? T.accentDim : T.border
                border.width: 1
            }
            contentItem: Text {
                horizontalAlignment: Qt.AlignHCenter
                verticalAlignment: Qt.AlignVCenter
                text: String(spn.value)
                color: T.fg
                font.family: T.fontMono
                font.pixelSize: T.fsBody
            }
            up.indicator: Rectangle {
                x: parent.width - width
                implicitWidth: 26
                implicitHeight: parent.height
                radius: 7
                color: spn.up.pressed ? T.bgHover : "transparent"
                Text { anchors.centerIn: parent; text: "+"; color: T.fgMuted; font.pixelSize: T.fsH }
            }
            down.indicator: Rectangle {
                implicitWidth: 26
                implicitHeight: parent.height
                radius: 7
                color: spn.down.pressed ? T.bgHover : "transparent"
                Text { anchors.centerIn: parent; text: "−"; color: T.fgMuted; font.pixelSize: T.fsH }
            }
        }
    }

    component SettingCombo: RowLayout {
        property string label: ""
        property alias modelM: cmb.model
        property alias curIndex: cmb.currentIndex
        spacing: 10

        RowLabel { text: label }

        Item { Layout.fillWidth: true }

        ComboBox {
            id: cmb
            Layout.preferredWidth: 170
            implicitHeight: 30

            background: Rectangle {
                radius: 7
                color: T.bgActive
                border.color: (cmb.activeFocus || (cmb.popup && cmb.popup.opened))
                              ? T.accentDim : T.border
                border.width: 1
            }
            contentItem: Text {
                leftPadding: 10
                rightPadding: 26
                verticalAlignment: Qt.AlignVCenter
                text: cmb.displayText
                color: T.fg
                font.family: T.fontMono
                font.pixelSize: T.fsCap
                elide: Text.ElideRight
            }
            indicator: Text {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.rightMargin: 9
                text: "▾"
                color: T.accent
                font.pixelSize: T.fsBody2
            }
            delegate: ItemDelegate {
                id: dlg
                required property int index
                required property string modelData
                width: cmb.width
                height: 28
                contentItem: Text {
                    leftPadding: 8
                    verticalAlignment: Qt.AlignVCenter
                    text: dlg.modelData
                    color: dlg.highlighted ? T.accent : T.fg
                    font.family: T.fontMono
                    font.pixelSize: T.fsCap
                }
                highlighted: cmb.highlightedIndex === index
                background: Rectangle {
                    radius: 4
                    color: dlg.highlighted ? T.bgActive : "transparent"
                }
            }
            popup: Popup {
                y: cmb.height + 3
                width: cmb.width
                padding: 4
                implicitHeight: Math.min(contentItem.implicitHeight + 8, 240)

                background: Rectangle {
                    radius: 8
                    color: T.bgDialog
                    border.color: T.borderStrong
                    border.width: 1
                }
                contentItem: ListView {
                    clip: true
                    implicitHeight: contentHeight
                    model: cmb.popup.visible ? cmb.delegateModel : null
                    currentIndex: cmb.highlightedIndex
                    ScrollBar.vertical: ScrollBar {}
                }
            }
        }
    }

    component SwitchRow: CheckBox {
        id: swr
        property string labelText: ""

        indicator: Rectangle {
            implicitWidth: 40
            implicitHeight: 20
            radius: 10
            color: swr.checked ? Qt.alpha(T.success, 0.30)
                               : T.bgActive
            border.color: swr.checked ? T.successDim : T.border
            Behavior on color { ColorAnimation { duration: 150 } }

            Rectangle {
                x: swr.checked ? parent.width - width - 2 : 2
                anchors.verticalCenter: parent.verticalCenter
                width: 16; height: 16; radius: 8
                color: swr.checked ? T.success : T.fgDim
                Behavior on x { NumberAnimation { duration: 140; easing.type: Easing.OutQuad } }
            }
        }
        contentItem: Text {
            leftPadding: swr.indicator.width + 10
            verticalAlignment: Qt.AlignVCenter
            text: swr.labelText
            color: swr.checked ? T.fg : T.fgMuted
            font.pixelSize: T.fsBody2
        }
    }

    // One caching-preset choice card. Clicking fills the DRAFT controls only;
    // nothing persists until Save runs backend validation.
    component PresetCard: Rectangle {
        id: pcard
        property string pkey: ""
        property string plabel: ""
        property string pblurb: ""
        property string pbest: ""
        readonly property bool isActive: root.draftPresetKey === pkey

        Layout.fillWidth: true
        Layout.preferredHeight: pcol.implicitHeight + 18
        radius: T.radiusCtl
        color: isActive ? T.glassActive : (pcm.containsMouse ? T.glassHover : T.glass)
        border.width: 1
        border.color: isActive ? T.accent
                     : pcm.containsMouse ? T.borderStrong : T.border
        Behavior on border.color { ColorAnimation { duration: 120 } }

        MouseArea {
            id: pcm
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.applyPresetToDraft(pcard.pkey)
        }

        ColumnLayout {
            id: pcol
            x: 10; y: 9
            width: parent.width - 20
            spacing: 3

            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                Text {
                    text: pcard.plabel
                    color: pcard.isActive ? T.fg : T.fgMuted
                    font.pixelSize: T.fsBody
                    font.bold: true
                    Layout.fillWidth: true
                }
                Rectangle {
                    visible: pcard.isActive
                    implicitWidth: inUseText.implicitWidth + 12
                    implicitHeight: 16
                    radius: 8
                    color: Qt.alpha(T.success, 0.16)
                    border.color: T.successDim
                    border.width: 1
                    Text {
                        id: inUseText
                        anchors.centerIn: parent
                        text: "DRAFT"
                        color: T.success
                        font.pixelSize: T.fsTiny
                        font.bold: true
                        font.letterSpacing: T.lsMicro
                    }
                }
            }
            Text {
                text: pcard.pblurb
                color: T.fgMuted
                font.pixelSize: T.fsCap
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
            Text {
                text: pcard.pbest
                color: T.fgDim
                font.pixelSize: T.fsMicro
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
        }
    }

    Flickable {
        anchors.fill: parent
        contentHeight: settingsCol.implicitHeight + 28
        clip: true

        ScrollBar.vertical: ScrollBar {
            policy: ScrollBar.AsNeeded
            contentItem: Rectangle {
                implicitWidth: 6
                radius: 3
                color: Qt.alpha(T.accent, 0.35)
            }
        }

        ColumnLayout {
            id: settingsCol
            x: parent.width / 2 - 430 < 0 ? 0 : parent.width / 2 - 430
            width: Math.min(parent.width - 4, 860)
            spacing: 12

            Card {
                title: "POLLING & RECOVERY"
                accentColor: T.accent
                autoHeight: true
                Layout.fillWidth: true
                ColumnLayout {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    spacing: 12
                    SettingSlider {
                        Layout.fillWidth: true
                        label: "Poll interval"
                        fromV: 0.5; toV: 10; stepV: 0.5
                        value: 2.5
                        id: pollSlider
                    }
                    SettingSpin {
                        Layout.fillWidth: true
                        label: "Mount health TTL (s)"
                        fromV: 5; toV: 60
                        value: 10
                        id: ttlSpin
                    }
                    SettingSpin {
                        Layout.fillWidth: true
                        label: "Mount retry attempts"
                        fromV: 1; toV: 10
                        value: 3
                        id: retrySpin
                    }
                }
            }

            Card {
                title: "CACHING PROFILE"
                accentColor: T.purple
                autoHeight: true
                Layout.fillWidth: true
                ColumnLayout {
                    id: cacheCardCol
                    property bool showAdvanced: false
                    anchors.left: parent.left
                    anchors.right: parent.right
                    spacing: 10

                    Text {
                        Layout.fillWidth: true
                        text: root.draftPresetKey === ""
                              ? "Custom — your settings differ from every preset. Pick one below or keep tuning the raw values."
                              : "Preset selected. Applying is preview-only until you press Save."
                        color: T.fgDim
                        font.pixelSize: T.fsCap
                        wrapMode: Text.Wrap
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        columns: root.width < 720 ? 1 : 3
                        columnSpacing: 8
                        rowSpacing: 8

                        Repeater {
                            model: root.presetData.presets
                            delegate: PresetCard {
                                required property var modelData
                                pkey: modelData.key
                                plabel: modelData.label
                                pblurb: modelData.blurb
                                pbest: modelData.best_for || ""
                            }
                        }
                    }

                    // ── resulting configuration preview (live from draft) ──
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: prevCol.implicitHeight + 16
                        radius: T.radiusCtl
                        color: Qt.alpha(T.accent, 0.08)
                        border.color: T.border
                        border.width: 1

                        ColumnLayout {
                            id: prevCol
                            x: 10; y: 8
                            width: parent.width - 20
                            spacing: 2

                            Text {
                                text: "RESULTING CONFIGURATION"
                                color: T.fgDim
                                font.pixelSize: T.fsMicro
                                font.bold: true
                                font.letterSpacing: T.lsLabel
                            }
                            Text {
                                Layout.fillWidth: true
                                text: "mode " + vfsModeOpts[vmCombo.curIndex]
                                      + " · cache " + vfsSizeOpts[vsCombo.curIndex]
                                      + " · age " + vfsAgeOpts[vaCombo.curIndex]
                                      + " · dir " + dirCacheOpts[dcCombo.curIndex]
                                      + " · buffer " + bufOpts[bfCombo.curIndex]
                                color: T.fgMuted
                                font.family: T.fontMono
                                font.pixelSize: T.fsCap
                                wrapMode: Text.Wrap
                            }
                            Text {
                                text: "Validated and applied on Save · takes effect after a remount"
                                color: T.fgDim
                                font.pixelSize: T.fsMicro
                            }
                        }
                    }

                    GlowButton {
                        text: cacheCardCol.showAdvanced ? "HIDE RAW SETTINGS ▴"
                                                        : "ADVANCED SETTINGS ▾"
                        kind: "ghost"
                        onClicked: cacheCardCol.showAdvanced = !cacheCardCol.showAdvanced
                    }

                    ColumnLayout {
                        visible: cacheCardCol.showAdvanced
                        Layout.fillWidth: true
                        spacing: 10

                        SettingCombo { Layout.fillWidth: true; label: "Directory cache";  modelM: root.dirCacheOpts; curIndex: 3; id: dcCombo }
                        SettingCombo { Layout.fillWidth: true; label: "VFS cache mode";  modelM: root.vfsModeOpts;  curIndex: 0; id: vmCombo }
                        SettingCombo { Layout.fillWidth: true; label: "VFS cache size";  modelM: root.vfsSizeOpts;  curIndex: 2; id: vsCombo }
                        SettingCombo { Layout.fillWidth: true; label: "VFS cache age";   modelM: root.vfsAgeOpts;   curIndex: 3; id: vaCombo }
                        SettingCombo { Layout.fillWidth: true; label: "Buffer size";     modelM: root.bufOpts;      curIndex: 1; id: bfCombo }
                        SettingCombo { Layout.fillWidth: true; label: "Bandwidth limit"; modelM: root.bwOpts;       curIndex: 0; id: bwCombo }
                    }

                    Text {
                        Layout.fillWidth: true
                        visible: cacheCardCol.showAdvanced
                        text: "⚠  Cache, buffer and bandwidth changes take effect after a remount."
                        color: T.warning
                        font.family: T.fontMono
                        font.pixelSize: T.fsCap
                        wrapMode: Text.Wrap
                    }
                }
            }

            Card {
                title: "BEHAVIOR"
                accentColor: T.success
                autoHeight: true
                Layout.fillWidth: true
                ColumnLayout {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    spacing: 10

                    SwitchRow {
                        Layout.fillWidth: true
                        labelText: "Close button minimizes to system tray"
                        checked: true
                        id: traySwitch
                    }
                    SwitchRow {
                        Layout.fillWidth: true
                        labelText: "Toast notifications (master switch)"
                        checked: true
                        id: notifSwitch
                    }
                    SwitchRow {
                        Layout.fillWidth: true
                        labelText: "Alerts: mount lost / recovered / cache & disk"
                        checked: true
                        id: mountAlertSwitch
                    }
                    SwitchRow {
                        Layout.fillWidth: true
                        labelText: "Alerts: Plex unavailable / back online"
                        checked: true
                        id: plexAlertSwitch
                    }
                    SwitchRow {
                        Layout.fillWidth: true
                        labelText: "Auto-restart crashed mounts (verified, max 3 tries)"
                        checked: true
                        id: healSwitch
                    }
                    SwitchRow {
                        Layout.fillWidth: true
                        labelText: "Start controller at Windows logon"
                        checked: startupEnabled
                        // Re-sync from disk after toggling so the UI always
                        // reflects what actually happened.
                        onToggled: function () {
                            backend.toggleStartup(checked)
                            checked = backend.isStartupEnabled()
                            startupEnabled = checked
                        }
                    }
                }
            }

            // ── save bar ──
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Item { Layout.fillWidth: true }
                GlowButton {
                    text: "Save Settings"
                    kind: "primary"
                    onClicked: root.doSave(false)
                }
                GlowButton {
                    text: "Save & Remount"
                    kind: "warning"
                    onClicked: root.doSave(true)
                }
            }

            Card {
                title: "ABOUT"
                accentColor: T.fgDim
                autoHeight: true
                Layout.fillWidth: true
                GridLayout {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    columns: 2
                    columnSpacing: 40
                    rowSpacing: 7

                    Repeater {
                        model: [
                            { k: "App",       v: "LANflix v" + (root.vers.app || "?") },
                            { k: "Python",    v: root.vers.python || "?" },
                            { k: "PySide6",   v: root.vers.pyside6 || "?" },
                            { k: "rclone",    v: root.vers.rclone || "?" },
                            { k: "Mount",     v: "DhakaFlixAll: → media-mount" },
                            { k: "Plex API",  v: "192.168.68.102:32400" }
                        ]
                        delegate: RowLayout {
                            required property var modelData
                            Layout.fillWidth: true
                            Text {
                                text: modelData.k.toUpperCase()
                                color: T.fgDim
                                font.pixelSize: T.fsMicro
                                font.bold: true
                                font.letterSpacing: T.lsLabel
                                Layout.preferredWidth: 90
                            }
                            Text {
                                text: modelData.v
                                color: T.fgMuted
                                font.family: T.fontMono
                                font.pixelSize: T.fsCap
                                elide: Text.ElideRight
                                Layout.fillWidth: true
                            }
                        }
                    }
                }
            }
        }
    }
}
