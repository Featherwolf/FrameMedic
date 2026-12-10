"""PDF report via Qt's own PDF writer (charts are rendered by the app's chart widgets)."""
from __future__ import annotations

import html
import os
import sys

from .. import APP_NAME, __version__, reports
from ..util import compact, fmt_ts, human_size


def _ensure_app():
    # the chart widgets need a full QApplication (a bare QGuiApplication makes Qt abort)
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        if "QT_QPA_PLATFORM" not in os.environ:
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
            # the offscreen platform doesn't know where Windows keeps its fonts
            fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
            if os.path.isdir(fonts):
                os.environ.setdefault("QT_QPA_FONTDIR", fonts)
        app = QApplication(sys.argv[:1])
    return app


def export_pdf(con, path: str, ctx=None) -> str:
    _ensure_app()
    from PySide6.QtCore import QMarginsF, QSizeF, QUrl
    from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument
    from . import charts, theme

    s = reports.summary(con, ctx)
    c, tot = s["counts"], s["files"] or 0
    E = lambda x: html.escape(str(x))
    doc = QTextDocument()
    W = 700

    def chart_img(widget, name, w, h):
        img = widget.render_image(w, h)
        doc.addResource(QTextDocument.ImageResource, QUrl(name), img)
        return f'<p><img src="{name}" width="{w}" height="{h}"></p>'

    seg = charts.SegmentedBar()
    seg.set_parts([(reports.VERDICT_LABEL[k], c[k], k) for k in reports.VERDICT_ORDER])
    libs = charts.LibraryBars()
    libs.set_rows([((lib["root"] or "?") + (f"  ·  {lib['service']}" if lib["service"] else ""), lib["total"],
                    [(reports.VERDICT_LABEL[k], lib["counts"].get(k, 0), k) for k in reports.VERDICT_ORDER])
                   for lib in s["libraries"]])
    cols = charts.ColumnChart()
    cols.set_data([r["started"] for r in s["runs"]],
                  [("Corrupt found", 0, [r["new_corrupt"] for r in s["runs"]]),
                   ("Replaced", 1, [r["replaced"] for r in s["runs"]])])
    st = theme.LIGHT["status"]
    sw = lambda col: f'<span style="color:{col}">&#9632;</span>'
    legend = "&nbsp;&nbsp; ".join(f'{sw(st[k])} {reports.VERDICT_LABEL[k]} {c[k]:,}' for k in reports.VERDICT_ORDER if c[k])
    P = [f"<h1 style='font-size:20pt'>Library health report</h1>",
         f"<p style='color:#666'>{E(APP_NAME)} {__version__} · generated {fmt_ts(s['generated'])}</p>",
         "<table cellpadding=6 width=100%><tr>" + "".join(
             f"<td><span style='color:#666'>{E(l)}</span><br><span style='font-size:15pt'><b>{E(v)}</b></span></td>"
             for l, v in (("Files", compact(tot)), ("Deep-checked", f"{100 * s['deep'] / max(tot, 1):.0f}%"),
                          ("Corrupt", f"{c['corrupt']:,}"), ("Suspect", f"{c['suspect']:,}"),
                          ("Replacing", f"{len(s['in_progress'])}"), ("Needs attention", f"{len(s['attention'])}"))) +
         "</tr></table>",
         f"<h3>Verdicts across {tot:,} files</h3>", chart_img(seg, "seg", W, 28), f"<p>{legend}</p>"]
    if s["libraries"]:
        P += ["<h3>By library</h3>", chart_img(libs, "libs", W, max(60, 46 * len(s['libraries']))),
              "<p>" + "&nbsp;&nbsp; ".join(f'{sw(st[k])} {reports.VERDICT_LABEL[k]}' for k in reports.VERDICT_ORDER) + "</p>"]
    if s["runs"]:
        P += ["<h3>Problems found and replaced per run</h3>", chart_img(cols, "cols", W, 200),
              f"<p>{sw(theme.LIGHT['series'][0])} Corrupt found &nbsp;&nbsp; {sw(theme.LIGHT['series'][1])} Replaced</p>"]
    if s["attention"]:
        P.append("<h3>Needs attention</h3><table border=0 cellpadding=4 width=100%><tr><th align=left>Item</th>"
                 "<th align=left>Why</th><th align=left>Note</th></tr>")
        for a in s["attention"][:100]:
            P.append(f"<tr><td>{E(a['label'] or a['path'])}</td><td>{E((a['reason'] or '')[:150])}</td>"
                     f"<td>{E(a['note'] or '')}</td></tr>")
        P.append("</table>")
    rows = reports.flagged_rows(con, limit=300)
    if rows:
        P.append(f"<h3>Flagged files ({c['corrupt'] + c['suspect']:,})</h3><table cellpadding=3 width=100%>"
                 "<tr><th align=left>Verdict</th><th align=left>File</th><th align=right>Size</th><th align=left>Problem</th></tr>")
        for r in rows:
            col = st.get(r["verdict"], "#666")
            P.append(f"<tr><td>{sw(col)} {E(reports.VERDICT_LABEL.get(r['verdict']))}</td><td style='font-size:8pt'>{E(r['path'])}</td>"
                     f"<td align=right>{human_size(r['size'])}</td><td style='font-size:8pt'>{E(r['problem'][:200])}</td></tr>")
        P.append("</table>")
    if s["drives"]:
        P.append("<h3>Drive health</h3><table cellpadding=3 width=100%><tr><th align=left>Disk</th><th align=left>Model</th>"
                 "<th align=left>Status</th><th align=left>Detail</th></tr>")
        for d in s["drives"]:
            col = {"healthy": st["ok"], "warning": st["suspect"], "failing": st["corrupt"]}.get(d["status"], "#666")
            P.append(f"<tr><td>{E(d['disk'])}</td><td>{E(d['model'])}</td><td>{sw(col)} {E(d['status'])}</td>"
                     f"<td style='font-size:8pt'>{E(d['detail'])}</td></tr>")
        P.append("</table>")
    doc.setDefaultStyleSheet("body{font-family:'Segoe UI';font-size:9pt;color:#191919} th{color:#666}")
    doc.setHtml("<body>" + "".join(P) + "</body>")
    w = QPdfWriter(path)
    w.setPageSize(QPageSize(QPageSize.A4))
    w.setPageMargins(QMarginsF(14, 14, 14, 14), QPageLayout.Millimeter)
    w.setResolution(110)
    w.setTitle("Library health report")
    w.setCreator(APP_NAME)
    doc.setPageSize(QSizeF(w.width(), w.height()))
    doc.print_(w)
    return path
