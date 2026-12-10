"""Chart widgets drawn with QPainter (no chart library). Every mark has a hover tooltip.

Conventions: thin marks, 4px rounded data ends, 2px surface gaps between touching fills,
hairline gridlines, status colours only ever paired with a text label/legend."""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import theme


def _c(name_or_hex: str) -> QColor:
    return QColor(name_or_hex)


class _Chart(QWidget):
    """Base: keeps hover regions [(QRectF, tooltip)] filled during paint."""

    def __init__(self, parent=None, height: int = 180):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._hits: list[tuple[QRectF, str]] = []
        self._h = height
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(height)

    def sizeHint(self):
        return QSize(500, self._h)

    def mouseMoveEvent(self, e):
        p = e.position()
        for r, tip in self._hits:
            if r.adjusted(-3, -3, 3, 3).contains(p):
                QToolTip.showText(e.globalPosition().toPoint(), tip, self)
                return
        QToolTip.hideText()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self._hits = []
        self.draw(p, QRectF(self.rect()))
        p.end()

    def render_image(self, w: int, h: int, scale: float = 2.0) -> QImage:
        img = QImage(int(w * scale), int(h * scale), QImage.Format_ARGB32)
        img.fill(_c(theme.LIGHT["surface"]))
        saved = dict(theme.current)
        theme.current.update(theme.LIGHT)      # reports always print light
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(scale, scale)
        self._hits = []
        self.draw(p, QRectF(0, 0, w, h))
        p.end()
        theme.current.update(saved)
        return img

    def draw(self, p: QPainter, r: QRectF):  # pragma: no cover - overridden
        pass

    # helpers
    @staticmethod
    def font(px: float = 11.5, bold=False) -> QFont:
        f = QFont("Segoe UI")
        f.setPixelSize(int(px))
        f.setBold(bold)
        return f


def rounded_bar(x, y, w, h, top_radius=4.0) -> QPainterPath:
    """Column with rounded data end (top) and square baseline."""
    r = min(top_radius, w / 2, h)
    path = QPainterPath()
    path.moveTo(x, y + h)
    path.lineTo(x, y + r)
    path.quadTo(x, y, x + r, y)
    path.lineTo(x + w - r, y)
    path.quadTo(x + w, y, x + w, y + r)
    path.lineTo(x + w, y + h)
    path.closeSubpath()
    return path


class SegmentedBar(_Chart):
    """One whole split into parts: [(label, value, colour_key)]."""

    def __init__(self, parent=None):
        super().__init__(parent, height=30)
        self.parts: list[tuple[str, float, str]] = []

    def set_parts(self, parts):
        self.parts = parts
        self.update()

    def draw(self, p, r):
        t = theme.current
        shown = [x for x in self.parts if x[1] > 0]
        total = sum(v for _, v, _ in shown) or 1
        gap = 2
        avail = r.width() - gap * max(0, len(shown) - 1)
        x = r.left()
        h = min(28.0, r.height())
        y = r.top() + (r.height() - h) / 2
        if not shown:
            p.setPen(Qt.NoPen)
            p.setBrush(_c(t["grid"]))
            p.drawRoundedRect(QRectF(r.left(), y, r.width(), h), 4, 4)
            return
        for label, v, key in shown:
            w = max(2.0, avail * v / total)
            rect = QRectF(x, y, w, h)
            p.setPen(Qt.NoPen)
            p.setBrush(_c(t["status"].get(key, key)))
            p.drawRoundedRect(rect, 4, 4)
            self._hits.append((rect, f"{label}: {v:,.0f} ({100 * v / total:.1f}%)"))
            x += w + gap


