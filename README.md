<p align="center"><img src="docs/icon.png" width="96" alt="FrameMedic icon"></p>

<h1 align="center">FrameMedic</h1>

<p align="center">
  <b>Find broken videos before you press play.</b><br>
  Corrupt, truncated and bit-rotted files, found night by night<br>
  and replaced through Sonarr or Radarr without ever risking a good one.
</p>

<p align="center">
  <a href="https://github.com/Featherwolf/FrameMedic/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/Featherwolf/FrameMedic?color=0f766e"></a>
  <a href="https://github.com/Featherwolf/FrameMedic/actions/workflows/release.yml"><img alt="Release build" src="https://github.com/Featherwolf/FrameMedic/actions/workflows/release.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/Featherwolf/FrameMedic?color=0f766e"></a>
  <img alt="Windows 10/11" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0f766e">
  <a href="https://ko-fi.com/feather_wolf"><img alt="Support FrameMedic on Ko-fi" src="https://img.shields.io/badge/Ko--fi-Support%20FrameMedic-FF5E5B?logo=kofi&logoColor=white"></a>
</p>

<p align="center">
  <a href="https://github.com/Featherwolf/FrameMedic/releases/latest"><b>Download</b></a> ·
  <a href="#why-framemedic">Why FrameMedic</a> ·
  <a href="#how-it-compares">How it compares</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="docs/GUIDE.md">User guide</a> ·
  <a href="ROADMAP.md">Roadmap</a> ·
  <a href="#faq">FAQ</a>
</p>

![Dashboard](docs/screenshots/dashboard.png)

## Why FrameMedic

<table>
<tr>
<td width="33%" valign="top">
<h4>🔍 Thorough, and it finishes</h4>
Samples decoded throughout every file, checks for cut-off data and zero-filled holes, and SHA-256
checksums against bitrot. All without decoding every frame.
</td>
<td width="33%" valign="top">
<h4>🎯 Damage, not noise</h4>
Knows the harmless messages good remuxes make ffmpeg print, double-checks on the CPU, and stops
itself if many files fail the same way.
</td>
<td width="33%" valign="top">
<h4>🛡️ Never risks a good file</h4>
Report-only by default. Quarantine first, the new copy verified, the old one deleted later, and every
deletion logged.
</td>
</tr>
<tr>
<td width="33%" valign="top">
<h4>🧭 Likely problems first</h4>
New downloads first, then the warning signs in the order you choose: files your media server couldn't read,
short runtimes, folders with known damage and more.
</td>
<td width="33%" valign="top">
<h4>🪟 A real Windows app</h4>
Installer, setup wizard, a dashboard that shows the scan in progress (stop it from anywhere), tray icon,
nightly scans in your hours, and decoding on the GPU you choose. No Docker needed.
</td>
<td width="33%" valign="top">
<h4>🔓 Open and accountable</h4>
MIT licensed, no telemetry, keys in Windows Credential Manager. Every release is independently
reviewed and built from the public source.
</td>
</tr>
</table>

