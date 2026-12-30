# FrameMedic user guide

Everything the [README](../README.md) leaves out: features in full, how files are judged and ordered, updates, the command line and where things are kept.

**Contents:** [Safety in detail](#safety-in-detail) · [Features](#features) · [Requirements](#requirements) · [Installing and first run](#installing-and-first-run) · [How a file is judged](#how-a-file-is-judged) · [What gets checked first](#what-gets-checked-first) · [Updates, going back and betas](#updates-going-back-and-betas) · [Uninstalling](#uninstalling) · [Where things are kept](#where-things-are-kept) · [Command line](#command-line) · [Releases and code signing](#releases-and-code-signing) · [Build from source](#build-from-source)

## Safety in detail

- **Report-only until you say otherwise.** Out of the box FrameMedic only reads your files. Nothing is
  moved, deleted or replaced until you switch on Auto-replace.
- **Brakes against a checking mistake.** A replacement that fails like the original pauses that item
  with both copies kept; 3 or more files flagged for the same kind of error message put on the safety
  brake (unless you restored them all: those stay where they are anyway); and a file judged only on error
  counts must fail a second, plain CPU decode before it moves.
- **Fresh evidence before anything moves.** Before a file is replaced it must be unchanged since it
  was checked, and a new check must find the damage again. A file that can't be read (locked, busy, a
  share that dropped, a drive error) is retried later, not counted as corrupt: before a decode problem
  counts, FrameMedic reads the whole file once to be sure it can. A runtime shorter than expected is
  reported, never a reason to replace.
- **Quarantine, not delete.** A bad file is moved to quarantine before Sonarr/Radarr are asked to drop
  it, and Sonarr/Radarr only delete a record whose file is already safe in quarantine. Restore it with
  one click; it isn't replaced again unless you mark it *Replace on next run*. A quarantined original is
  deleted only after its replacement arrived, passed a check made after it arrived, and the quarantine
  period (14 days by default) has passed since then; never while the safety brake is on or a drive is
  failing, and only while the replacement is still there and good. It's deleted by the first
  Auto-replace scan after that (Report only and new-download checks never delete). The **Deleted** column on
  Replacements shows when, or why not. If Sonarr/Radarr ends up with a different file (one you picked, or an
  upgrade), that file is checked and the period starts again. A replacement that isn't getting on (Sonarr/Radarr
  can't be asked, or the new copy is missing, can't be checked or didn't check clean) says why, then asks for your
  attention, and is still followed. Every permanent
  deletion is written to a **deletion log** (Replacements > Deletion log) with what was deleted, when
  and why. To clear quarantine sooner, tick files there and press **Ready to delete**. A file that can't be found
  right now (its drive is offline, for example) is left alone; if it won't come back, you can take it off the list.
  One you asked to restore is never deleted automatically.
- **Folders you didn't connect stay yours.** A file in a folder that isn't connected to Sonarr/Radarr
  (or inside one) is never sent to them, and moves to a quarantine folder on another drive never
  overwrite anything or remove an original that changed.
