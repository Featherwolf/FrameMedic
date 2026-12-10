<p align="center"><img src="docs/icon.png" width="96" alt="FrameMedic icon"></p>

# FrameMedic

Finds video files in your media library that are corrupt, truncated or won't decode, and (if you
let it) has **Sonarr** or **Radarr** replace them with fresh downloads. It runs every night,
gently, and works through even very large libraries a little at a time.

![Dashboard](docs/screenshots/dashboard.png)

## What it does

- **Two-tier checks.**
  - A *quick check* (ffprobe) on every file confirms it opens, has video and a real duration.
  - A *deep check* decodes short samples spread through each file, plus one near the end to catch
    truncated downloads. It works through the library gradually, newest files first.
- **Silent corruption (bitrot).** Every file that passes its checks gets a SHA-256 checksum, which
  is re-verified on a schedule (default every 90 days). Files are read in full, gradually, at low
  priority. A checksum that changes while the file's size and modified date don't is reported as
  silent corruption. It's report-only by default, or can be set to replace automatically.
- **More problems caught.**
  - Zero-filled (never written) data from incomplete downloads or copies.
  - Files much shorter than the runtime Sonarr/Radarr expect: samples, trailers, wrong or cut-off files.
  - Picture that's black or frozen, or audio that's silent, across most samples.
- **Junk and leftovers.** Programs, scripts and shortcuts in library folders (a common way malware
  hides in downloads), and partial downloads and leftover archives, are listed for review. You can
  move them to quarantine with a click. Nothing is touched automatically.
- **Careful verdicts.** Every file ends up as one of:
  - **OK**
  - **Suspect**: reported only, never replaced automatically
  - **Corrupt**: clear damage
  - **Ignored**: you marked it as fine

  Common false alarms are handled: decoder warnings right after a jump, HEVC "hev1" files,
  video that ends before the audio, wrong frame-rate metadata, and GPU decoder hiccups.
- **Safe replacement.**
  1. Each corrupt file is first *moved to a quarantine folder on the same drive* (instant, and
     recoverable).
  2. Then Sonarr/Radarr delete their record and search for a new copy.
  3. A per-run limit applies, and nothing already in the download queue is touched.
  4. If an item goes bad a second time, the bad release is blocklisted and the item is flagged for you.
  5. A safety brake stops everything if a run suddenly finds many new problems (usually a drive
     issue), and so does a failing disk.
- **Dashboard and reports.** Health overview, per-library breakdown, problems per night,
  coverage over time. Also the average time to scan a file, with an estimate of how many nights
  the remaining checks need. Export to HTML, PDF or CSV.
- **Setup check.** The dashboard lists anything wrong or improvable in the setup, each with a
  button to the page that fixes it. For example:
  - a missing API key or an unreachable library folder
  - automatic runs switched off, or a missing scheduled task
  - a drive reporting problems, or low free space
  - a backlog that will take months at the current pace
  - corrupt files waiting while replacement is off
- **Connections.**
  - Any number of Sonarr and Radarr instances, with remote-to-local path mapping for Docker or
    another machine.
  - Optional Plex, which flags files Plex couldn't analyse and pauses checks while Plex is
    transcoding.
  - Can import connections from a Kometa `config.yml`.
- **Drive health.** SMART data via smartmontools, with Windows' own disk health filling in for
  disks smartctl can't read.
- **Re-checks.** Suspect files are re-checked on a schedule. Replacements are verified after
  import. Optionally, OK files get periodic re-sampling at new points.
- **FrameMedic active hours.** Pick a daily start time and, optionally, an end time. Windows can
  cross midnight, e.g. 22:00 to 06:00. At the end time:
  - Checks in progress get a few minutes to finish, or are left for next time. A file is never
    recorded as checked unless its check completed.
  - A replacement in progress is always completed or undone.
  - Everything else continues from where it left off at the next start.

  With no end time, a run keeps going until it's done. If the app crashes or the PC restarts, the
  next run picks up from the last saved progress, and a half-done replacement is rolled back or
  finished. The dashboard says when a run paused, how far it got and when it resumes.
- **Gentle.**
  - GPU decoding for HD/4K.
  - Below-normal CPU and low disk priority.
  - Pauses while Plex is transcoding.

| | |
|---|---|
| ![Files](docs/screenshots/files.png) | ![Replacements](docs/screenshots/replacements.png) |
| ![Settings](docs/screenshots/settings.png) | ![Dark mode](docs/screenshots/dashboard-dark.png) |

## Requirements

- Windows 10 or 11
- **FFmpeg** (ffmpeg + ffprobe) and **smartmontools** (smartctl). Neither is included. Install them
  with `winget install Gyan.FFmpeg` and `winget install smartmontools.smartmontools`, or download
  them from https://ffmpeg.org/download.html and https://www.smartmontools.org/wiki/Download.
  The app finds them on PATH or in common install folders, or you can point Settings > Tools at
  them. The dashboard shows an error with download links while either is missing, and
  **Recheck for tools** clears it once they're installed.
- Sonarr v3/v4 and/or Radarr v3+ (API v3)
- Optional: Plex Media Server. Reading full SMART data from most disks needs the app to run as
  administrator.