> [!TIP]
> FrameMedic is free and open source. If it saves you from a broken episode or a dying drive,
> please consider [supporting it on Ko-fi](https://ko-fi.com/feather_wolf). ☕

## How it compares

| | Structure scanners | Full-decode checks | **FrameMedic** |
|---|:---:|:---:|:---:|
| Won't open, broken headers | ✅ | ✅ | ✅ |
| Damage inside the video or audio | ❌ | ✅ slow | ✅ |
| Cut-off downloads, zero-filled holes | ⚠️ some | ⚠️ some | ✅ |
| Silent bitrot | ⚠️ some | ❌ | ✅ |
| Wrong or too-short content | ❌ | ❌ | ✅ |
| Replaces bad files | ⚠️ deletes first | ❌ | ✅ verified, then deleted |
| Brakes, daily limits, one-click restore | ❌ | ❌ | ✅ |

<sub>Structure scanners read each file's layout (ffprobe, MediaInfo). Full-decode checks run every frame
through a decoder (`ffmpeg -f null` scripts, Tdarr's thorough health check). Features vary by tool and
version, so check each project's docs.</sub>

## What it catches

| | Problem | How it's spotted |
|:---:|---|---|
| 🧱 | Won't open, junk or zeroed header | Quick check of every file |
| ✂️ | Cut-off or incomplete download | Where the data really stops |
| 🕳️ | Zero-filled holes | Sampled blocks, exact count while checksumming |
| 🎞️ | Damage inside the video or audio | Samples decoded throughout the file |
| ⏱️ | Far shorter than it should be | Runtime from Sonarr/Radarr |
| 🧬 | Silent corruption (bitrot) | SHA-256, re-verified on a schedule |
| 🔇 | Black or frozen picture, silent audio | ffmpeg's detectors on the samples |
| 🦠 | Programs or shortcuts in library folders | Listed for your review |
| 💽 | A failing disk | SMART data; replacements pause |

**Suspect** files are only reported. **Corrupt** files can be replaced automatically once you switch
that on. [How a file is judged →](docs/GUIDE.md#how-a-file-is-judged)

## Safe by design

- **Report-only out of the box.** Nothing moves until you turn on Auto-replace.
- **Quarantine, not delete.** Bad files are moved aside first. Restore them with one click.
- **The new copy is verified.** The original is deleted only after the new copy arrives, passes its
  own check, and waits out a quarantine period (14 days by default).
- **Brakes.** Daily limits, and a pause if one night finds too much or many files fail the same
  way.
- **Logged.** Every permanent deletion goes in a deletion log.
- **Crash-safe.** A run that stops part-way never leaves a replacement half-done.
- **Works with Sonarr/Radarr.** The bad release is blocklisted, nothing is replaced while they can't download,
  their download progress shows as it happens, and new downloads are checked soon after they arrive.

[Every safety rule →](docs/GUIDE.md#safety-in-detail)

## Get started

1. **Download** [`FrameMedic-Setup.exe`](https://github.com/Featherwolf/FrameMedic/releases/latest)
   and run it. No admin needed. There's a portable `FrameMedic-Portable.exe` too.
2. **Install FFmpeg and smartmontools** (free) if you haven't:
   ```powershell
   winget install Gyan.FFmpeg
   winget install smartmontools.smartmontools
   ```
3. **Follow the setup wizard.** Add Sonarr/Radarr, or plain folders, and pick when to check.
4. **Review the dashboard.** When you trust what it flags, switch on Auto-replace.

**Needs:** Windows 10/11. Sonarr v3/v4 or Radarr v3+ to replace files; Plex, Jellyfin or Emby are optional.
[Full install notes →](docs/GUIDE.md#installing-and-first-run)

## Screenshots

| | |
|---|---|
| ![Dashboard, dark](docs/screenshots/dashboard-dark.png) | ![Files](docs/screenshots/files.png) |
| ![Replacements and quarantine](docs/screenshots/replacements.png) | ![Settings: deep-check order](docs/screenshots/settings.png) |
| ![Connections](docs/screenshots/connections.png) | ![Plex, Jellyfin and Emby, dark](docs/screenshots/connections-servers-dark.png) |
| ![Drive health](docs/screenshots/drives.png) | ![First-time setup](docs/screenshots/setup-wizard.png) |
| ![What's new](docs/screenshots/whats-new.png) | |

<sub>Screenshots use invented demo data.</sub>

## FAQ

<details>
<summary><b>Will it delete my files?</b></summary>

Not by itself. In the default Report-only mode it changes nothing. In Auto-replace mode a corrupt
file goes to quarantine, and is deleted only after its replacement has arrived and passed its own
check, 14 days later by default.
</details>

<details>
<summary><b>How do I share my logs when asking for help?</b></summary>

**Activity log > Export logs...** saves a zip to your Downloads folder. The default, *De-identified*, replaces
file and folder names, server addresses, your Windows user name and similar details with placeholders such as
`<folder 3>`, for attaching to a GitHub issue (have a look first). API keys and tokens are always removed. Nothing is
sent anywhere.
</details>

<details>
<summary><b>Does it work without Sonarr or Radarr?</b></summary>

Yes. Add plain folders, or switch a connection to *scan only*. FrameMedic reports what it finds (or
holds broken files in quarantine if you choose), but can't fetch replacements without them.
</details>

<details>
<summary><b>What if the new copy is broken too?</b></summary>

FrameMedic never replaces the same file twice on its own: it keeps both copies and asks you. If the new
download really is broken, select it on the Replacements page and press *Report broken download*: it
copies the release name and, for a site you've listed in Settings, opens it so you can find the release and
report it.
</details>

<details>
<summary><b>How long does the first pass take?</b></summary>

The quick check covers a large library in a night or two. Deep checks and checksums take longer; the
dashboard shows how many nights are left. GPU decoding and longer active hours speed it up.
</details>

<details>
<summary><b>Why does Windows warn when I run it?</b></summary>

Releases aren't code-signed.
Choose *More info > Run anyway*, or compare the download with its published `.sha256`. Every release
is built from this repository by GitHub Actions.
</details>

<details>
<summary><b>What can't it detect?</b></summary>

Audio slightly out of sync, poor-quality or fake upscaled releases, and wrong language tracks.
</details>

## More

- 📖 **[User guide](docs/GUIDE.md):** features in full, the command line, updates and rolling back,
  where things are kept, uninstalling.
- 🗺️ **[Roadmap](ROADMAP.md):** Linux and Docker, audio and photo checking, finding duplicates.
- 🛠️ **[Build from source](docs/GUIDE.md#build-from-source)**.
- 🐞 **[Issues](https://github.com/Featherwolf/FrameMedic/issues):** bug reports and ideas.
- ⭐ **Star the repo** to help other media collectors find it.

<p align="center">
  <a href="https://ko-fi.com/feather_wolf"><img alt="Support FrameMedic on Ko-fi" src="https://img.shields.io/badge/Ko--fi-Buy%20me%20a%20coffee-FF5E5B?logo=kofi&logoColor=white&style=for-the-badge"></a>
</p>

## License

MIT, see [LICENSE](LICENSE). Third-party licenses are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
FFmpeg and smartmontools are separate programs, not bundled. Sonarr, Radarr, Plex, Jellyfin, Emby and Kometa are
trademarks of their owners, and FrameMedic isn't affiliated with them.
