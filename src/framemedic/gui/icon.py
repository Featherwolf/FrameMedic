"""The app icon, drawn in code (no third-party artwork): a rounded tile with a heartbeat line
over a film strip."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def render(size: int = 256) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 256.0
    g = QLinearGradient(0, 0, 0, size)
    g.setColorAt(0, QColor("#2f8bf0"))
    g.setColorAt(1, QColor("#1b5fb8"))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawRoundedRect(QRectF(8 * s, 8 * s, 240 * s, 240 * s), 52 * s, 52 * s)
    # film-strip perforations
    p.setBrush(QColor(255, 255, 255, 70))
    for i in range(5):
        x = (40 + i * 40) * s
        p.drawRoundedRect(QRectF(x, 40 * s, 20 * s, 16 * s), 4 * s, 4 * s)
        p.drawRoundedRect(QRectF(x, 200 * s, 20 * s, 16 * s), 4 * s, 4 * s)
    # pulse line
    path = QPainterPath(QPointF(36 * s, 132 * s))
    for x, y in ((92, 132), (112, 92), (136, 172), (158, 112), (172, 132), (220, 132)):
        path.lineTo(QPointF(x * s, y * s))
    pen = QPen(QColor("#ffffff"), 16 * s)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.end()
    return img


def app_icon() -> QIcon:
    ic = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(QPixmap.fromImage(render(sz)))
    return ic
