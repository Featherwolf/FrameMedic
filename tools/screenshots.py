"""Dev tool: open the main window, visit every page and save a PNG of each.

    python tools/screenshots.py <out-dir> [--dark]

Point FRAMEMEDIC_HOME at a demo data folder first (see tools/demo_data.py) so no real
library paths end up in screenshots."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from PySide6.QtCore import QTimer, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "screenshots"
    os.makedirs(out, exist_ok=True)
    dark = "--dark" in sys.argv
    os.environ["FRAMEMEDIC_DEMO"] = "1"     # demo folders don't exist on this PC: skip those setup checks
    app = QApplication(sys.argv[:1])
    if dark:
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    from framemedic import engine
    from framemedic.gui import app as gapp, theme
    engine.setup_logging()
    theme.apply(app)
    gapp.MainWindow.first_run_hint = lambda self: None
    w = gapp.MainWindow()
    w.resize(1280, 900)
    w.show()
    names = [p[0] for p in gapp.PAGES] + ["about"]
    suffix = "-dark" if dark else ""

    def dialogs():
        """The update wizard (with example release data) and the junk review dialog."""
        from framemedic import updater
        from framemedic.gui.dialog_junk import JunkDialog
        from framemedic.gui.dialog_update import UpdateDialog
        updater.current_exe = lambda: r"C:\Apps\FrameMedic\FrameMedic.exe"
        info = {"version": "0.2.0", "tag": "v0.2.0", "size": 40 * 1024 * 1024, "page": updater.PAGE,
                "notes": "- Example: what's new in the next version.\n- Bug fixes and improvements.",
                "exe_url": "", "sha_url": ""}
        for name, dlg in (("update-wizard", UpdateDialog(w, info)), ("junk-review", JunkDialog(w.con, w.ctx(), w))):
            dlg.show()
            app.processEvents()
            dlg.grab().save(os.path.join(out, f"{name}{suffix}.png"))
            dlg.close()
    state = {"i": 0}

    def step():
        i = state["i"]
        if i > 0:
            w.grab().save(os.path.join(out, f"{i:02d}-{names[i - 1]}{'-dark' if dark else ''}.png"))
        if i >= len(names):
            dialogs()
            app.quit()
            return
        w.nav.setCurrentRow(i)
        state["i"] += 1
        QTimer.singleShot(1500, step)

    QTimer.singleShot(1200, step)
    app.exec()


if __name__ == "__main__":
    main()
