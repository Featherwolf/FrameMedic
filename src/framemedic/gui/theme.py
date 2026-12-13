"""Light and dark themes (each chosen deliberately, not an automatic inversion)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

from .. import reports

# FrameMedic brand: teal. Light: white text on teal 700 (5.4:1). Dark: near-black text on teal 400.
LIGHT = {
    "page": "#f4f7f7", "surface": "#ffffff", "ink": "#172120", "ink2": "#5f6b6a", "grid": "#e5eaea", "divider": "#cfd8d7",
    "axis": "#c0c9c8", "border": "#dfe6e5", "accent": "#0f766e", "accent_ink": "#ffffff",
    "nav": "#e9f0ef", "nav_sel": "#cdeae6", "hover": "#eef4f3", "brand": "#0f766e",
    "field": "#ffffff", "field_border": "#cbd5d4", "button": "#ffffff", "scroll": "#c0c9c8",
    "status": reports.STATUS, "series": reports.SERIES,
    "banner_warn": "#fff4d6", "banner_err": "#fde3e3", "banner_info": "#e3f3f1",
}
DARK = {
    "page": "#0a0e0e", "surface": "#161c1c", "ink": "#e9efee", "ink2": "#95a3a1", "grid": "#2b3433", "divider": "#3c4745",
    "axis": "#45504f", "border": "#26302f", "accent": "#2bb3a3", "accent_ink": "#06201d",
    "nav": "#0f1514", "nav_sel": "#123a36", "hover": "#26302f", "brand": "#2bb3a3",
    "field": "#0c1111", "field_border": "#3c4745", "button": "#1f2827", "scroll": "#3c4745",
    "status": reports.STATUS_DARK, "series": reports.SERIES_DARK,
    "banner_warn": "#3a2f10", "banner_err": "#3d1a1a", "banner_info": "#11302c",
}

current = dict(LIGHT)


def chosen_mode() -> str:
    """'system' (follow Windows), 'light' or 'dark' (Settings > App > Appearance)."""
    try:
        from .. import settings as settings_mod
        m = settings_mod.load().get("ui", {}).get("theme", "system")
    except Exception:
        m = "system"
    return m if m in ("system", "light", "dark") else "system"


def is_dark() -> bool:
    mode = chosen_mode()
    if mode != "system":
        return mode == "dark"
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return False


def _arrow_images(t: dict) -> dict:
    """Small arrow PNGs for combo/spin boxes (a stylesheet replaces Qt's own arrows)."""
    import os
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage, QPainter, QPolygonF
    from .. import paths
    out = {}
    for name, pts in (("down", [(3, 5), (11, 5), (7, 10)]), ("up", [(3, 10), (11, 10), (7, 5)])):
        img = QImage(14 * 2, 14 * 2, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(2, 2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["ink2"]))
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in pts]))
        p.end()
        f = os.path.join(paths.tmp_dir(), f"arrow-{name}-{t['ink2'].lstrip('#')}.png")
        img.save(f)
        out[name] = f.replace("\\", "/")
    # tick for checked checkboxes, in the accent's text colour
    from PySide6.QtGui import QPen, QPainterPath
    img = QImage(28, 28, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(t["accent_ink"]), 3.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    path = QPainterPath(QPointF(6.5, 14.5))
    path.lineTo(11.5, 19.5)
    path.lineTo(21.5, 8.5)
    p.drawPath(path)
    p.end()
    f = os.path.join(paths.tmp_dir(), f"check-{t['accent_ink'].lstrip('#')}.png")
    img.save(f)
    out["check"] = f.replace("\\", "/")
    # dot for the selected radio button, same size as the check mark's image
    img = QImage(28, 28, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(t["accent_ink"]))
    p.drawEllipse(QPointF(14, 14), 5.5, 5.5)
    p.end()
    f = os.path.join(paths.tmp_dir(), f"dot-{t['accent_ink'].lstrip('#')}.png")
    img.save(f)
    out["dot"] = f.replace("\\", "/")
    return out


_style_set = False


def apply(app) -> dict:
    global current
    current = dict(DARK if is_dark() else LIGHT)
    t = current
    t["arrows"] = _arrow_images(t)
    # set the style only once per run: replacing it again while a QWizard is open crashes Qt
    global _style_set
    if not _style_set:
        app.setStyle("Fusion")
        _style_set = True
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(t["page"]))
    pal.setColor(QPalette.WindowText, QColor(t["ink"]))
    pal.setColor(QPalette.Base, QColor(t["surface"]))
    pal.setColor(QPalette.AlternateBase, QColor(t["hover"]))
    pal.setColor(QPalette.Text, QColor(t["ink"]))
    pal.setColor(QPalette.Button, QColor(t["surface"]))
    pal.setColor(QPalette.ButtonText, QColor(t["ink"]))
    pal.setColor(QPalette.Highlight, QColor(t["accent"]))
    pal.setColor(QPalette.HighlightedText, QColor(t["accent_ink"]))
    pal.setColor(QPalette.Link, QColor(t["accent"]))
    pal.setColor(QPalette.LinkVisited, QColor(t["accent"]))
    pal.setColor(QPalette.ToolTipBase, QColor(t["surface"]))
    pal.setColor(QPalette.ToolTipText, QColor(t["ink"]))
    pal.setColor(QPalette.PlaceholderText, QColor(t["ink2"]))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(t["ink2"]))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(t["ink2"]))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(t))
    return t