- **Limits and brakes.**
  - A cap on replacements per night.
  - Nothing that's already downloading is touched.
  - A safety brake pauses replacements and automatic deletions if one scan suddenly finds lots of new problems
    (usually a drive issue), or many files fail the same way (a damaged batch of files, or a checking problem:
    look at a few), and replacements pause while a disk reports it's failing (also one that isn't connected any
    more, until you choose *Forget this disk*). What scans cut short or run in
    Report only found is counted too, before Auto-replace acts on it. Both thresholds are in Settings >
    Replacement > Safety brake (the brake's notice on the Dashboard has a **Brake settings** button that goes
    there), where you can also switch the brake off (not recommended; the dashboard says so while it's off).
  - A database you import is history only: its results never count as the check a replacement needs. A file it
    lists as mid-replacement isn't replaced automatically (Files says so); *Replace on next run* goes ahead.
- **No half-measures.** If a run stops (end of active hours, Stop, crash or reboot):
  - a file is only recorded as checked if its check finished
  - a replacement is always completed or rolled back; if Sonarr/Radarr's answer was lost, FrameMedic
    asks them what happened, and keeps the file in quarantine if it can't tell. A file that can't go back yet (its
    drive is offline, or another program has it open) stays in quarantine. Every Auto-replace scan tries again; after
    a week it's listed under *Needs attention*
  - the next run carries on where the last one left off
  - a library folder that's offline is skipped for that run; its files aren't forgotten
- **Repeat offenders.** The release a broken file came from is blocklisted in Sonarr/Radarr, so a
  different one is fetched (from the first replacement, unless you turn that off; always from the second).
  A first try blocklists only when the file is clearly still what that download brought: not a pack
  (blocklisting it would fetch all its episodes again), nor a file changed since it was imported (by a
  transcode, say, or found changed by FrameMedic's checksums).
  If a replacement turns out bad too, the item is flagged for you.
- **Working with Sonarr/Radarr** (Settings > Replacement > Sonarr/Radarr, each optional):
  - nothing is replaced while Sonarr/Radarr's own health checks say it can't download (all its indexers, or
    a download client, unavailable); the Dashboard says so
  - Replacements and the sidebar show how each replacement's download is getting on
  - while FrameMedic is open, files Sonarr/Radarr import are checked once they've settled (Skip files changed
    in the last, 60 minutes by default), in a short run of their own (up to 25 at a time, any hour). It only
    checks: replacing waits for the next scan. The scheduled scan stops it and goes ahead; your own Stop
    pauses these checks for 3 hours
  - an episode or movie FrameMedic monitored to get its new copy is unmonitored again afterwards, if it
    wasn't monitored before
  - if you turn it on (off by default; it asks first), a series or movie with a broken file or a replacement
    under way gets the tag `framemedic-corrupt` after each scan, removed once that's over, so you can filter
    by it there. Turning it off (or going back to an older version) leaves the tags; remove them with
    Sonarr/Radarr's mass editor
- **Release groups** (Replacements > Release groups...) lists the release groups behind the broken files
  FrameMedic replaced, most first. *Avoid in Sonarr/Radarr* shows exactly what it would change (a custom
  format matching that group, scored -10000 in each quality profile) and changes it only if you say so. To undo
  it, delete that custom format in Sonarr/Radarr.
- **Plex, Jellyfin and Emby** are told when a file moves into quarantine or back, and rescan just that folder
  (Settings > Replacement > Quarantine; on by default).
- **SABnzbd** (Connections; optional): when a broken file is replaced, its note says whether SABnzbd had to repair
  the download it came from, found articles missing, or marked it failed (when Sonarr/Radarr's history shows which
  download it was). Read only; needs the full API
  key. A SABnzbd in another language may not show repairs and missing articles.
- **Bazarr** (Connections; optional): once a replacement's new copy passes its check, Bazarr searches subtitles
  for that series or movie. Only with a single Sonarr (or Radarr), the one Bazarr uses, since Bazarr's ids are
  that one's.
- **Tdarr** (Connections; optional): a file Tdarr is working on isn't checked or replaced; once Tdarr lets go of
  it, it's checked like a new download (once it has settled, while FrameMedic is open with Check new downloads on;
  otherwise at the next scan). A broken file Tdarr transcoded says in
  its Details which flow did it, and when. Read only; the key only if Tdarr's sign-in is on. For Tdarr in Docker,
  map its folders to this PC's.
- **Notifications** (Connections > Notifications; off by default): after a scan, ntfy or a Discord webhook
  gets a short message about new broken files, replacements that need attention, the safety brake or a
  failing drive. Counts only, never file or show names. The topic and webhook stay in Credential Manager.
  An ntfy server that needs an access token isn't supported yet.
