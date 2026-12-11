<p align="center"><img src="docs/icon.png" width="96" alt="FrameMedic icon"></p>

<h1 align="center">FrameMedic</h1>

<p align="center">
  Finds corrupt, truncated and bit-rotted videos before you press play,<br>
  and has Sonarr or Radarr replace them, without ever putting a good file at risk.
</p>

<p align="center">
  <a href="https://github.com/Featherwolf/FrameMedic/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/Featherwolf/FrameMedic?color=0f766e"></a>
  <a href="https://github.com/Featherwolf/FrameMedic/actions/workflows/release.yml"><img alt="Release build" src="https://github.com/Featherwolf/FrameMedic/actions/workflows/release.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/Featherwolf/FrameMedic?color=0f766e"></a>
  <img alt="Windows 10/11" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0f766e">
  <a href="https://ko-fi.com/feather_wolf"><img alt="Support FrameMedic on Ko-fi" src="https://img.shields.io/badge/Ko--fi-Support%20FrameMedic-FF5E5B?logo=kofi&logoColor=white"></a>
</p>

![Dashboard](docs/screenshots/dashboard.png)

Big media libraries quietly collect broken files: downloads that stopped halfway, copies with
holes in them, files the player chokes on, and bits that flip on disk years later. You usually
find them halfway through an episode. FrameMedic finds them first:

1. It checks every file in your Sonarr and Radarr libraries (or any folder), a little each night.
2. It shows what's wrong on a dashboard.
3. When you're ready, it quarantines the bad files and asks Sonarr/Radarr for new copies.

## Why FrameMedic

Most integrity checkers either skim each file's structure or decode every frame of every file.
Skimming misses damage inside the stream. Decoding everything takes weeks on a big library. And a
checker that cries wolf on perfectly good 4K remuxes, or deletes a file before its replacement has
turned up, is worse than none. FrameMedic is built to avoid all three:

- **Thorough, and still able to finish.** Every file gets a quick structural check first. Deep
  checks then decode samples spread through the whole file, find where its data really stops, and
  count zero-filled blocks. A SHA-256 checksum catches silent bitrot on later passes. New downloads
  are checked the first night, and the files most likely to be broken go first.
- **Tells real damage from decoder noise.** Good remuxes make ffmpeg print messages that look like
  errors: HEVC files jumped into mid-stream, subtitle tracks, GPU decoder hiccups. FrameMedic knows
  them. A file judged only on its error count must fail a second, plain CPU decode before anything
  happens to it. And if several files suddenly fail in the same way, FrameMedic assumes the check is
  wrong, not the files, and stops until you've looked.
- **Replacing a file never risks your library.** It's report-only until you switch on Auto-replace.
  A bad file goes to quarantine, never straight to the bin. The new copy has to arrive and pass its
  own check, and the old one is deleted only after that, after a waiting period, and with an entry
  in a deletion log. Daily limits and a safety brake keep a bad night from becoming a disaster.
- **Puts the likely problems first.** Files Plex couldn't read, files shorter than Sonarr/Radarr
  expect, folders where damage was already found, and copies with an oddly low bitrate are checked
  before everything else.
- **A real Windows app.** An installer, a setup wizard, a dashboard, a tray icon, nightly runs in
  the hours you choose, and decoding on the GPU you pick. No Docker and no command line needed, though
  there's one if you want it.
- **Built to be trusted.** Open source (MIT) with no telemetry. API keys stay in Windows Credential
  Manager. Every release is built from the public source by GitHub Actions, and every change is
  reviewed adversarially against written [safety rules](docs/DEVELOPMENT.md) before it ships.

### How it compares

| | Structure scanners | Full-decode health checks | **FrameMedic** |
|---|---|---|---|
| Files that won't open, broken headers | ✓ | ✓ | ✓ |
| Damage inside the video or audio | Only what the structure shows | ✓ every frame, slow on big libraries | ✓ samples throughout every file |
| Truncated downloads, zero-filled holes | Sometimes | Sometimes | ✓ checks where the data really stops, counts zeroed blocks |
| Silent bitrot in a file that wasn't changed | Some keep checksums | – | ✓ SHA-256, re-verified on a schedule |
| Wrong or cut-short content (a sample, a trailer) | – | – | ✓ compared with the runtime Sonarr/Radarr expect |
| Replacing bad files | Some delete, then re-download | Results only | Quarantine, replace, verify the new copy, delete later, logged |
| Brakes, daily limits, restore with one click | – | – | ✓ |
| Windows app with a GUI | Varies | Varies | ✓ installer, setup wizard, tray icon |