def stylesheet(t: dict) -> str:
    return f"""
QWidget {{ font-family: "Segoe UI", system-ui, sans-serif; font-size: 10pt; }}
QMainWindow, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {t['page']}; }}
#nav {{ background: {t['nav']}; border: none; padding-top: 8px; outline: 0; }}
#nav::item {{ padding: 9px 14px; border-radius: 6px; margin: 1px 8px; color: {t['ink']}; }}
#nav::item:selected {{ background: {t['nav_sel']}; color: {t['ink']}; font-weight: 600; }}
#nav::item:hover:!selected {{ background: {t['hover']}; }}
#brand {{ font-size: 12pt; font-weight: 700; background: {t['nav']}; color: {t['ink']}; }}
#brandBox {{ background: {t['nav']}; }}
#card {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 10px; }}
#cardTitle {{ font-size: 11pt; font-weight: 600; }}
#muted {{ color: {t['ink2']}; }}
#pageTitle {{ font-size: 16pt; font-weight: 700; }}
#tileValue {{ font-size: 18pt; font-weight: 600; }}
#tileLabel {{ color: {t['ink2']}; }}
#bannerWarn {{ background: {t['banner_warn']}; border-radius: 8px; padding: 8px 12px; }}
#bannerErr {{ background: {t['banner_err']}; border-radius: 8px; padding: 8px 12px; }}
#bannerInfo {{ background: {t['banner_info']}; border-radius: 8px; padding: 8px 12px; }}
QPushButton {{ padding: 6px 14px; border: 1px solid {t['field_border']}; border-radius: 6px; background: {t['button']}; }}
QPushButton:disabled {{ color: {t['axis']}; border-color: {t['border']}; }}
QPushButton#primary:disabled {{ color: {t['surface']}; }}
QPushButton:hover {{ background: {t['hover']}; }}
QPushButton#primary {{ background: {t['accent']}; color: {t['accent_ink']}; border: 1px solid {t['accent']}; font-weight: 600; }}
QPushButton#primary:disabled {{ background: {t['axis']}; border-color: {t['axis']}; }}
QPushButton#danger {{ color: {t['status']['corrupt']}; }}
QPushButton#supportLink {{ background: transparent; border: none; color: {t['ink2']}; padding: 4px 6px; text-align: left; }}
QPushButton#supportLink:hover {{ color: {t['accent']}; text-decoration: underline; }}
QPushButton#link {{ background: transparent; border: none; color: {t['accent']}; padding: 2px 0; text-align: left; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTimeEdit, QPlainTextEdit {{
  padding: 4px 6px; border: 1px solid {t['field_border']}; border-radius: 6px; background: {t['field']}; }}
QListWidget#deepOrder {{ border: 1px solid {t['field_border']}; border-radius: 6px; background: {t['field']};
  padding: 3px; outline: 0; }}
QListWidget#deepOrder::item {{ padding: 5px 8px; border-radius: 4px; }}
QListWidget#deepOrder::item:hover {{ background: {t['hover']}; }}
QListWidget#deepOrder::item:selected {{ background: {t['nav_sel']}; color: {t['ink']}; }}
QComboBox QAbstractItemView {{ background: {t['surface']}; color: {t['ink']}; border: 1px solid {t['field_border']};
  selection-background-color: {t['nav_sel']}; selection-color: {t['ink']}; outline: 0; padding: 2px; }}
QMenu {{ background: {t['surface']}; color: {t['ink']}; border: 1px solid {t['field_border']}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px 6px 14px; border-radius: 4px; }}
QMenu::item:selected {{ background: {t['nav_sel']}; }}
QMenu::item:disabled {{ color: {t['ink2']}; }}
QMenu::separator {{ height: 1px; background: {t['border']}; margin: 4px 6px; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; border: none; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; border: none; }}
QScrollBar::handle:vertical {{ background: {t['scroll']}; border-radius: 4px; min-height: 32px; margin: 0 2px; }}
QScrollBar::handle:horizontal {{ background: {t['scroll']}; border-radius: 4px; min-width: 32px; margin: 2px 0; }}
QScrollBar::handle:hover {{ background: {t['ink2']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url({t['arrows']['down']}); width: 14px; height: 14px; }}
QAbstractSpinBox {{ padding-right: 20px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ border: none; width: 18px; background: transparent; }}
QAbstractSpinBox::up-arrow {{ image: url({t['arrows']['up']}); width: 12px; height: 12px; }}
QAbstractSpinBox::down-arrow {{ image: url({t['arrows']['down']}); width: 12px; height: 12px; }}
QPushButton::menu-indicator {{ image: url({t['arrows']['down']}); subcontrol-position: right center; right: 6px; width: 12px; }}
QGroupBox {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 10px; margin-top: 0;
  padding: 40px 14px 12px 14px; font-weight: 600; font-size: 11pt; }}
QGroupBox::title {{ subcontrol-origin: padding; subcontrol-position: top left; left: 16px; top: 14px; }}
QGroupBox QWidget {{ font-weight: normal; font-size: 10pt; }}
QTableView {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; gridline-color: {t['divider']};
  selection-background-color: {t['nav_sel']}; selection-color: {t['ink']}; }}
QHeaderView::section {{ background: {t['surface']}; color: {t['ink2']}; border: none;
  border-bottom: 1px solid {t['axis']}; border-right: 1px solid {t['axis']}; padding: 6px 8px; font-weight: 600; }}
QHeaderView::section:last {{ border-right: none; }}
QLabel#infoHint {{ color: {t['ink2']}; border: 1px solid {t['axis']}; border-radius: 8px; font-weight: 700;
  font-size: 10px; font-family: Georgia, serif; background: {t['surface']}; }}
QLabel#infoHint:hover {{ color: {t['accent']}; border-color: {t['accent']}; }}
#sideStatus {{ background: transparent; }}
QScrollArea#sideScroll, QScrollArea#sideScroll > QWidget#qt_scrollarea_viewport {{ background: transparent; border: none; }}
QScrollArea#sideScroll QScrollBar::handle:vertical {{ min-height: 8px; }}
QLabel#sideLine {{ color: {t['ink']}; font-size: 10pt; }}
QLabel#sideHeader {{ color: {t['ink2']}; font-size: 9pt; font-weight: 600; letter-spacing: 0.5px; }}
QToolButton#sideCaret {{ color: {t['ink2']}; border: none; padding: 0; }}
QToolButton#sideCaret:hover {{ color: {t['accent']}; }}
QPushButton#dismiss {{ padding: 0; border: none; background: transparent; color: {t['ink2']}; font-size: 13px; }}
QPushButton#dismiss:hover {{ color: {t['ink']}; background: {t['grid']}; border-radius: 13px; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {t['border']}; }}
QTabBar::tab {{ background: transparent; color: {t['ink2']}; padding: 8px 18px; border: none;
  border-bottom: 2px solid transparent; margin-right: 4px; }}
QTabBar::tab:selected {{ color: {t['ink']}; border-bottom: 2px solid {t['accent']}; font-weight: 600; }}
QTabBar::tab:hover {{ color: {t['ink']}; }}
QHeaderView::section:hover {{ color: {t['ink']}; }}
QProgressBar {{ border: none; background: {t['grid']}; border-radius: 3px; height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {t['accent']}; border-radius: 3px; }}
QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator, QTableView::indicator {{
  width: 16px; height: 16px; border: 1px solid {t['axis']}; background: {t['surface']}; }}
QCheckBox::indicator, QTableView::indicator {{ border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover, QTableView::indicator:hover {{ border-color: {t['accent']}; }}
QCheckBox::indicator:checked, QTableView::indicator:checked {{
  background: {t['accent']}; border-color: {t['accent']}; image: url({t['arrows']['check']}); }}
QRadioButton::indicator:checked {{ background: {t['accent']}; border-color: {t['accent']}; image: url({t['arrows']['dot']}); }}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{ background: {t['grid']}; border-color: {t['border']}; }}
QCheckBox::indicator:checked:disabled {{ background: {t['axis']}; border-color: {t['axis']}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QTimeEdit:focus, QPlainTextEdit:focus {{
  border-color: {t['accent']}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QTimeEdit:disabled, QComboBox:disabled {{
  color: {t['ink2']}; background: {t['grid']}; }}
QTextBrowser {{ background: {t['field']}; border: 1px solid {t['field_border']}; border-radius: 8px; padding: 6px; }}
QPlainTextEdit[readOnly="true"]:focus, QTextBrowser:focus {{ border-color: {t['field_border']}; }}
QStatusBar {{ background: {t['surface']}; border-top: 1px solid {t['border']}; }}
QToolTip {{ background: {t['surface']}; color: {t['ink']}; border: 1px solid {t['border']}; padding: 4px 6px; }}
"""
