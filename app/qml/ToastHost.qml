import QtQuick

// Transient notification stack, top-right. kind: 0 info · 1 success · 2 warn · 3 error
Item {
    id: host
    anchors.top: parent.top
    anchors.right: parent.right
    anchors.margins: 16
    width: 320
    height: column.implicitHeight
    z: 100

    property int _uidCounter: 0

    function show(kind, title, msg) {
        while (toastModel.count >= 4)
            toastModel.remove(0)
        _uidCounter += 1
        toastModel.append({ uid: _uidCounter, kind: kind,
                            title: String(title), msg: String(msg).slice(0, 160) })
    }

    function dismiss(uid) {
        for (var i = 0; i < toastModel.count; i++) {
            if (toastModel.get(i).uid === uid) {
                toastModel.remove(i)
                return
            }
        }
    }

    ListModel { id: toastModel }

    Column {
        id: column
        anchors.top: parent.top
        anchors.right: parent.right
        width: parent.width
        spacing: 8

        Repeater {
            model: toastModel

            delegate: Rectangle {
                id: card
                required property int index
                required property int uid
                required property int kind
                required property string title
                required property string msg
                readonly property color kColor:
                    kind === 1 ? T.success : kind === 2 ? T.warning : kind === 3 ? T.danger : T.accent

                width: 320
                height: Math.max(cardInner.implicitHeight + 20, 54)
                radius: 10
                color: T.bgDialog
                border.color: Qt.rgba(kColor.r, kColor.g, kColor.b, 0.55)
                border.width: 1
                opacity: 0

                Component.onCompleted: enterAnim.start()

                SequentialAnimation {
                    id: enterAnim
                    NumberAnimation { target: card; property: "opacity"; to: 1.0; duration: 180 }
                    ParallelAnimation {
                        NumberAnimation { target: card; property: "x"; from: 46; to: 0;
                                          duration: 220; easing.type: Easing.OutCubic }
                    }
                }

                SequentialAnimation {
                    id: exitAnim
                    ParallelAnimation {
                        NumberAnimation { target: card; property: "opacity"; to: 0; duration: 260 }
                        NumberAnimation { target: card; property: "x"; to: 46;
                                          duration: 260; easing.type: Easing.InQuad }
                    }
                    ScriptAction { script: host.dismiss(card.uid) }
                }

                Timer {
                    interval: 4600
                    running: true
                    onTriggered: exitAnim.start()
                }

                Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.margins: 6
                    width: 3
                    radius: 1.5
                    color: card.kColor
                }

                Row {
                    id: cardInner
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 18
                    anchors.rightMargin: 12
                    spacing: 10

                    Column {
                        width: cardInner.width - 30
                        spacing: 2
                        Text {
                            text: card.title
                            color: T.fg
                            font.bold: true
                            font.pixelSize: T.fsBody2
                            elide: Text.ElideRight
                            width: parent.width
                        }
                        Text {
                            text: card.msg
                            color: T.fgMuted
                            font.pixelSize: T.fsCap
                            wrapMode: Text.WrapAnywhere
                            width: parent.width
                            visible: text !== ""
                        }
                    }
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: exitAnim.start()
                }
            }
        }
    }
}