*Structure scanners read each file's layout with tools like ffprobe or MediaInfo. Full-decode health
checks run every frame through a decoder (`ffmpeg -f null`), as scripts or tools like Tdarr's
thorough health check do. Features vary by tool and version, so check each project's own docs.*

> **FrameMedic is free and open source.** If it saves you from a broken episode or a dying drive,
> please consider [buying me a coffee on Ko-fi](https://ko-fi.com/feather_wolf). It keeps the project going. ☕

## What it catches

| Problem | How FrameMedic spots it | Result |
|---|---|---|
| Files that won't open, junk or zeroed headers | Quick check with ffprobe on every file | Corrupt |
| Truncated or incomplete downloads | Decoding near the end, and checking where the file's data really stops | Corrupt |
| Zero-filled holes (data that was never written) | Sampled blocks in the quick check; exact count while checksumming | Corrupt |
| Damage inside the video or audio | Decoding samples spread through the file and counting decode errors | Corrupt or suspect |
| Files far shorter than they should be (samples, trailers, wrong or cut-off files) | Comparing with the runtime Sonarr/Radarr expect | Corrupt or suspect |
| Silent corruption (bitrot) | SHA-256 checksum per file, re-verified on a schedule | Suspect (or corrupt, if you choose) |
| Black or frozen picture, silent audio | ffmpeg's detectors on the decoded samples | Suspect |
| Files Plex couldn't analyse | Plex reports no duration or codec | Checked first |
| Programs, scripts, shortcuts and leftover downloads in library folders | Listed during each scan (a common way malware hides in downloads) | Listed for review |
| Failing disks | SMART data (smartmontools) and Windows disk health | Replacements pause |

**Suspect** files are only reported. **Corrupt** files can be replaced automatically, once you've
switched that on. FrameMedic also avoids the usual false alarms: decoder warnings right after a jump
into the middle of a file, HEVC files that only carry their setup data at the start, video tracks
that end before the audio, wrong frame-rate metadata, and GPU decoder hiccups.

## Safe by design

- **Report-only until you say otherwise.** Out of the box FrameMedic only reads your files. Nothing is
  moved, deleted or replaced until you switch on Auto-replace.
- **Brakes against a checking mistake.** A replacement that fails like the original pauses that item
  with both copies kept; 3 or more files flagged for the same kind of error message put on the safety
  brake; and a file judged only on error counts must fail a second, plain CPU decode before it moves.
- **Fresh evidence before anything moves.** Before a file is replaced it must be unchanged since it
  was checked, and a new check must find the damage again. A file that can't be read (locked, busy, a
  share that dropped) is retried later, never counted as corrupt. A runtime shorter than expected is
  reported, never a reason to replace.
- **Quarantine, not delete.** A bad file is moved to quarantine before Sonarr/Radarr are asked to drop
  it, and Sonarr/Radarr only delete a record whose file is already safe in quarantine. Restore it with
  one click. A quarantined original is deleted only after its replacement arrived, passed a check made
  after it arrived, and the quarantine period (14 days by default) has passed since then; never while
  the safety brake is on, and only while the replacement is still there and good. Every permanent
  deletion is written to a **deletion log** (Replacements > Deletion log) with what was deleted, when
  and why. To clear quarantine sooner, tick files there and press **Ready to delete**.
- **Folders you didn't connect stay yours.** A file in a folder that isn't connected to Sonarr/Radarr
  (or inside one) is never sent to them, and moves to a quarantine folder on another drive never
  overwrite anything or remove an original that changed.
- **Limits and brakes.**
  - A cap on replacements per night.
  - Nothing that's already downloading is touched.
  - A safety brake stops everything if one run suddenly finds lots of new problems (usually a drive
    issue), and replacements pause while a disk reports it's failing.
- **No half-measures.** If a run stops (end of active hours, Stop, crash or reboot):
  - a file is only recorded as checked if its check finished
  - a replacement is always completed or rolled back; if Sonarr/Radarr's answer was lost, FrameMedic
    asks them what happened, and keeps the file in quarantine if it can't tell
  - the next run carries on where the last one left off
  - a library folder that's offline is skipped for that run; its files aren't forgotten
- **Repeat offenders.** If a replacement turns out bad too, that release is blocklisted in
  Sonarr/Radarr and the item is flagged for you.
