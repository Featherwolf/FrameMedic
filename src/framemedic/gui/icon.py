"""The FrameMedic icon: a flat teal tile with a white "FM" monogram.

Drawn entirely from simple shapes (no font, no third-party artwork) so it stays crisp from 16 px
up to 256 px and looks the same on every machine."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

BRAND = "#0f766e"        # teal 700: the tile
BRAND_LIGHT = "#14b8a6"  # teal 500: the accent bar under the letters
INK = "#ffffff"


def render(size: int = 256) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 256.0
    p.scale(s, s)
    # tile
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(BRAND))
    p.drawRoundedRect(QRectF(8, 8, 240, 240), 56, 56)
    # letters (coordinates in a 256 x 256 grid); stroke weight 26
    w = 26.0
    top, h = 66.0, 108.0
    p.setBrush(QColor(INK))
    # F
    p.drawRect(QRectF(38, top, w, h))                 # stem
    p.drawRect(QRectF(38, top, 70, w))                # top bar
    p.drawRect(QRectF(38, top + 44, 58, w - 2))       # middle bar
    # M
    mx, mw = 120.0, 100.0
    p.drawRect(QRectF(mx, top, w, h))                 # left stem
    p.drawRect(QRectF(mx + mw - w, top, w, h))        # right stem
    v = QPainterPath(QPointF(mx, top))
    v.lineTo(mx + w, top)
    v.lineTo(mx + mw / 2, top + 62)
    v.lineTo(mx + mw - w, top)
    v.lineTo(mx + mw, top)
    v.lineTo(mx + mw, top + 18)
    v.lineTo(mx + mw / 2 + 9, top + 92)
    v.lineTo(mx + mw / 2 - 9, top + 92)
    v.lineTo(mx, top + 18)
    v.closeSubpath()
    p.drawPath(v)
    # accent bar (a "pulse" baseline) under the monogram
    pen = QPen(QColor(BRAND_LIGHT), 14)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(46, 204), QPointF(210, 204))
    p.end()
    return img


def app_icon() -> QIcon:
    ic = QIcon()
    for sz in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        ic.addPixmap(QPixmap.fromImage(render(sz)))
    return ic
