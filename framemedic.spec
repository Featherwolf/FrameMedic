# PyInstaller spec. Build with build.ps1 (it sets ONEDIR=1 for the folder build).
import os

ONEDIR = os.environ.get("ONEDIR") == "1"
NAME = "FrameMedic"

# Qt modules the app never uses (keeps the exe smaller)
EXCLUDES = ["PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
            "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
            "PySide6.QtDBus", "PySide6.QtConcurrent", "PySide6.QtXml", "PySide6.QtSvg",
            "PySide6.QtSvgWidgets", "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtUiTools",
            "tkinter", "unittest", "pydoc_data"]

a = Analysis(
    ["src/launcher.py"],
    pathex=["src"],
    datas=[("THIRD_PARTY_NOTICES.md", "."), ("LICENSE", "."), ("CHANGELOG.md", ".")],
    hiddenimports=[],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)

if ONEDIR:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=NAME, console=False,
              icon="assets/app.ico", version="assets/version.txt", upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name=NAME, console=False,
              icon="assets/app.ico", version="assets/version.txt", upx=False, runtime_tmpdir=None)
