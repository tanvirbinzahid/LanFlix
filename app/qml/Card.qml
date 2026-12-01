import QtQuick

// Elevated panel container. Children go into `inner`.
//
// Two sizing modes:
//  - default: no implicit height — the parent layout must size the Card
//    (Layout.fillHeight / Layout.preferredHeight) and children anchor-fill.
//  - autoHeight: true — the Card sizes itself to its content; children must
//    anchor left/right only (NOT fill) so their implicit height propagates.
Rectangle {
    id: root
    default property alias contentData: inner.data
    property string title: ""
    property color accentColor: T.accent
    property bool autoHeight: false

    implicitHeight: autoHeight ? topPad + inner.implicitHeight + 12 : 0

    // top padding: room for the title when one is set
    readonly property int topPad: title !== "" ? 34 : 12

    radius: T.radiusCard
    color: T.glass
    border.color: root.hoverLift ? T.glassBorderStrong : T.glassBorder
    border.width: 1
    Behavior on border.color { ColorAnimation { duration: 160 } }

    // Opt-in: `hoverLift: true` makes the border brighten on hover. Used by
    // clickable cards; static panels leave it false.
    property bool hoverLift: false
    HoverHandler { id: cardHover; enabled: root.hoverLift }

    // NOTE (2026-08-28): a soft drop shadow via `layer.enabled` +
    // `layer.effect: MultiEffect` used to live here. MultiEffect's GPU
    // shader path is the prime suspect in the qwindows.dll stack-overflow
    // crashes (APPCRASH, faulting module qwindows.dll). It was removed
    // from every page that day. Do NOT re-add it without a long crash-free
    // run proving the crashes had another cause.
    //
    // Depth therefore comes from three cheap primitives instead: a top-edge
    // sheen, a bottom shade, and the accent hairline below. All are plain
    // Rectangle gradients — no render targets, no shaders.

    Rectangle {   // top-edge sheen: reads as light falling on the panel
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.topMargin: 1
        anchors.leftMargin: 1
        anchors.rightMargin: 1
        height: Math.max(1, Math.round(root.height * 0.35))
        radius: root.radius
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: T.sheenTop }
            GradientStop { position: 1.0; color: T.sheenBottom }
        }
    }

    Rectangle {   // bottom shade: grounds the panel against the background
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottomMargin: 1
        anchors.leftMargin: 1
        anchors.rightMargin: 1
        height: Math.max(1, Math.round(root.height * 0.22))
        radius: root.radius
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: T.sheenBottom }
            GradientStop { position: 1.0; color: T.edgeShade }
        }
    }

    Rectangle {   // accent hairline across the top edge
        visible: root.title !== ""
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.margins: 1
        height: 1
        radius: 1
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0.0; color: Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.0) }
            GradientStop { position: 0.35; color: Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.6) }
            GradientStop { position: 1.0; color: Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.0) }
        }
    }

    Item {
        id: inner
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: root.topPad
        anchors.leftMargin: 14
        anchors.rightMargin: 14
        // Always stretch down to the card's bottom padding: children that
        // anchor-fill then get the full layout height (ListViews/GridViews
        // have no implicitHeight of their own and would otherwise collapse).
        // Safe in autoHeight mode too — the implicitHeight chain below is
        // content-derived and never reads back this height, so no cycle.
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 12
        // content-derived (not geometry-derived) so no binding loop:
        // layouts/text expose implicitHeight independent of their final size
        implicitHeight: {
            var h = 0
            for (var i = 0; i < children.length; i++) {
                var c = children[i]
                var ch = (c.implicitHeight !== undefined) ? c.implicitHeight : 0
                h = Math.max(h, ch)
            }
            return h
        }
    }

    Text {
        visible: root.title !== ""
        text: root.title
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.margins: 14
        color: root.accentColor
        font.pixelSize: T.fsCap
        font.bold: true
        font.letterSpacing: T.lsTitle
    }
}
