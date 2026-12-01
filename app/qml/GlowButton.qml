import QtQuick
import QtQuick.Controls.Basic

Button {
    id: root

    // kind: ghost | primary | success | danger | warning | accent
    property string kind: "ghost"
    property bool showBusy: false

    implicitWidth: Math.max(contentRow.implicitWidth + leftPadding + rightPadding, 76)
    implicitHeight: 30

    font.family: T.fontUI
    font.pixelSize: T.fsBody2
    font.bold: true

    scale: pressed ? 0.96 : 1.0
    Behavior on scale { NumberAnimation { duration: 90; easing.type: Easing.OutQuad } }
    opacity: enabled ? 1.0 : 0.4
    Behavior on opacity { NumberAnimation { duration: 140 } }

    readonly property color kindColor: {
        if (kind === "primary") return T.accent
        if (kind === "success") return T.success
        if (kind === "danger")  return T.danger
        if (kind === "warning") return T.warning
        if (kind === "accent")  return T.accent
        return T.fgMuted
    }
    readonly property bool filled: kind === "primary"

    background: Rectangle {
        radius: T.radiusCtl
        gradient: root.filled ? filledGrad : null
        color: root.filled
            ? "transparent"
            : (root.pressed ? T.glassActive
                            : (root.hovered ? T.glassHover : "#0DFFFFFF"))
        border.color: root.filled
                      ? T.accent
                      : (root.hovered ? root.kindColor : T.glassBorder)
        border.width: 1
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }

        Gradient {
            id: filledGrad
            orientation: Gradient.Vertical
            GradientStop {
                position: 0.0
                color: root.hovered ? Qt.lighter(T.accent, 1.18) : Qt.lighter(T.accent, 1.07)
            }
            GradientStop {
                position: 1.0
                color: root.hovered ? Qt.lighter(T.accent, 1.06) : T.accent
            }
        }

        // Focus ring: keyboard users need to see where they are, and the
        // default Basic style ring is invisible against the glass panels.
        Rectangle {
            anchors.fill: parent
            anchors.margins: -3
            radius: parent.radius + 3
            color: "transparent"
            border.color: Qt.rgba(root.kindColor.r, root.kindColor.g, root.kindColor.b, 0.55)
            border.width: 2
            visible: root.activeFocus
            opacity: 0.9
        }
    }

    contentItem: Item {
        implicitWidth: contentRow.implicitWidth
        implicitHeight: contentRow.implicitHeight

        Row {
            id: contentRow
            anchors.centerIn: parent
            spacing: 6

            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: root.showBusy ? "⚙" : ""
                color: root.filled ? T.ink : root.kindColor
                font.pixelSize: T.fsBody
                visible: root.showBusy
                RotationAnimator on rotation {
                    from: 0; to: 360
                    duration: 900
                    loops: Animation.Infinite
                    running: root.showBusy
                }
            }

            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: root.text
                color: {
                    if (root.showBusy) return T.fgMuted
                    if (root.filled)   return T.ink
                    return root.hovered ? T.fg : root.kindColor
                }
                font: root.font
                Behavior on color { ColorAnimation { duration: 120 } }
            }
        }
    }
}