class LibraryBars(_Chart):
    """One 100% bar per library. rows: [(name, total, [(label, value, colour_key)])]."""

    ROW = 46

    def __init__(self, parent=None):
        super().__init__(parent, height=60)
        self.rows = []

    def set_rows(self, rows):
        self.rows = rows
        self._h = max(60, self.ROW * len(rows) + 4)
        self.setMinimumHeight(self._h)
        self.updateGeometry()
        self.update()

    def draw(self, p, r):
        t = theme.current
        for i, (name, total, parts) in enumerate(self.rows):
            y = r.top() + i * self.ROW
            p.setFont(self.font(12))
            p.setPen(_c(t["ink"]))
            p.drawText(QRectF(r.left(), y, r.width() * 0.75, 18), Qt.AlignLeft | Qt.AlignVCenter, name)
            p.setPen(_c(t["ink2"]))
            p.drawText(QRectF(r.left(), y, r.width(), 18), Qt.AlignRight | Qt.AlignVCenter, f"{total:,} files")
            shown = [x for x in parts if x[1] > 0]
            tot = sum(v for _, v, _ in shown) or 1
            avail = r.width() - 2 * max(0, len(shown) - 1)
            x = r.left()
            for label, v, key in shown:
                w = max(2.0, avail * v / tot)
                rect = QRectF(x, y + 22, w, 16)
                p.setPen(Qt.NoPen)
                p.setBrush(_c(t["status"].get(key, key)))
                p.drawRoundedRect(rect, 4, 4)
                self._hits.append((rect, f"{name}\n{label}: {v:,} ({100 * v / tot:.1f}%)"))
                x += w + 2