## Getting started

1. Download `FrameMedic.exe` from Releases (or build it, below) and run it. No installer is needed.
   The exe isn't code-signed, so Windows SmartScreen may warn the first time. Choose *More info >
   Run anyway*, check the download against the `.sha256` file published with it, or build from
   source.
2. **Connections**: add Sonarr and/or Radarr (URL + API key from *Settings > General*). Press
   **Test and fetch library folders** and tick the folders to scan. If Sonarr/Radarr see the
   folders under a different path than this PC (Docker, another machine), fill in the "Same
   folder on this PC" column.
3. Press **Run now**. The first run quick-checks everything. Deep checks continue across runs.
4. Review the results on **Dashboard** and **Files**. When you're happy with what it flags, switch
   **Settings > Mode** to *Auto-replace*. Then set **FrameMedic active hours** and tick **Run
   automatically every day**.
   - Run now offers to keep to active hours or ignore them.
   - Stop finishes the checks in progress. Stop now abandons them; those files are checked next time.

The app starts in **Report only** mode and changes nothing until you switch on Auto-replace.

## Updates

FrameMedic updates itself. When a new version is out, a button appears in the status bar (it
checks at most once a day; turn this off in Settings > Updates), or use **About > Check for
updates**. The wizard:

1. shows what's new
2. downloads the new `FrameMedic.exe` from this repository's releases
3. checks it against the published SHA-256 checksum
4. swaps it in place and restarts

Your settings, results and the scheduled task are kept. Headless: `FrameMedic.exe update --install`.

## Where things are kept

- Settings, database, logs and reports: `%LOCALAPPDATA%\FrameMedic` (set `FRAMEMEDIC_HOME` to use
  another folder).
- API keys and the Plex token: **Windows Credential Manager** (entries named `FrameMedic:...`).
  They're never written to the settings file, logs or reports, and only sent in request headers.
- Quarantine: `<drive>:\FrameMedic-quarantine\<date>\...` on the same drive as each library. Every
  quarantined file has a `.json` note with its original path. Restore from the **Replacements**
  page, or move it back by hand and refresh the item in Sonarr/Radarr.

## Command line

The same exe runs headless. That's what the nightly scheduled task uses.

```
FrameMedic.exe run [--report-only] [--ignore-hours] [--minutes N] [--sample N]
FrameMedic.exe status
FrameMedic.exe check "D:\TV\Show\Season 1\file.mkv"
FrameMedic.exe export html|pdf|csv [--what flagged|all|replacements|runs] [--out FILE]
FrameMedic.exe quarantine | restore <id> | unbrake
FrameMedic.exe ignore|replace|unmark "<path>"
FrameMedic.exe recheck suspect corrupt
FrameMedic.exe schedule install|remove|status
FrameMedic.exe set-key <connection name>|plex
FrameMedic.exe update [--install]
```

## Releases and code signing

Release builds are made by GitHub Actions from this repository whenever a version tag is pushed
(`.github/workflows/release.yml`), so the published exe comes straight from the public source. Free
code signing through the SignPath Foundation is being set up. See
[CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md) and [docs/SIGNING.md](docs/SIGNING.md). Until it's
approved, releases are unsigned.

## Build from source

```powershell
git clone <this repo>
cd FrameMedic
powershell -ExecutionPolicy Bypass -File build.ps1          # dist\FrameMedic.exe
powershell -ExecutionPolicy Bypass -File build.ps1 -OneDir  # dist\FrameMedic\ (folder build)
```

Run from source without building: `python -m pip install PySide6-Essentials`, then
`cd src; python -m framemedic`. Run the tests with `python -m unittest discover -s tests`.

To try the app without a real library: `python tools/demo_data.py demo-home`, then
`set FRAMEMEDIC_HOME=demo-home` and start the app.

## How a file is judged

| Result | When |
|---|---|
| **Corrupt** | ffprobe can't open it; no video stream; no or too-short duration; zero-filled (unwritten) data; shorter than a quarter of its expected runtime; a sample decodes nothing (even after retrying with the decoder primed); the file's data stops well before its stated length; or the decode errors across all samples reach the corrupt threshold (default 20) |
| **Suspect** | errors reach the suspect threshold (default 5); a sample decodes too few frames compared with the file's own norm; a decode timed out; no audio track; Plex couldn't analyse it; the file is shorter than half its expected runtime; the picture is black or frozen, or the audio silent, in most samples; or its checksum changed although the file wasn't modified (bitrot) |
| **OK** | none of the above |

All of these thresholds can be changed in Settings. The deep check samples about a minute of each
file, so a single tiny glitch can slip past it. The checksums cover the whole file, and once a
file's checksum is taken, any later change to its content is caught.

Not detected: audio slightly out of sync, poor-quality or fake (upscaled) releases, and wrong
language tracks.

## License

MIT, see [LICENSE](LICENSE). Third-party components and their licenses are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). FFmpeg and smartmontools are separate programs you
install yourself; they're not bundled. Sonarr, Radarr, Plex and Kometa are trademarks of their
respective owners, and this project isn't affiliated with them.
