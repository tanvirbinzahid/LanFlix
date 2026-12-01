import QtQuick
import QtQuick.Layouts

// Shared header for every wizard step: step counter, title, and one-line
// explanation. Kept as its own component so all steps stay visually identical
// and the copy lives in one place per step (passed in, not duplicated).
ColumnLayout {
    id: root

    property int step: 1          // 1-based position, for "STEP n OF m"
    property int total: 6
    property string title: ""
    property string subtitle: ""

    spacing: 6
    Layout.fillWidth: true

    Text {
        text: "STEP " + root.step + " OF " + root.total
        color: T.accent
        font.family: T.fontMono
        font.pixelSize: T.fsMicro
        font.bold: true
        font.letterSpacing: T.lsLabel
    }

    Text {
        Layout.fillWidth: true
        text: root.title
        color: T.fg
        font.pixelSize: T.fsDisplay
        font.bold: true
        font.letterSpacing: T.lsDisplay
    }

    Text {
        Layout.fillWidth: true
        text: root.subtitle
        color: T.fgMuted
        font.pixelSize: T.fsBody
        wrapMode: Text.WordWrap
        visible: root.subtitle !== ""
    }
}