class ColumnChart(_Chart):
    """Grouped columns over time. x: [timestamps]; series: [(label, colour_index, [values])]."""

    def __init__(self, parent=None):
        super().__init__(parent, height=200)
        self.x: list[float] = []
        self.series: list[tuple[str, int, list[float]]] = []

    def set_data(self, x, series):
        self.x, self.series = x, series
        self.update()

    def draw(self, p, r):
        t = theme.current
        if not self.x:
            p.setPen(_c(t["ink2"]))
            p.setFont(self.font(12))
            p.drawText(r, Qt.AlignCenter, "No runs yet")
            return
        pad_l, pad_b, pad_t = 34.0, 22.0, 8.0
        pw, ph = r.width() - pad_l, r.height() - pad_b - pad_t
        vmax = max([1.0] + [v for _, _, vals in self.series for v in vals])
        step = _nice_step(vmax)
        top = step * -(-vmax // step)
        p.setFont(self.font(11))
        i = 0
        while i <= top:
            y = r.top() + pad_t + ph - ph * i / top
            p.setPen(QPen(_c(t["grid"]), 1))
            p.drawLine(QPointF(r.left() + pad_l, y), QPointF(r.right(), y))
            p.setPen(_c(t["ink2"]))
            p.drawText(QRectF(r.left(), y - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, f"{int(i)}")
            i += step
        n = len(self.x)
        band = pw / n
        k = len(self.series)
        bw = min(12.0, max(2.0, (band - 4) / k - 2))
        for j, ts in enumerate(self.x):
            x0 = r.left() + pad_l + j * band + (band - (bw + 2) * k) / 2
            day = dt.datetime.fromtimestamp(ts).strftime("%b %d %H:%M")
            tip = [day] + [f"{lab}: {int(vals[j])}" for lab, _, vals in self.series]
            self._hits.append((QRectF(r.left() + pad_l + j * band, r.top() + pad_t, band, ph), "\n".join(tip)))
            for si, (lab, ci, vals) in enumerate(self.series):
                v = vals[j]
                if v <= 0:
                    continue
                bh = ph * v / top
                x = x0 + si * (bw + 2)
                y = r.top() + pad_t + ph - bh
                p.setPen(Qt.NoPen)
                p.setBrush(_c(t["series"][ci]))
                p.drawPath(rounded_bar(x, y, bw, bh))
        p.setPen(QPen(_c(t["axis"]), 1))
        base = r.top() + pad_t + ph
        p.drawLine(QPointF(r.left() + pad_l, base), QPointF(r.right(), base))
        p.setPen(_c(t["ink2"]))
        for j in _label_idx(n, 6):
            cx = r.left() + pad_l + j * band + band / 2
            p.drawText(QRectF(cx - 40, base + 4, 80, 16), Qt.AlignCenter,
                       dt.datetime.fromtimestamp(self.x[j]).strftime("%b %d"))


class LineChart(_Chart):
    """Single series 0-100 (%) over time, with a wash and an end label."""

    def __init__(self, parent=None):
        super().__init__(parent, height=200)
        self.points: list[tuple[float, float]] = []
        self.color_index = 0

    def set_points(self, pts):
        self.points = pts
        self.update()

    def draw(self, p, r):
        t = theme.current
        if len(self.points) < 2:
            p.setPen(_c(t["ink2"]))
            p.setFont(self.font(12))
            p.drawText(r, Qt.AlignCenter, "Needs at least two runs")
            return
        pad_l, pad_b, pad_t, pad_r = 34.0, 22.0, 10.0, 44.0
        pw, ph = r.width() - pad_l - pad_r, r.height() - pad_b - pad_t
        x0, x1 = self.points[0][0], self.points[-1][0]
        span = (x1 - x0) or 1
        p.setFont(self.font(11))
        for i in (0, 25, 50, 75, 100):
            y = r.top() + pad_t + ph - ph * i / 100
            p.setPen(QPen(_c(t["grid"]), 1))
            p.drawLine(QPointF(r.left() + pad_l, y), QPointF(r.left() + pad_l + pw, y))
            p.setPen(_c(t["ink2"]))
            p.drawText(QRectF(r.left(), y - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, str(i))
        pts = [QPointF(r.left() + pad_l + pw * (ts - x0) / span, r.top() + pad_t + ph - ph * min(100, v) / 100)
               for ts, v in self.points]
        col = _c(t["series"][self.color_index])
        area = QPainterPath(pts[0])
        for q in pts[1:]:
            area.lineTo(q)
        line = QPainterPath(area)
        area.lineTo(pts[-1].x(), r.top() + pad_t + ph)
        area.lineTo(pts[0].x(), r.top() + pad_t + ph)
        area.closeSubpath()
        wash = QColor(col)
        wash.setAlphaF(0.10)
        p.setPen(Qt.NoPen)
        p.setBrush(wash)
        p.drawPath(area)
        pen = QPen(col, 2)
        pen.setJoinStyle(Qt.RoundJoin)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(line)
        for (ts, v), q in zip(self.points, pts):
            self._hits.append((QRectF(q.x() - 6, r.top() + pad_t, 12, ph),
                               f"{dt.datetime.fromtimestamp(ts):%b %d %H:%M}\n{v:.1f}% deep-checked"))
        end = pts[-1]
        p.setPen(QPen(_c(t["surface"]), 2))
        p.setBrush(col)
        p.drawEllipse(end, 4.5, 4.5)
        p.setPen(_c(t["ink"]))
        p.drawText(QRectF(end.x() + 8, end.y() - 8, pad_r, 16), Qt.AlignLeft | Qt.AlignVCenter,
                   f"{self.points[-1][1]:.0f}%")
        p.setPen(_c(t["ink2"]))
        base = r.top() + pad_t + ph
        for ts in (x0, x1):
            cx = r.left() + pad_l + pw * (ts - x0) / span
            p.drawText(QRectF(cx - 40, base + 4, 80, 16), Qt.AlignCenter, dt.datetime.fromtimestamp(ts).strftime("%b %d"))


def _nice_step(vmax: float) -> float:
    for s in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000):
        if vmax / s <= 5:
            return float(s)
    return float(int(vmax / 5) or 1)


def _label_idx(n: int, k: int) -> list[int]:
    if n <= k:
        return list(range(n))
    return sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


class Legend(QWidget):
    """Swatch + label items in one wrapping row."""

    def __init__(self, items: list[tuple[str, str]] = (), parent=None):
        super().__init__(parent)
        self.items = list(items)
        self.setMinimumHeight(20)

    def set_items(self, items):
        self.items = list(items)
        self.update()

    def paintEvent(self, _e):
        t = theme.current
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont("Segoe UI")
        f.setPixelSize(12)
        p.setFont(f)
        fm = p.fontMetrics()
        x, y = 0, 4
        for label, key in self.items:
            w = 16 + fm.horizontalAdvance(label) + 16
            if x + w > self.width() and x > 0:
                x, y = 0, y + 20
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["status"].get(key) or (t["series"][int(key[1:])] if key.startswith("s") else key)))
            p.drawRoundedRect(QRectF(x, y + 2, 10, 10), 3, 3)
            p.setPen(QColor(t["ink2"]))
            p.drawText(QRectF(x + 16, y - 2, w, 18), Qt.AlignLeft | Qt.AlignVCenter, label)
            x += w
        need = y + 20
        if self.minimumHeight() != need:
            self.setMinimumHeight(need)
        p.end()
