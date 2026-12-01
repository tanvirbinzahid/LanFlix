import QtQuick

// state: "ok" | "warn" | "down"
Rectangle {
    id: root
    property string label: "---"
    property string state: "warn"
    property string detail: ""

    readonly property color stateColor:
        state === "ok" ? T.success : state === "down" ? T.danger : T.warningDim

    implicitWidth: row.implicitWidth + 22
    implicitHeight: 24
    radius: 12
    color: Qt.rgba(stateColor.r, stateColor.g, stateColor.b, 0.13)
    border.color: Qt.rgba(stateColor.r, stateColor.g, stateColor.b, 0.50)
    border.width: 1

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 7

        // A ring around the dot instead of layer.enabled (which allocates a
        // render target per pill — the same class of surface the crash policy
        // warns about). A concentric translucent circle reads as a soft glow
        // at no cost.
        Item {
            anchors.verticalCenter: parent.verticalCenter
            width: 7; height: 7

            Rectangle {
                anchors.centerIn: parent
                width: 13; height: 13; radius: 6.5
                color: Qt.rgba(root.stateColor.r, root.stateColor.g,
                               root.stateColor.b, 0.22)
                visible: root.state === "ok"
            }

            Rectangle {
                id: dot
                anchors.centerIn: parent
                width: 7; height: 7; radius: 3.5
                color: root.stateColor

                SequentialAnimation on opacity {
                    running: root.state === "ok"
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.45; duration: 900; easing.type: Easing.InOutQuad }
                    NumberAnimation { to: 1.0;  duration: 900; easing.type: Easing.InOutQuad }
                }
            }
        }

        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: root.label + (root.detail !== "" ? " " + root.detail : "")
            color: root.state === "ok" ? T.success : root.state === "down" ? T.danger : T.warning
            font.family: T.fontMono
            font.pixelSize: T.fsCap
            font.bold: true
            font.letterSpacing: T.lsMicro
        }
    }
}
