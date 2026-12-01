import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Labelled text field with the same validation chrome as the mount-link dialog
// (LinksPage.qml): an icon tile that lights up when the value is valid, a
// focus-animated border, and one line of status text underneath that is either
// an error, a warning, or neutral help. Steps reuse this so every input in the
// wizard looks and behaves the same.
ColumnLayout {
    id: root

    property string label: ""
    property string glyph: "N"
    property alias text: field.text
    property string placeholder: ""
    property string helpText: ""
    property string errorText: ""      // shown (danger) when non-empty
    property string warnText: ""       // shown (warning) only if errorText empty
    property bool valid: field.text.trim() !== "" && errorText === ""
    property int maxLen: 260
    property bool mono: false
    property bool hasFocus: field.activeFocus
    // Mirrors TextField.textEdited: fires only on USER edits, not on
    // programmatic text changes. Callers use it so a chip/picker that sets the
    // value does not loop back through their own handler.
    signal textEdited()
    signal accepted()

    readonly property alias fieldItem: field

    spacing: 5
    Layout.fillWidth: true

    RowLayout {
        Layout.fillWidth: true
        spacing: 8

        Rectangle {
            width: 30; height: 30
            radius: 8
            color: root.valid ? Qt.alpha(T.accent, 0.16)
                              : "#14FFFFFF"
            border.color: root.valid ? Qt.alpha(T.accent, 0.5)
                                     : T.glassBorder
            border.width: 1
            Text {
                anchors.centerIn: parent
                text: root.glyph
                color: root.valid ? T.accent : T.fgDim
                font.family: T.fontMono
                font.pixelSize: T.fsBody2
                font.bold: true
            }
        }

        Text {
            text: root.label
            color: T.fg
            font.pixelSize: T.fsCap
            font.bold: true
            font.letterSpacing: T.lsLabel
        }
    }

    TextField {
        id: field
        Layout.fillWidth: true
        placeholderText: root.placeholder
        maximumLength: root.maxLen
        font.family: root.mono ? T.fontMono : T.fontUI
        font.pixelSize: T.fsBody2
        color: T.fg
        selectionColor: T.accent
        selectedTextColor: T.ink
        selectByMouse: true
        leftPadding: 10; rightPadding: 10
        implicitHeight: 34
        Keys.onReturnPressed: root.accepted()
        onTextEdited: root.textEdited()

        background: Rectangle {
            radius: T.radiusCtl
            color: field.activeFocus ? "#1EFFFFFF" : "#14FFFFFF"
            border.color: field.activeFocus ? T.accent
                          : (root.errorText !== "" ? T.danger : T.glassBorderStrong)
            border.width: field.activeFocus ? 1.6 : 1
            Behavior on border.color { ColorAnimation { duration: 130 } }
            Behavior on color { ColorAnimation { duration: 130 } }
        }
    }

    Text {
        Layout.fillWidth: true
        visible: root.errorText !== ""
        text: root.errorText
        color: T.danger
        font.pixelSize: T.fsMicro
        wrapMode: Text.WordWrap
    }

    Text {
        Layout.fillWidth: true
        visible: root.errorText === "" && root.warnText !== ""
        text: root.warnText
        color: T.warning
        font.pixelSize: T.fsMicro
        wrapMode: Text.WordWrap
    }

    Text {
        Layout.fillWidth: true
        visible: root.helpText !== "" && root.errorText === "" && root.warnText === ""
        text: root.helpText
        color: T.fgDim
        font.pixelSize: T.fsMicro
        wrapMode: Text.WordWrap
    }
}