- **Open in Sonarr/Radarr** (Files: right-click; Replacements: a button) opens the item's page on your server.
- **Your keys stay yours.** API keys and tokens live in Windows Credential Manager, never in a file
  or a log, and are never sent to another address if a server redirects. FrameMedic sends no
  telemetry (see [privacy](../SECURITY.md#privacy)).

## Features

- **First-time setup.** A short wizard on first start: libraries, what happens to broken files,
  where quarantine goes, when to check, which GPU decodes, and the tools. Run it again from Settings.
- **With or without Sonarr/Radarr.** Connect Sonarr and Radarr to have broken files replaced, or switch
  a connection to *scan only*, or add plain folders. Files that can't be replaced are reported, or
  held in quarantine if you prefer; held files are never deleted.
- **Dashboard.** Health at a glance, a per-library breakdown, problems found and fixed per night,
  checksum and deep-check coverage, and the average time to scan a file with an estimate of how many
  nights are left. While a scan is going, a panel below the tiles shows it: whether it's the scheduled scan
  or a manual one, its stages, how far along the current step and the whole scan are, the files being
  checked right now and what it has found so far, with **Stop**.
- **Setup check.** Dashboard notices point out anything wrong or worth improving, each with a button
  to the page that fixes it (tips can be dismissed). For example:
  - a missing API key or an unreachable folder
  - a scheduled task that's missing or points at an old copy
  - a slow backlog, or GPU decoding switched off
  - low disk space or a drive warning
- **At a glance.** The sidebar shows the current or next scan, then a coloured bubble for each connection
  and each drive: green is fine, yellow needs a look, red is a problem, grey is not checked yet (or a drive
  only Windows' basic check has looked at). Point at a bubble for its name and details, or press the arrow to
  see the full list, with each connection's library folders.
- **Drive health.** Drives lists every drive, the worst first, with what was found, what to do about it and which
  library folders are on it. What SMART found stays until SMART reads that value again. For most drives that takes
  administrator rights: once a month, quit FrameMedic, start it with *Run as administrator* and press **Check now**.
  A drive without a recent SMART reading is *Basic check only*: Windows reports no problems, but it can miss a
  failing drive. While a drive is failing, replacements and automatic deletions are paused. **I've seen this** hides
  a warning until it gets worse. **Forget this disk** stops counting a drive you've removed, and **Forget this
  finding** a failure that can't be read again.
- **Run what you need.** Run now offers a full scan, new files only (new and changed files, then their
  replacements; the rest waits for a full scan), quick checks only, deep checks only, checksums only, or a sample of random
  files. New files are those changed, or found new or changed in their folder (copied or moved in), within
  *A file counts as new for* (days).
- **Act on many files at once.** Tick files on the Files page; a *Scheduled* column shows what's
  queued for them, and nothing can be queued twice. *Replaced by* shows who gets a new copy of a broken
  file: its folder's Sonarr/Radarr, or nobody (a folder without one, or set to scan only: reported only).
- **Report broken download.** If a replacement's new copy is bad too, select it on the Replacements page
  and press *Report broken download*: FrameMedic copies the release name and, if the release came from a
  site in your list (Settings > Replacement > Your indexer and tracker sites), opens that site's home page,
  where you search for it and report it. The address always comes from your list, never from
  Sonarr/Radarr's history. Check the file yourself first: FrameMedic's checks can be wrong.
- **Light or dark.** Follows Windows, or pick one in Settings.
- **Lives in the notification area.** Closing the window keeps FrameMedic running near the clock, so a
  scan carries on; right-click the icon to see what a scan is doing, open FrameMedic, run or stop a scan,
  or quit. The scheduled scan shows the icon too, with its progress and a Stop option.
- **Stop any scan.** **Stop** in the sidebar, on the Dashboard or in the notification-area menu stops any
  scan, the scheduled one too. The first press lets the checks in progress finish and saves progress; press
  **Stop now** to abandon those checks as well (those files are checked next time).
- **Connection watch.** Sonarr, Radarr, Plex, Jellyfin and Emby are checked every few minutes. If one can't be
  reached, Connections says why and what to check, with a **Try again** button (Replacements says so too for
  Sonarr and Radarr), and a red **!** marks every sidebar page that has something to fix.
- **FrameMedic active hours.** A start time and an optional end time, even across midnight
  (22:00–06:00). Work pauses at the end and resumes at the next start.
- **Reports.** Export HTML, PDF or CSV (flagged files, every file, replacements, run history, junk).
- **Connections.**
  - Any number of Sonarr and Radarr instances, with path mapping for Docker or other machines. A library folder may
    be listed only once: where two connections have the same one, nothing is replaced, and the Dashboard says so.
  - Optional Plex, Jellyfin or Emby: files the server couldn't read go first, checks pause while it
    transcodes, and it rescans a folder FrameMedic moved a file out of or back into. For Jellyfin and Emby in Docker or on another PC, map their library folders to
    this PC's under Connections (*Read folders* fills the list).
  - Can import connections from a Kometa `config.yml`. A Sonarr or Radarr with a folder you've already connected is left
    out: usually it's the same server under another address.
  - Each API key or token is only ever sent to the address it was saved for. Change a connection's address
    and FrameMedic asks for the key again. Keys saved by an earlier version, including the earlier 0.3.0
    betas, wait until you confirm their address once (*Confirm addresses* on the Connections page, or
    `FrameMedic.exe confirm-keys`).
- **Gentle on your PC.** GPU decoding for HD/4K on the GPU you choose (handy when a PC has an
  onboard and a dedicated card), below-normal CPU priority, low-priority disk reads, and a
  configurable number of files at once.
- **Updates built in.** FrameMedic checks for new versions and installs them from the app. Each
  download is verified against its published checksum. *What's new* shows after every update, and
  **About > Install another version** goes back to an earlier one.
- **Headless mode.** The same exe runs from Windows Task Scheduler or the command line.

## Requirements

- Windows 10 or 11
- **FFmpeg** (ffmpeg + ffprobe) and **smartmontools** (smartctl). Neither is included:
  - `winget install Gyan.FFmpeg`, or https://ffmpeg.org/download.html
  - `winget install smartmontools.smartmontools`, or https://www.smartmontools.org/wiki/Download

  FrameMedic finds them on PATH or in common install folders. If yours live somewhere else, set the
  program or its folder in **Settings > App > Tools** (or `FrameMedic.exe tools --set ...`), as a full path
  (the program itself, `ffmpeg.exe` and so on: a `.cmd` or `.bat` wrapper isn't used)
  (a relative one, such as `.\bin`, is never used). Each tool is test-run and its version shown. The dashboard shows a clear error, with links and a *Set location*
  button, while either is missing.
- To replace files: Sonarr v3/v4 and/or Radarr v3+ (API v3). Without them, FrameMedic scans plain
  folders and reports what it finds. Plex, Jellyfin and Emby are optional.

## Installing and first run

1. Download **`FrameMedic-Setup.exe`** from the [latest release](https://github.com/Featherwolf/FrameMedic/releases/latest)
   and run it. It installs for your user account, with no admin prompt, into
   `%LOCALAPPDATA%\Programs\FrameMedic`, and adds a Start menu shortcut and an uninstall entry. Choose
   *Install for all users* in the first dialog if you prefer Program Files.
   - **Prefer a portable app?** Download **`FrameMedic-Portable.exe`** instead and run it from anywhere. It
     can be installed properly later from About.
   - Windows SmartScreen may warn the first time (releases aren't code-signed): choose *More info >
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
| **Corrupt** | ffprobe can't make sense of a file it can read; no video stream; a duration that's too short; 2 MB or more of zero-filled data in stretches of 1 MB or more (or two of the quick check's samples), where the picture is broken or missing as well (a `.ts`, `.m2ts` or `.mpg` only by the quick check, when the recording's own clock shows that a part is missing); zeros over the last quarter or more of a file whose length can't be found; a clear part missing from the end; a sample decodes nothing where there should be pictures (even after retrying with the decoder primed); the data stops well before its stated length (neither of these two in a `.ts`, `.m2ts` or `.mpg` with zero-filled stretches, unless its clock shows that a part is missing there); or the picture's and container's decode errors reach the corrupt threshold (default 20), in all of a check's samples together or at one place where the last check found some |
| **Suspect** | errors reach the suspect threshold (default 5), including errors from the sound alone and those good films can give after a jump (neither ever makes a file corrupt on its own); a sample decodes too few frames compared with the file's own norm; a decode timed out or ffmpeg kept reporting errors; no audio track; the file doesn't record its length; DRM protection, or a video format or a sound track this ffmpeg can't decode (not damage, but not checked either); Plex, Jellyfin or Emby couldn't read it; shorter than Sonarr/Radarr's runtime suggests (reported only); the audio stops well before the picture; black or frozen picture, or silent audio, in most samples; other zero-filled gaps (from 128 KB in most files; from 1 MB in MPEG-2 and with uncompressed sound outside `.ts` and `.mpg` files, as those use zeros themselves, and in formats such as ProRes and DNxHD only where the picture is broken); no new picture for a while (it may stand still or start late, two recordings may be joined there, or a part is missing); a part that may be missing from a recording; nothing decodes at some place in a recording with zero-filled stretches, which may be unused room; a small part missing from the end; the file couldn't be read to the end for its checksum (tried again later); or its checksum changed although the file wasn't modified |
| **OK** | none of the above |

Messages about cover pictures and subtitles don't count, and what ffmpeg says while opening a file counts
once, not once per sample. Every threshold can be changed in Settings. The deep check samples about a minute
of each file;
the checksums cover the whole file, so once a file's checksum is taken, any later change is caught. When the whole of a very big file has to be read
again before it's replaced, that waits until a scan has time left, or for its turn: one such file a week. Checksums
are re-verified (every 90 days by default) and OK files get new sample points (yearly) a share at a time: each
night takes about an even share, more when many come due together, so the whole library is never due at once.
Not detected: audio slightly out of sync, poor-quality or fake (upscaled) releases, and wrong
language tracks.

## What gets checked first

Every file gets the quick check before any deep check starts. Files you asked to re-check, then new or
changed files, always go first (New files only takes just the new and changed ones, and
new copies that replacements are waiting on). A file deep-checked
from 0.4.0 on and renamed in its folder (the same file: its ID, size, time and fingerprint) keeps its
results instead of counting as new; a copy counts as new. If you turn on *Check files again when they're moved
to another folder* (Settings > Checks; off by default), an OK file moved unchanged is checked again in its normal
place in the scan order, unless it was deep-checked in the last 30 days (a broken one keeps its findings). A file
whose content changed is always checked again, and one that changes without being modified (its checksum
differs) is always reported. When more than a fifth of the files (and over 500) seem to vanish at once, and aren't
there under a new name, FrameMedic forgets none of them, in case a folder is only missing: they stay listed for as
long as that many are gone. The deep checks then follow the warning signs the quick checks found, in the order set in
**Settings > Checks > Deep-check order** (top first; drag to reorder). A file with a higher sign always comes before
one without it. The default order:

| Warning sign | Why it matters |
|---|---|
| Your media server couldn't read it | Plex, Jellyfin or Emby already struggled to read it |
| The quick check found something odd | e.g. a zero-filled block, a small part missing from the end or no audio track |
| Shorter than its expected runtime | per Sonarr/Radarr |
| Another file in the same folder is corrupt | damage tends to cluster by season or download |
| Much lower bitrate than the rest of its folder | a common sign of a cut-off or broken copy |
| Its structure has warnings | ffprobe printed warnings: the file isn't quite right |
| The same show has corrupt files | a small nudge, after the signs above |

Everything else follows, newest first. Only the order changes, not the amount of work. The dashboard
shows how many files with warning signs are waiting. To run just the quick pass (for example right
after setup), use **Run now > Quick check everything now**, or `FrameMedic.exe run --quick`.

## Updates, going back and betas

FrameMedic checks for a new version when it starts (unless it checked within the last hour) and then
every 24 hours while it runs; you can change the hours, or turn checking off, in **Settings > App >
Updates**. When a new version is out, a notice appears on the dashboard and an **Update to x.y** button
in the status bar; both stay until you update or skip that version. You can also use **About > Check
for updates**. If a scan is running when you install, FrameMedic offers to stop it (after the checks in
progress; its progress is saved) and installs as soon as it has stopped.

**Install updates automatically** (off unless you turn it on) downloads and verifies the new version,
waits until no scan is running, then gives you a minute to choose *Not now* before it installs and
restarts FrameMedic. It never installs a version you skipped, an older one, or a beta unless betas are
on, and it decides again from your settings just before installing (turning it off during the minute
stops it) and waits while a dialog is open. An installation for all users still asks you first, because
Windows needs your admin approval for it; if an automatic install doesn't finish, the Dashboard says
so, FrameMedic waits a day before trying that version again, and keeps offering the button. Automatic updates happen while FrameMedic's window or notification-area icon is
running, not during a scheduled run on its own.

Installed copies update by running the new installer quietly. A portable copy never replaces itself: its update
is downloaded and checked like any other, then saved to your Downloads folder (never over a file that's there),
and you close FrameMedic and use the new exe in place of `FrameMedic-Portable.exe`. Automatic install only
tells a portable copy that an update is ready. An installed copy is never updated to an older version unless
you chose it (About > Install another version). Updating by hand uses a short wizard:

1. shows what's new
2. downloads the installer (or, for a portable copy, the new exe) from this repository's releases
3. verifies it against the published SHA-256
4. runs the installer, which updates FrameMedic and restarts it (a portable copy saves the new exe to
   Downloads instead)

Settings, results and the scheduled task are kept. After an update, *What's new* lists the changes
since the version you had.

**Going back.** About > **Install another version** lists every published version with its notes and
installs the one you pick the same verified way. Your settings and results are kept. Going back
switches FrameMedic to Report only first (older versions don't know the newer safety rules), and the
version you left isn't offered again as an update (a newer one is). The installer on its own never puts an
older FrameMedic over a newer one, and only replaces a FrameMedic.exe it installed in that folder itself;
going back is always done from here.

**Beta versions.** New versions are first published as betas (pre-releases) for testing. They're
offered only if you tick **Include beta versions** in Settings > App > Updates.

## Uninstalling

Use **Windows Settings > Apps > FrameMedic > Uninstall**. The uninstaller:
- removes the program and its nightly scheduled task
- asks whether to also delete your settings, results and saved API keys

Media files on your library drives, including the quarantine folders, are never touched. A
portable copy is just one file: delete it, and use `FrameMedic.exe schedule remove` first if you
turned on automatic runs.

## Getting help: exporting logs

**Activity log > Export logs...** saves a zip to your Downloads folder with the last 30 days of FrameMedic's
activity log, a summary of your setup (version, Windows, tools, counts, the last runs) and the settings that
help to diagnose a problem (numbers, switches and choices: no addresses, folders, names or connection IDs), to
attach when you ask for help,
for example on a GitHub issue. Nothing is sent anywhere, and no other program is run to make it.

- **De-identified** (the default): file and folder names, server addresses and names, connection, site and
  media titles, your Windows user and computer names, email and IP addresses are replaced by placeholders such
  as `<folder 3>` or `<server 1>`. The same thing always gets the same placeholder, so the log still reads in
  order. Drive letters, file types, FrameMedic's messages, versions and settings values are kept; ports, exact
  run times and drive models are left out. Have a look before you share it: a name
  FrameMedic didn't recognise could still be there.
- **Complete**: the log as written, including your file names and server addresses. Only for someone you
  trust. (The deletion log isn't included in either: it stays on this PC.)

API keys and tokens are removed from both; if FrameMedic can't read your saved keys (to remove them), nothing
is exported. Only the activity log this version writes (`activity.log`) is included, not one an earlier
version wrote (`framemedic.log`), and your indexer and tracker sites appear only as a count. From the command
line: `FrameMedic.exe export-logs` (add
`--complete` for the complete kind, `--out FOLDER` for another folder).

## Where things are kept

- Settings, database, logs and reports: `%LOCALAPPDATA%\FrameMedic` (set `FRAMEMEDIC_HOME` to use
  another folder).
- API keys and the Plex token (Sonarr, Radarr, Plex, Jellyfin, Emby): Windows Credential Manager, in entries named `FrameMedic:...`.
- Quarantine: `<drive>:\FrameMedic-quarantine\<date>\...` on the same drive as each library, or one
  folder you choose (Settings > Replacement > Quarantine). Every file has a `.json` note with its
  original path. Restore from the **Replacements** page.
- Deletion log: `%LOCALAPPDATA%\FrameMedic\logs\deletions.log`, also under Replacements > Deletion log.

## Command line

```
FrameMedic.exe run [--only full|newfiles|quick|deep|checksums] [--report-only] [--ignore-hours] [--minutes N] [--sample N] [--no-tray]
FrameMedic.exe status
FrameMedic.exe check "D:\TV\Show\Season 1\file.mkv"
FrameMedic.exe export html|pdf|csv [--what flagged|all|replacements|runs|junk] [--out FILE]
FrameMedic.exe quarantine | restore <id> | unbrake
FrameMedic.exe ignore|replace|unmark "<path>"
FrameMedic.exe recheck suspect corrupt
FrameMedic.exe schedule install|remove|status
FrameMedic.exe set-key <connection name>|plex|jellyfin|emby
FrameMedic.exe confirm-keys
FrameMedic.exe tools [--set ffmpeg=C:\ffmpeg\bin] [--clear smartctl]
FrameMedic.exe update [--install]          (never goes back to an older version: use About > Install another version)
FrameMedic.exe export-logs [--complete] [--out FOLDER]
```

## Releases and code signing

Every release is built by [GitHub Actions](../.github/workflows/release.yml) from this repository when
a version tag is pushed, so the exe comes straight from the public source. Releases aren't code-signed:
compare a download with its published `.sha256` to check it.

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
- **Contributing:** open an [issue](https://github.com/Featherwolf/FrameMedic/issues) first to talk about the change.
