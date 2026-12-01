import QtQuick

// Rolling line chart with soft glow + gradient fill. values: array of 0..100.
Canvas {
    id: root
    property variant values: []
    property string lineColor: T.accent
    property real maxValue: 100
    property real minValue: 0

    readonly property int maxPoints: 120

    onValuesChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    Component.onCompleted: requestPaint()

    function _slice() {
        var v = values || []
        return v.length > maxPoints ? v.slice(v.length - maxPoints) : v
    }

    function withAlpha(hex, a) {
        try {
            var c = Qt.color(hex)
            return Qt.rgba(c.r, c.g, c.b, a)
        } catch (e) {
            return Qt.rgba(0, 0.8, 0.9, a)
        }
    }

    onPaint: {
        var ctx = getContext("2d")
        ctx.reset()
        ctx.clearRect(0, 0, width, height)

        // faint baseline grid
        ctx.strokeStyle = "rgba(255,255,255,0.07)"
        ctx.lineWidth = 1
        for (var g = 1; g <= 3; g++) {
            var gy = height * g / 4
            ctx.beginPath()
            ctx.moveTo(0, gy)
            ctx.lineTo(width, gy)
            ctx.stroke()
        }

        var v = _slice()
        if (v.length < 2) return

        var span = maxValue - minValue
        if (span <= 0) span = 100
        var step = width / (v.length - 1)

        var pts = []
        for (var i = 0; i < v.length; i++) {
            var norm = Math.max(0, Math.min(1, (Number(v[i]) - minValue) / span))
            pts.push([i * step, height - 2 - norm * (height - 6)])
        }

        // gradient fill under the curve
        ctx.beginPath()
        ctx.moveTo(pts[0][0], pts[0][1])
        for (var j = 1; j < pts.length; j++)
            ctx.lineTo(pts[j][0], pts[j][1])
        ctx.lineTo(width, height)
        ctx.lineTo(0, height)
        ctx.closePath()
        var grad = ctx.createLinearGradient(0, 0, 0, height)
        grad.addColorStop(0, withAlpha(lineColor, 0.22))
        grad.addColorStop(1, withAlpha(lineColor, 0.0))
        ctx.fillStyle = grad
        ctx.fill()

        // glowing stroke
        ctx.beginPath()
        ctx.moveTo(pts[0][0], pts[0][1])
        for (var k = 1; k < pts.length; k++)
            ctx.lineTo(pts[k][0], pts[k][1])
        ctx.strokeStyle = lineColor
        ctx.lineWidth = 2
        ctx.lineJoin = "round"
        ctx.shadowColor = withAlpha(lineColor, 0.55)
        ctx.shadowBlur = 7
        ctx.stroke()
        ctx.shadowBlur = 0
    }
}
