# Third-party notices

FrameMedic's own code is MIT-licensed (see `LICENSE`). It was written for this project and does
not include code copied from other media tools.

## Included in the Windows executable

| Component | Version | License | Notes |
|---|---|---|---|
| Python runtime | 3.13 or later (the version used for the build) | PSF License 2.0 | https://docs.python.org/3/license.html |
| Qt for Python (PySide6-Essentials) | 6.12.1 | LGPL-3.0-only (also GPL-2.0/3.0) | Used under the LGPL-3.0. https://www.qt.io/qt-for-python |
| Shiboken6 | 6.12.1 | LGPL-3.0-only (also GPL-2.0/3.0) | Used under the LGPL-3.0. Part of Qt for Python. |
| Qt 6 libraries (QtCore, QtGui, QtWidgets and platform/image plugins), shipped with PySide6 | 6.12.1 | LGPL-3.0-only | Source: https://code.qt.io |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later with the bootloader exception | The exception allows distributing the bundled program under any license. |
| Inno Setup (setup and uninstall programs in `FrameMedic-Setup.exe`) | 6 | Inno Setup License (free, including commercial use) | https://jrsoftware.org/files/is/license.txt |

**About the LGPL components.** Qt and PySide6 are used unmodified and loaded as separate dynamic
libraries. You may replace them with your own builds:

- Build from source with `build.ps1 -OneDir`. This produces a folder build where the Qt and
  PySide6 DLLs sit next to the program and can be swapped directly.
- Or use any PySide6 version with the source code in this repository (`python -m framemedic`).

The LGPL-3.0 text is at https://www.gnu.org/licenses/lgpl-3.0.html, and the corresponding Qt
source is at https://code.qt.io.

Qt Charts is **not** used (it isn't LGPL-licensed). Every chart is drawn by the app's own code.

## Used only to build (not shipped)

| Tool | License |
|---|---|
| PyInstaller 6.22.3 | GPL-2.0-or-later with the bootloader exception |
| Inno Setup 6 compiler | Inno Setup License |
| pyinstaller-hooks-contrib | Apache-2.0 / GPL-2.0 (dual) |
| altgraph 0.17.5 | MIT |
| pefile 2024.8.26 | MIT |
| packaging 26.4 | Apache-2.0 OR BSD-2-Clause |
| setuptools 84.2.1 | MIT |
| pywin32-ctypes 0.2.3 | BSD-3-Clause |

## External programs (not included; you install them yourself)

| Program | License | Used for |
|---|---|---|
| FFmpeg (`ffmpeg`, `ffprobe`) | LGPL-2.1+ / GPL-2.0+ depending on the build | Required. Reads and decodes video. |
| smartmontools (`smartctl`) | GPL-2.0 | Optional. Detailed drive health. |

FrameMedic runs these as separate programs and never links to or redistributes them.

## Services it can connect to (not included; you run them yourself)

| Service | License | Used for |
|---|---|---|
| Sonarr | GPL-3.0 | Optional. Replacing broken episodes. |
| Radarr | GPL-3.0 | Optional. Replacing broken movies. |
| Plex Media Server | Proprietary | Optional. Checking first what it couldn't play; pausing scans while it transcodes. |
| Jellyfin | GPL-2.0 | Optional. As for Plex. |
| Emby Server | Proprietary | Optional. As for Plex. |
| Kometa | MIT | Optional. Connection details can be imported from its `config.yml`. |

They're reached only through their public HTTP APIs (Kometa's file is only read), and none of their
code is included. All names are trademarks of their respective owners, and this project isn't
affiliated with any of them.
