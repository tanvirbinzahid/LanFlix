import QtQuick

// Mount-health timeline: one tick per poll sample.
// ticks: array of 1 (healthy) / 0 (down). Oldest first — newest renders last (right).
//
// The Row is anchored to the RIGHT edge and overflows leftward when the kept
// window is wider than the strip, so the newest samples (the ones that
// matter) are always visible; the clipped overflow is hidden by this Item's
// clip. Fixed 7px ticks — no width-derived sizing, which would feed back
// through the Row's implicitWidth into the layout.
Item {
    id: root
    property variant ticks: []
    property int maxTicks: 64

    implicitHeight: 16
    clip: true

    onTicksChanged: rebuild()
    Component.onCompleted: rebuild()

    function rebuild() {
        var t = ticks || []
        if (t.length > maxTicks)
            t = t.slice(t.length - maxTicks)
        rep.model = t
    }

    Row {
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2

        Repeater {
            id: rep
            Rectangle {
                required property var modelData
                required property int index
                width: 7
                height: 16
                radius: 2
                color: modelData === 1 ? T.successDim : T.dangerDim
                opacity: modelData === 1 ? 0.85 : 0.95
                Behavior on color { ColorAnimation { duration: 200 } }
            }
        }
    }
}