- **Your keys stay yours.** API keys and tokens live in Windows Credential Manager, never in a file
  or a log, and are never sent to another address if a server redirects. FrameMedic sends no
  telemetry (see [privacy](CODE_SIGNING_POLICY.md#privacy)).

## Features

- **First-time setup.** A short wizard on first start: libraries, what happens to broken files,
  where quarantine goes, when to check, which GPU decodes, and the tools. Run it again from Settings.
- **With or without Sonarr/Radarr.** Connect Sonarr and Radarr to have broken files replaced, or switch
  a connection to *scan only*, or add plain folders. Files that can't be replaced are reported, or
  held in quarantine if you prefer; held files are never deleted.
- **Dashboard.** Health at a glance, a per-library breakdown, problems found and fixed per night,
  checksum and deep-check coverage, and the average time to scan a file with an estimate of how many
  nights are left.
- **Setup check.** Dashboard notices point out anything wrong or worth improving, each with a button
  to the page that fixes it (tips can be dismissed). For example:
  - a missing API key or an unreachable folder
  - a scheduled task that's missing or points at an old copy
  - a slow backlog, or GPU decoding switched off
  - low disk space or a drive warning
- **At a glance.** The sidebar lists, one per row with a coloured dot: the current or next run; each
  connection with its library folders under it; and each drive.
- **Run what you need.** Run now offers a full run, quick checks only, deep checks only, checksums
  only, or a sample of random files.
- **Act on many files at once.** Tick files on the Files page; a *Scheduled* column shows what's
  queued for them, and nothing can be queued twice.
- **Light or dark.** Follows Windows, or pick one in Settings.
- **Lives in the notification area.** Closing the window keeps FrameMedic running near the clock, so a
  scan carries on; right-click the icon to open it, run or stop a scan, or quit. The nightly run shows
  the icon too, with its progress and a Stop option.
- **Connection watch.** Sonarr, Radarr and Plex are checked every few minutes. If one can't be reached,
  Connections and Replacements say why and what to check, with a **Try again** button, and a red **!**
  marks every sidebar page that has something to fix.
- **FrameMedic active hours.** A start time and an optional end time, even across midnight
  (22:00–06:00). Work pauses at the end and resumes at the next start.
- **Reports.** Export HTML, PDF or CSV (flagged files, every file, replacements, run history, junk).
- **Connections.**
  - Any number of Sonarr and Radarr instances, with path mapping for Docker or other machines.
  - Optional Plex: unplayable files go first, and checks pause while Plex transcodes.
  - Can import connections from a Kometa `config.yml`.
- **Gentle on your PC.** GPU decoding for HD/4K on the GPU you choose (handy when a PC has an
  onboard and a dedicated card), below-normal CPU priority, low-priority disk reads, and a
  configurable number of files at once.
- **Updates built in.** FrameMedic checks for new versions and installs them from the app. Each
  download is verified against its published checksum. *What's new* shows after every update, and
  **About > Install another version** goes back to an earlier one.
- **Headless mode.** The same exe runs from Windows Task Scheduler or the command line.

## Screenshots

| | |
|---|---|
| ![Dashboard, dark](docs/screenshots/dashboard-dark.png) | ![Files](docs/screenshots/files.png) |
| ![Replacements and quarantine](docs/screenshots/replacements.png) | ![Settings: FrameMedic active hours](docs/screenshots/settings.png) |
| ![Connections](docs/screenshots/connections.png) | ![Drive health](docs/screenshots/drives.png) |
| ![Update wizard](docs/screenshots/update-wizard.png) | ![Junk and leftovers](docs/screenshots/junk-review.png) |
| ![First-time setup](docs/screenshots/setup-wizard.png) | ![What's new, dark](docs/screenshots/whats-new.png) |

*Screenshots use invented demo data (`tools/demo_data.py`).*

## Requirements

- Windows 10 or 11
- **FFmpeg** (ffmpeg + ffprobe) and **smartmontools** (smartctl). Neither is included:
  - `winget install Gyan.FFmpeg`, or https://ffmpeg.org/download.html
  - `winget install smartmontools.smartmontools`, or https://www.smartmontools.org/wiki/Download

  FrameMedic finds them on PATH or in common install folders. If yours live somewhere else, set the
  program or its folder in **Settings > Tools** (or `FrameMedic.exe tools --set ...`). Each tool is
  test-run and its version shown. The dashboard shows a clear error, with links and a *Set location*
  button, while either is missing.
- To replace files: Sonarr v3/v4 and/or Radarr v3+ (API v3). Without them, FrameMedic scans plain
  folders and reports what it finds. Plex is optional.

## Getting started

1. Download **`FrameMedic-Setup.exe`** from the [latest release](https://github.com/Featherwolf/FrameMedic/releases/latest)
   and run it. It installs for your user account, with no admin prompt, into
   `%LOCALAPPDATA%\Programs\FrameMedic`, and adds a Start menu shortcut and an uninstall entry. Choose
   *Install for all users* in the first dialog if you prefer Program Files.
   - **Prefer a portable app?** Download **`FrameMedic.exe`** instead and run it from anywhere. It
     can be installed properly later from About.
   - Windows SmartScreen may warn the first time while releases are unsigned: choose *More info >
     Run anyway*, or compare the download with its published `.sha256`.
2. The **setup wizard** opens. Add Sonarr and/or Radarr (URL + API key from *Settings > General* in
   each), import them from a Kometa `config.yml`, or add plain folders. If Sonarr/Radarr see a folder
   under a different path than this PC (Docker, another machine), set *Same folder on this PC* in
   Connections. Then choose where quarantine goes, when to check and which GPU decodes.
3. Finish with **Start a quick check of every file now**. It checks whether every file opens and has
   video and a real length, which finds the obviously broken ones within a few hours. Deep checks and
   checksums then continue night by night, most likely damaged files first.
4. Look over **Dashboard** and **Files**. When you're happy with what it flags, switch **Settings >
   Mode** to *Auto-replace*.

## How a file is judged

| Result | When |
|---|---|
| **Corrupt** | ffprobe can't make sense of a file it can read; no video stream; no or too-short duration; zero-filled data; a sample decodes nothing (even after retrying with the decoder primed); the data stops well before its stated length; or the decode errors across all samples reach the corrupt threshold (default 20) |
| **Suspect** | errors reach the suspect threshold (default 5); a sample decodes too few frames compared with the file's own norm; a decode timed out; no audio track; Plex couldn't analyse it; shorter than Sonarr/Radarr's runtime suggests (reported only); the audio stops well before the picture; black or frozen picture, or silent audio, in most samples; or its checksum changed although the file wasn't modified |
| **OK** | none of the above |

Every threshold can be changed in Settings. The deep check samples about a minute of each file;
the checksums cover the whole file, so once a file's checksum is taken, any later change is caught.
Not detected: audio slightly out of sync, poor-quality or fake (upscaled) releases, and wrong
language tracks.

## What gets checked first

Every file gets the quick check before any deep check starts, and new or changed files always go
first. The deep checks are then ordered by risk, using what the quick checks already found:

| Warning sign | Why it matters |
|---|---|
| Plex couldn't analyse it | Plex already struggled to read it |
| The quick check found something odd | e.g. a zero-filled block or no audio track |
| Shorter than its expected runtime | per Sonarr/Radarr |
| Another file in the same folder is corrupt | damage tends to cluster by season or download |
| Much lower bitrate than the rest of its folder | a common sign of a cut-off or broken copy |
| ffprobe printed warnings | the file's structure isn't quite right |
| The same show has corrupt files | a small nudge, after the signs above |

Everything else follows, newest first. Only the order changes, not the amount of work. The dashboard
shows how many files with warning signs are waiting. To run just the quick pass (for example right
after setup), use **Run now > Quick check everything now**, or `FrameMedic.exe run --quick`.

## Uninstalling

Use **Windows Settings > Apps > FrameMedic > Uninstall**. The uninstaller:
- removes the program and its nightly scheduled task
- asks whether to also delete your settings, results and saved API keys

Media files on your library drives, including the quarantine folders, are never touched. A
portable copy is just one file: delete it, and use `FrameMedic.exe schedule remove` first if you
turned on automatic runs.

## Where things are kept

- Settings, database, logs and reports: `%LOCALAPPDATA%\FrameMedic` (set `FRAMEMEDIC_HOME` to use
  another folder).
- API keys and the Plex token: Windows Credential Manager, in entries named `FrameMedic:...`.
- Quarantine: `<drive>:\FrameMedic-quarantine\<date>\...` on the same drive as each library, or one
  folder you choose (Settings > Replacement > Quarantine). Every file has a `.json` note with its
  original path. Restore from the **Replacements** page.
- Deletion log: `%LOCALAPPDATA%\FrameMedic\logs\deletions.log`, also under Replacements > Deletion log.

## Command line

```
FrameMedic.exe run [--only full|quick|deep|checksums] [--report-only] [--ignore-hours] [--minutes N] [--sample N] [--no-tray]
FrameMedic.exe status
FrameMedic.exe check "D:\TV\Show\Season 1\file.mkv"
FrameMedic.exe export html|pdf|csv [--what flagged|all|replacements|runs|junk] [--out FILE]
FrameMedic.exe quarantine | restore <id> | unbrake
FrameMedic.exe ignore|replace|unmark "<path>"
FrameMedic.exe recheck suspect corrupt
FrameMedic.exe schedule install|remove|status
FrameMedic.exe set-key <connection name>|plex
FrameMedic.exe tools [--set ffmpeg=C:\ffmpeg\bin] [--clear smartctl]
FrameMedic.exe update [--install]
```

## Updates

When a new version is out, a notice appears on the dashboard and an **Update to x.y** button in the
status bar; both stay until you update or skip that version. Installed copies
update by running the new installer quietly; portable copies swap the exe in place. FrameMedic checks
at most once a day; you can turn that off in Settings > Updates. You can also use **About > Check
for updates**. The wizard:

1. shows what's new
2. downloads the new exe from this repository's releases
3. verifies it against the published SHA-256
4. swaps it in place and restarts

Settings, results and the scheduled task are kept. After an update, *What's new* lists the changes
since the version you had.

**Going back.** About > **Install another version** lists every published version with its notes and
installs the one you pick the same verified way. Your settings and results are kept. Going back
switches FrameMedic to Report only first (older versions don't know the newer safety rules), and the
version you left isn't offered again as an update (a newer one is).

**Beta versions.** New versions are first published as betas (pre-releases) for testing. They're
offered only if you tick **Include beta versions** in Settings > Updates.

## Releases and code signing

Every release is built by [GitHub Actions](.github/workflows/release.yml) from this repository when
a version tag is pushed, so the exe comes straight from the public source. Free code signing through
the SignPath Foundation is being set up. See [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md) and
[docs/SIGNING.md](docs/SIGNING.md). Until it's approved, releases are unsigned.

## Build from source

```powershell
git clone https://github.com/Featherwolf/FrameMedic
cd FrameMedic
powershell -ExecutionPolicy Bypass -File build.ps1          # tests + dist\FrameMedic.exe
powershell -ExecutionPolicy Bypass -File build.ps1 -OneDir  # folder build
```

- **Run from source:** `pip install PySide6-Essentials`, then `cd src` and `python -m framemedic`.
- **Run the tests:** `python -B -m unittest discover -s tests`.
- **Try it without a library:** run `python tools/demo_data.py demo-home`, then
  `set FRAMEMEDIC_HOME=demo-home`, then start the app.
- **Contributing:** read [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) first. It covers the project's goals,
  the safety rules every change must keep, testing, and how releases go from beta through review to final.

## FAQ

**Will it delete my files?** Not by itself.
- In the default Report-only mode it changes nothing.
- In Auto-replace mode, a corrupt file is moved to quarantine on the same drive, and only deleted
  (after 14 days, by default) once its replacement has arrived and passed its checks.

**How long does the first pass take?** The quick check covers a large library in a night or two.
Deep checks and checksums take longer, and the dashboard estimates how many nights are left. GPU
decoding, a wider active-hours window and more files at once all speed it up.

**Does it work without Sonarr/Radarr?** Yes. Add plain folders, or switch a connection to *scan only*.
FrameMedic reports broken files there, or holds them in quarantine if you choose, but it can't fetch
replacements without Sonarr/Radarr.

**How is it different from Tdarr, Checkrr or a decode script?** See [How it compares](#how-it-compares).
In short: deeper than a structure scan, much faster than decoding every frame, and replacing a file
is built around never losing a good one.

## Support FrameMedic

FrameMedic is free, open source and built in spare time. If it's useful to you, you can help:

- **[Support it on Ko-fi](https://ko-fi.com/feather_wolf).** Every coffee goes towards more checks, fixes and updates.
- **Star the repo**, so other media collectors can find it.
- **Report bugs and ideas** under [Issues](https://github.com/Featherwolf/FrameMedic/issues).

<a href="https://ko-fi.com/feather_wolf"><img alt="Support FrameMedic on Ko-fi" src="https://img.shields.io/badge/Ko--fi-Buy%20me%20a%20coffee-FF5E5B?logo=kofi&logoColor=white&style=for-the-badge"></a>

## License

MIT, see [LICENSE](LICENSE). Third-party components and their licenses are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). FFmpeg and smartmontools are separate programs you
install yourself; they're not bundled. Sonarr, Radarr, Plex and Kometa are trademarks of their
respective owners, and FrameMedic isn't affiliated with them.
