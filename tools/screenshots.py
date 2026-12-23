"""Dev tool: open the main window, visit every page and save a PNG of each.

    python tools/screenshots.py <out-dir> [--dark] [--all]

--all also captures every Settings tab and the other dialogs.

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
        from framemedic import settings as settings_mod   # (the demo folder's own setting: offscreen Qt can ignore
        s = settings_mod.load()                            # the colour scheme asked for above)
        s["ui"]["theme"] = "dark"
        settings_mod.save(s)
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
        # the setup wizard (on its Quarantine page) and What's new
        from framemedic.gui import wizard
        from framemedic.gui.dialog_versions import WhatsNewDialog
        wz = wizard.SetupWizard(w)
        wz.show()
        while wz.currentId() not in (wizard.P_QUAR, -1) and wz.currentId() != wizard.P_FINISH:
            wz.next()
            app.processEvents()
        for _ in range(10):
            app.processEvents()
        wz.grab().save(os.path.join(out, f"setup-wizard{suffix}.png"))
        wz.close()
        wn = WhatsNewDialog(w, last_seen=None)
        wn.show()
        for _ in range(10):
            app.processEvents()
        wn.grab().save(os.path.join(out, f"whats-new{suffix}.png"))
        wn.close()
        if "--all" not in sys.argv:
            return
        # everything else, for reviewing the look of the whole app
        from PySide6.QtWidgets import QMessageBox
        from framemedic import settings as settings_mod
        from framemedic.gui.page_connections import ConnectionDialog
        from framemedic.gui.page_files import TextDialog
        extra = []
        conns = settings_mod.load()["connections"]
        if conns:
            extra.append(("connection-dialog", ConnectionDialog(conns[0], w)))
        fp = w.pages["files"]
        if fp.model.rows:
            r = w.con.execute("SELECT path FROM files WHERE pkey=?", (fp.model.rows[0]["pkey"],)).fetchone()
            extra.append(("file-details", TextDialog(w, "File details", (r[0] if r else "") + "\n\nVerdict: Corrupt")))
        box = QMessageBox(w)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Turn on auto-replace")
        box.setText("From the next run, up to 5 corrupt files per run will be moved to a quarantine folder and "
                    "Sonarr/Radarr will be told to download a new copy.\n\nTurn on auto-replace?")
        box.addButton("Turn on", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        extra.append(("confirm-box", box))
        for name, dlg in extra:
            dlg.show()
            for _ in range(10):
                app.processEvents()
            dlg.grab().save(os.path.join(out, f"{name}{suffix}.png"))
            dlg.close()
        m = w.run_menu.menu()                      # the Run menu
        m.popup(w.run_menu.mapToGlobal(w.run_menu.rect().topRight()))
        for _ in range(10):
            app.processEvents()
        m.grab().save(os.path.join(out, f"run-menu{suffix}.png"))
        m.hide()
        cp = w.pages["connections"]                # scrolled down to Plex, Jellyfin and Emby
        w.go_to("connections")
        from PySide6.QtWidgets import QScrollArea
        sa = cp.findChild(QScrollArea)
        if sa is not None and getattr(cp, "media_cards", None):
            sa.ensureWidgetVisible(cp.media_cards["jellyfin"], 0, 300)
        for _ in range(10):
            app.processEvents()
        w.grab().save(os.path.join(out, f"connections-servers{suffix}.png"))
        sp = w.pages["settings"]
        w.go_to("settings")
        for i in range(sp.tabs.count()):
            sp.tabs.setCurrentIndex(i)
            for _ in range(10):
                app.processEvents()
            w.grab().save(os.path.join(out, f"settings-tab{i}-{sp.tabs.tabText(i).lower()}{suffix}.png"))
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

    QTimer.singleShot(5000, step)       # let the dashboard notices (worked out in the background) arrive
    app.exec()
    gapp.shutdown_window(w)


if __name__ == "__main__":
    main()
