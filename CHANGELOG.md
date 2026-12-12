# Changelog

## 0.3.0

- **See the scan going on now, and stop any scan.** While a scan runs, the Dashboard shows it below the
  tiles: whether it's the scheduled scan or a manual one you started, what
  it checks and when it stops, its stages (done, now, still to come), how far along the current step is
  (with its pace and how many more files it will get through before it stops), how much of its time it has
  used (or, with no end time, how many stages are done), the files being checked at this moment and what
  it has found so far. **Stop** in the sidebar, on the Dashboard and in the notification-area menu now stops
  any scan, the scheduled one included: the first press lets the checks in progress finish (progress is
  saved), a second press (*Stop now*) abandons them too (those files are checked next time). The
  notification-area menu and the sidebar show the scan's progress too.
- **A shorter safety-brake notice.** Two sentences: since when replacements and automatic deletions are
  paused and why, then what to do, with the kind of error on a line of its own (brakes set by earlier
  versions read the same way). A brake for many files failing the same way no longer assumes a checking
  problem: it can just as well be a damaged batch of files. Beside *Release brake*, **Show the files** opens
  the files it's about and **Brake settings** opens Settings > Replacement at the safety brake. *Release
  brake* releases only the brake you were shown: one that came on since stays on.
- **Clearer warnings, with buttons that go to the cause.** Notices and error messages were checked for
  accuracy and reworded where needed: a failing drive's notice says whether replacements really pause (it
  said so even with that pause switched off), several unreachable library folders read properly, and a
  missing scheduled task offers *Set it up*. A notice whose cause is a setting opens Settings at that
  setting, not just the Settings page; the silent-corruption notice has *Show them*; a scan that can't start
  (FFmpeg or library folders missing) offers to open Tools or Connections. The smartctl notice appears only
  while drive checks are on, as a warning (Windows' basic disk health still works without it), with a
  button to the drive settings.
- **Update and a running scan.** If a scan is running when you press *Install and restart*, FrameMedic
  offers to stop it (after the checks in progress) and installs as soon as it has stopped, instead of only
  asking you to stop it first.
- **Jellyfin and Emby.** Connect either (or both, alongside Plex) under Connections. Like Plex, they're
  only read from: files the server couldn't read (no duration, no streams or no video) are checked first,
  and checks pause while it's transcoding. If the server sees your drives under other paths (Docker,
  another PC), *Read folders* lists its library folders so you can say where each one is on this PC.
- **Choose what gets deep-checked first.** Settings > Checks > Deep-check order lists the warning signs
  the quick checks find (your media server couldn't read a file, the quick check found something odd,
  shorter than its runtime, and so on). Drag them into the order you want; the top one goes first.
- **A tidier sidebar.** Connections and drives show as coloured bubbles (green fine, yellow needs a look,
  red a problem, grey not checked yet), bigger and easier to read. Point at one for details, or press the
  arrow to see the full list. FrameMedic remembers which lists you opened.
- **Report broken download.** When a replacement's new copy is bad too, select it on the Replacements page
  and press *Report broken download*. FrameMedic looks up the release in Sonarr/Radarr's history and copies
  its name. If the release came from a site in your list (Settings > Replacement > Your indexer and tracker
  sites), it also opens that site's home page, where you search for it and report it. The address comes from
  your list, never from the download history, so nothing in a history link (a passkey, an API key) is passed
  on; your browser simply opens that home page.
  FrameMedic itself blocklists, sends and changes nothing.
- **The portable download is now `FrameMedic-Portable.exe`.** The same file is still attached as
  `FrameMedic.exe` for a while, so older versions can find their update.
- **Updates on a schedule, and automatic install if you want it.** FrameMedic checks for a new version at
  start-up and then every 24 hours while it runs (Settings > App > Updates: change the hours or turn
  checking off). New, off unless you turn it on: **Install updates automatically**. It downloads and
  verifies the update, waits until no scan is running, and gives you a minute to say *Not now* before it
  installs and restarts. Just before installing it decides again from your settings as they are then (so
  turning it off, or skipping that version, during the minute stops it), and it waits while a dialog is
  open. An installation for all users still asks you, because it needs admin approval. If an automatic
  install doesn't finish, the Dashboard says so, and FrameMedic waits a day before trying that version again.
  **A portable copy no longer replaces itself:** its update is downloaded and checked, then saved to your
  Downloads folder for you to swap in (automatic install only tells you it's ready). An installed copy is
  updated only from the version that's installed, with a download whose own version is the one offered, never
  to an older version unless you chose it, and *Skip this version* is never undone by a check running at the
  same moment. `FrameMedic.exe update` never goes back to an older version
  (going back is in About > *Install another version*, which makes it safe first). The installer itself also
  never puts an older FrameMedic over a newer one in the folder it installs to (checked right before it
  writes anything); going back is done from FrameMedic. Each release file is downloaded only from its own
  name, and the app and its installer are told apart, so one can never be installed in place of the other.
- **Settings, grouped by what you'd do together.** Five tabs: **Schedule** (active hours, speed and load,
  re-checking), **Checks** (what's checked and in which order), **Replacement** (the mode, limits, the
  safety brake, quarantine, Report broken download), **Integrity** (checksums, drive health, junk) and
  **App** (window, appearance, updates, tools).
- **A switch and two settings for the safety brake.** Settings > Replacement > Safety brake: turn it off
  (it asks first, and the dashboard says so while it's off), and set how many new corrupt files in one run,
  and how many files failing the same way, put it on. Recommended: leave it on.
- **Replacements are checked again once after updating.** A replacement now counts as checked only after a
  deep check made on this PC of that exact file, after it arrived: the file is held so nothing can change or
  replace it during the check, the check keeps the file's fingerprint (all of a file up to 2 MB, the first and
  last megabyte of a larger one), and "after it arrived" is counted in the database's own order of events, not
  by the clock. Another file put at the same path, a result in a database you import, or a verification an
  earlier version made never counts. The replacement is also held unchanged while its original is checked a
  last time and deleted. A replacement's checksum starts afresh when it arrives. Earlier versions couldn't tell these
  apart, so every replacement that's checked or waiting for its check goes back
  to waiting: its new copy is deep-checked here, and its quarantine period starts again from that check.
  Nothing is moved or deleted. Problems in an imported database are checked here too before they can start a
  replacement.
- **The safety brake sees every finding.** Before Auto-replace acts, it also counts what scans that were cut
  short or ran in Report only found. If you switch on Auto-replace after a Report-only scan found many corrupt
  files, the brake may come on: look at a few of them, then release it.
- **Export logs to get help.** Activity log > *Export logs...* saves a zip with the last 30 days of the
  activity log, a summary of your setup and a short list of settings that help to diagnose
  a problem (numbers, switches and choices; no addresses, folders, names or connection IDs) to your Downloads
  folder. *De-identified* (the default) replaces
  file and folder names, server addresses, connection, site and media titles, your Windows user and computer
  names, email and IP addresses with placeholders such as `<folder 3>`, for attaching to a GitHub
  issue; it also leaves out ports, exact run times and drive models. *Complete* keeps them,
  for someone you trust. API keys, tokens and other sign-in values are removed from both (if the saved keys
  can't be read, nothing is exported); only the activity log this version writes (`activity.log`) is included,
  not one an earlier version wrote; your indexer and tracker sites appear only as a count; the export runs no
  other program, and nothing is sent anywhere. Also `FrameMedic.exe export-logs`.
- **Your indexer and tracker sites** (for Report broken download) are saved as the site's address only: a
  pasted RSS or API address keeps none of its path, key or passkey.
- **Links in update dialogs and release notes** open only this project's own pages.
- **Messages about Sonarr, Radarr, Plex, Jellyfin or Emby errors** now say only what was asked and the status
  (for example `GET /api/v3/series -> HTTP 401 Unauthorized`), never the text a server or proxy sent back; an
  ID a server supplied shows as `{id}`, release names from their history are no longer kept, and series and
  film titles are checked before they're stored or logged.
- **ffmpeg, ffprobe and smartctl are never taken from the folder FrameMedic is started in,** only from the
  location you set (a full path; a relative one is never used), PATH folders and the usual install folders,
  and are only ever started from a full path.
- **Moves only what you chose.** Restoring from quarantine moves the file back only if it's the one FrameMedic
  put there; *Move to quarantine* for junk moves only the plain file that was listed; a replacement, or a hold
  in quarantine for a folder without Sonarr/Radarr, moves only the very file its fresh check read (a good copy
  put at that path meanwhile is left alone), and not if you asked for a re-check or marked it to keep while
  it was being prepared. *Ready to delete* asks Sonarr/Radarr again, at the moment of deleting, that the
  replacement is still the item's file. A file held in quarantine after an interruption can be restored.
- **An unreadable record from Sonarr/Radarr** skips that item instead of stopping the run.
- **Ready to delete** holds the replacement and checks it once more at the moment of deleting; Sonarr/Radarr
  must name exactly the episode or movie asked for before anything changes there (and checks once more
  after blocklisting, right before the delete); a rollback moves back only the exact file FrameMedic moved;
  a move to another drive holds the file from the start, so exactly that file is copied and removed; and
  *Move to quarantine* for junk moves only the file as it was listed.
- **Tools are programs.** ffmpeg, ffprobe and smartctl must be the `.exe` itself: a `.cmd` or `.bat` wrapper
  is no longer used (a file name with `&` in it could have been read as a command).
- **The installer puts only FrameMedic.exe in the folder you choose** (its licence and third-party notices are
  inside it, under About), so it never replaces a file of yours there; it replaces, restarts or runs a
  FrameMedic.exe only if it's the exact one it installed there itself (another one in that folder means
  "choose another folder"; nothing is changed).
- **Every move goes through one hold of the file** (nothing else can change it meanwhile): it must be the
  file that was checked or listed, a link is never moved or followed, and a move to another drive keeps a
  file's extra data (such as where a download came from).
- **Drive health:** Windows reporting a hardware error counts as failing, and no quarantined original is
  deleted automatically while a drive reports failing.
- **Connection checks never show or keep your server's address** in their messages (it can hold a sign-in
  value); folder and release names a server sends are checked against every key you've saved.
- **A failing drive is never hidden** when Windows and smartctl disagree about a disk: if Windows reports
  it failing, it counts as failing. A disk SMART found failing stays failing (with replacements and
  automatic deletions paused) until smartctl reads it again: if smartctl can't (it isn't found, a `.cmd`
  or `.bat` wrapper is no longer accepted, or it needs administrator rights), the Drives page says so.
- **Opening FrameMedic while a scan runs.** The window no longer fails with "database is locked" when a
  scan is running: opening the database only needs to wait when it's being upgraded (and then it says so
  and offers to try again), and a scan saves its progress after every check instead of every 20.
- **Keys stay with their address.** Every API key and token is only ever sent to the address it was saved
  for. If you change a connection's address, FrameMedic asks for its key again instead of sending the old
  one to the new address. A key and its address are saved together.
  - **After updating, confirm your keys once.** Keys saved by an earlier version (including the earlier
    0.3.0 betas) don't record their address in a way this version trusts, so FrameMedic doesn't use them until you confirm it, one connection at a time: press
    *Confirm addresses* on the Connections page (or run `FrameMedic.exe confirm-keys`). Until then,
    replacements and media-server checks for those connections wait; scans carry on.
  - Going back to a version before 0.3.0 means entering your keys again there.
  - A redirect to another address is refused, and versions, names and folders a server sends back are
    checked before they're shown or saved.

## 0.2.1

Fixes for good files being judged corrupt or suspect, found by testing every video, audio and HDR
format in a real library (Dolby Vision 5/7/8, HDR10, HDR10+, HLG, VC-1, MPEG-2/4, AV1, VP9, TrueHD and
E-AC3 Atmos, DTS-HD MA and more) with ffmpeg 8 on GPU and CPU.

- **Dolby Vision profile 7 remuxes** (the two-layer kind on UHD Blu-rays) made ffmpeg 7 and 8 print
  "PPS changed between slices" while decoding. FrameMedic counted those messages as damage, so good films
  were judged corrupt. They're now ignored, like the related "First slice in a frame missing" already was.
  Real damage still shows up through other messages.
- **HEVC TV recordings and other open-GOP files:** "Error constructing the frame RPS" right after a jump
  into the file is now ignored. It always comes with "Could not find ref with POC", which already was.
- **DVD-era AVI and MPEG files:** ffmpeg 7 and 8 report audio decoder hiccups after a jump in a new
  format, which FrameMedic didn't recognise as audio, so the usual small allowance didn't apply. It
  does now.
- **DRM-protected files** (iTunes purchases, encrypted MP4) are reported as DRM-protected, never as
  corrupt, and are never replaced automatically. FrameMedic looks inside the file as well as asking
  ffprobe, because older ffprobe versions don't show the protection. A file whose video format this
  ffmpeg can't decode is reported the same way.
- **Your saved list of ignored messages** gets the new entry once. A built-in entry you removed yourself
  stays removed.
- **After updating,** every file judged only on the number of error messages is checked again. A
  replacement paused because its new copy was judged that way completes on its own once that copy passes.
  Nothing is moved or deleted by this.
- **If the safety brake mentions "PPS changed between slices",** it was most likely this false alarm.
  After updating, let the files it names be checked again, and release the brake once they check clean.

**0.2.1-beta.2: more false alarms from a real library, and real damage still found**

- **Cover art and subtitles.** While opening a file, ffmpeg also looks at its cover picture and subtitle
  tracks. A cover stored in the wrong format (a JPEG labelled as PNG, for example) or an odd subtitle picture
  made it print an error, and because FrameMedic opens a file once for every sample it decodes, that one
  error was counted 10 to 27 times. Good episodes and films were called corrupt. Messages about cover
  pictures and subtitles no longer count (FrameMedic doesn't check those), and anything ffmpeg says while
  opening a file counts once.
- **One failure, one error.** ffmpeg 7 and 8 report a failing sound packet twice (the decoder's reason, then
  "Error submitting packet to decoder"). That now counts once, as with older ffmpeg.
- **Sound problems alone never make a file "corrupt".** A file whose picture decodes cleanly but whose sound
  has errors is now *suspect*: listed for you to look at, never replaced automatically. Real damage almost
  always reaches the picture too, and sound decoders differ much more between files and ffmpeg versions.
  Mark such a file "Replace on next run" if you want a new copy.
- **Older AVI and MPEG files:** after a jump into the file the sound decoder can need several packets to find
  its footing (up to 10 messages, measured on real files that decode without a single error from start to
  finish). Such messages are now tested: the sound is decoded again without the jump, and only what both
  decodes report counts. If that second decode doesn't run cleanly to the end, nothing is taken off.
- **Dolby Vision and other files that carry their decoder setup only now and then** ("PPS id out of range",
  "VPS 0 does not exist" after a jump): such samples are decoded again with the start of the file first, as
  was already done when nothing decoded at all. Real damage still shows.
- **A sound track this ffmpeg can't decode.** Some TrueHD tracks use a feature ffmpeg 8 hasn't implemented
  (ffmpeg 4.4 plays them). Every packet failed, and every sample read on to the end of the file: one film was
  stored with 49,995,163 errors. Such a track is now left out of the checks, and the file is *suspect* with a
  note saying which track couldn't be checked and that this isn't damage.
- **H.264 after a jump:** up to two "mmco: unref short failure" per sample are forgiven when the sample jumped
  into the file (the picture refers to pictures from before the jump). Anywhere else it still counts.
- **Files that don't record their length** (written as a stream) were called corrupt. They're now *suspect*,
  with how far their data actually runs, and checked like any other file. If the end of such a file can't be
  read this time, it's tried again later.
- **No check can run away:** a decode that writes an endless stream of messages is stopped (and its sample is
  never counted as clean).
- **After updating,** every result judged on the number of error messages, cut short by a timeout, or "duration
  missing" is checked again. Nothing is moved or deleted by this.
- **If the safety brake names one of these messages** ("Invalid PNG signature", "Header missing",
  "Bitmap dimensions", "PPS id out of range", "No restart header"...), it was most likely one of these false
  alarms. Let the files it names be checked again after updating, and release the brake once they check
  clean.

## 0.2.0

A safety release, after twelve rounds of independent adversarial review of the code. Out of the box
nothing has changed: FrameMedic only reads your files until you turn on Auto-replace.

**Replacing files: stricter rules**
- **Brakes against a checking mistake.** If a replacement's new copy fails its check too, that item is
  paused with both copies kept, and nothing about it is replaced or blocklisted again until you decide.
  If 3 or more files are flagged only for the same kind of error message, the safety brake goes on
  before anything is replaced (releasing it accepts that kind of message). And a file judged only on
  the number of error messages must also fail a second, plain CPU decode before it's moved (if that
  decode can't read the file, nothing moves).
- **A daily limit.** At most 10 automatic replacements in any 24 hours, across runs (Settings >
  Replacement), whatever the reason, so even a kind of mistake nobody foresaw can't run far. Every
  automatic attempt counts, also ones that were undone; files you mark yourself don't.
- **A new copy is judged before anything else moves.** What a run's checks find about newly arrived
  copies is recorded before its second round of replacements, and a copy still waiting for its check is
  never picked for replacing. When you ask for another try, the exact download that brought the bad copy
  is identified before anything moves, and only that one is blocklisted.
- **A file can't be read? That's not damage.** A locked or busy file, a permission error or a share
  that dropped is now "couldn't read, will try again", never "corrupt". The same goes for a check of
  the end of a file that timed out.
- **Fresh evidence before anything moves.** Before a file is replaced it must be unchanged since it
  was checked, and a new check must find the damage again. If it doesn't, the file is queued for a
  full check instead.
- **A short runtime is reported, never replaced.** Being shorter than Sonarr/Radarr's runtime makes
  a file *suspect*, not *corrupt*.
- **Replacements are tracked in Report only too.** Arrivals and checks of new copies are followed in
  every mode, so earlier replacements complete; only deleting the old copies waits for Auto-replace.
- **Re-check requests come first.** Files you asked to check again are checked before any
  replacement, and are never replaced while they wait, even if you ask while a run is checking them.
- **Matching is stricter.** If more than one Sonarr/Radarr record matches a file (also two series in one
  folder), or the record's size differs from the file's, FrameMedic leaves it alone and asks you to look.
  Right before deleting, it asks Sonarr/Radarr again: the record must still be this file, and nothing
  for it may have started downloading.
- **Folders inside folders.** A file belongs to the innermost library folder it's in. If any folder it's
  in isn't connected to Sonarr/Radarr, it's never sent to them. Overlapping folders are refused when
  you add them.
- **Order of steps.** The file is moved to quarantine first; only then may Sonarr/Radarr blocklist
  the release or delete their record. If their answer to a delete is lost, FrameMedic asks what
  happened (a gateway timeout counts as "not sure"); if it can't tell, the file stays in quarantine and
  is flagged. Putting a file back never overwrites a newer copy, and sorting out a cut-off move never
  deletes anything: both copies are kept and listed for you.
- **Before the delete,** if a file appeared at the original path meanwhile, nothing is deleted; and if
  Sonarr/Radarr don't confirm a delete but still list the file (also after a crash), the original stays
  in quarantine rather than being put back where an unfinished delete could reach it. Restoring such a
  file uses a side name.
- **Moving to another drive is safe.** The copy never overwrites anything, a copy that's cut off (a full
  disk, a crash) is cleaned up, and the original is removed only if it's unchanged; otherwise both are
  kept and listed. Holding a file in quarantine is recorded before it moves, so it can't get lost.
- **Deleting old copies.** A quarantined original is deleted only once its replacement arrived,
  passed a check made *after* it arrived, and the quarantine period has passed since then, and only if
  the replacement is still in the library, unchanged and good at that moment (the exact file that
  passed, by a fingerprint of its first and last megabyte: if another file takes its place, it has to
  pass its own check and the period starts again). The quarantined copy must also still be the one
  FrameMedic put there; entries quarantined before 0.2 are never deleted automatically (use Ready to
  delete).
  Never while the safety brake is on.
- **Ready to delete.** On the Replacements page, tick quarantined files (or Select all) and press *Ready
  to delete* to remove them for good now instead of after the quarantine period. Whether each has a good
  replacement in the library is checked at that moment; for any that don't, you choose: delete all,
  only those with a good replacement, or cancel. They're checked again when they're actually deleted,
  and only the exact file you clicked on is deleted. Each deletion goes in the deletion log.
- **Several episodes in one file.** A replacement counts as arrived only when every episode the old
  file held has a file, and such originals are never deleted automatically. Every deletion is written to a new **deletion log** (Replacements >
  Deletion log).
- **Limits hold.** Every attempt (also held files and failed tries) counts towards the per-run limit,
  and restoring a file can't happen while a run is deleting files.

**New**
- **First-time setup.** A short wizard on first start: libraries, what happens to broken files,
  quarantine, when to check, decoding device and tools. Nothing is preset: automatic checks are off until
  you tick them, and the first quick check only reports. Cancel offers to undo the libraries you added. Run it again from Settings > General.
- **Run without Sonarr/Radarr.** Each connection has a *Connect to Sonarr/Radarr* switch, and plain
  folders can be added under Connections. Those folders are checked and reported. Connections says
  that FrameMedic can't replace files there, and lets you choose: report only, or hold broken files
  in quarantine (never deleted).
- **Choose the quarantine folder.** A folder at the top of each library's drive (as before), or one
  folder you choose.
- **Audio that stops early.** A file whose audio ends well before the picture (players often stop there)
  is reported as suspect, with where the audio stops.
- **Choose the decoding device.** CPU only, the Windows default GPU, or a specific GPU when the PC has
  more than one.
- **What's new.** These notes show after every update, and from About.
- **Install another version.** About > *Install another version* goes back to an earlier release
  (or forward to a specific one), with the usual checksum check. Going back switches FrameMedic to
  Report only first, because older versions don't know the newer safety rules.
- **Beta versions.** New versions come out as betas first; tick *Include beta versions* in Settings >
  Updates to get them.

**Fixes**
- **Good 4K remuxes were judged corrupt.** For each image-based subtitle track, ffmpeg prints a harmless
  two-line warning; the second line was counted as a decode error, so remuxes with many subtitle tracks
  looked badly damaged and could be replaced (with a good copy that was then judged bad too). Only real
  error messages count now. After upgrading, every file judged on its number of error messages is checked
  again automatically, and replacements waiting on such a check go back to waiting for it; nothing is
  replaced or deleted by this. A paused replacement whose new copy later passes completes normally.
- A library folder that's offline no longer stops the whole run: it's skipped, and its files are kept.
  A subfolder that can't be read doesn't make its files disappear from the list either.
- Checksums were no longer re-verified after a file was checked again; they are now, and the ones
  affected are repaired once after upgrading. Verdicts are also recalculated under the new rules then.
- A GPU decode that fails part-way is redone on the CPU, and a file that becomes locked during a check
  is checked again later instead of being judged.
- Quick checks that couldn't read a new file are retried, and a read of a file's end that fails part-way
  is retried instead of being taken as a cut-off file.
- Folders are compared by their real location (links and junctions resolved) when deciding which
  library a file belongs to, and a FrameMedic quarantine folder can't be added as a library.
- No run starts while FrameMedic's installer is working.
- Junk files can be moved to a quarantine folder on another drive; tidying quarantine only removes
  empty folders FrameMedic made, and never follows links.
- What's new shows the notes when moving between betas and to the final release.
- Old update downloads are cleaned up (only FrameMedic's own files, never links), and updates only ever
  download from this project's GitHub releases, also from update details saved earlier.
- An imported database brings its replacements in as history, to review, never to act on or count as
  evidence.
- Before an original is deleted, or a paused replacement is accepted, Sonarr/Radarr must confirm the new copy
  is still that item's file.
- A file inside a quarantine folder is never picked for replacing.
- A stop request sent just as a run started could be lost.
- Paths with curly apostrophes (’) could break setting up the scheduled task.
- A scan in another Windows session is now seen by the installer and uninstaller.
- Uninstalling only deletes FrameMedic's own files from its data folder (other files in it are left
  alone) and tells you if some couldn't be removed.
- A warning when runs while logged off can't reach a network share that needs your sign-in.
- Quitting waits for checks in progress and never leaves a background task running.
- Switching Appearance while a wizard was open could crash.

**Security**
- An API key is never sent to another address if Sonarr, Radarr or Plex redirects, and keys are
  removed from error messages (also when the message is shortened).
- The test suite no longer touches the Windows Credential Manager.
- Updates only download from GitHub's own addresses, are re-checked right before they're installed,
  and must be signed by the same publisher once releases are signed.
- The release workflow uses pinned versions of its actions and signs only tagged builds.

## 0.1.17

- **Sidebar status, one per row and grouped.** *Run* (the current or next run), *Connections* (Sonarr,
  then Radarr, each with its library folders under it, then Plex) and *Drives* (each drive), every row
  with its own coloured dot and a tooltip. Library folders show whether this PC can reach them; that's
  checked in the background so an offline drive can't slow the window down.

## 0.1.16

- **Refresh on the Replacements page.** A Refresh button reloads both lists and shows when they were
  last updated; your selection is kept. While the nightly run is going, the Dashboard, Replacements
  and Drives pages also update by themselves every 30 seconds.

## 0.1.15

- **Choose what to run.** Run now's menu offers a full run, quick checks only, deep checks only,
  checksums only, a 200-file sample, a report-only run, or a run that stops at the end of active hours.
  `run --only quick|deep|checksums` does the same from the command line.
- **Act on many files at once.** The Files page has a tick box per file and *Select all*; the buttons
  act on the ticked files.
- **Nothing gets scheduled twice.**
  - A new *Scheduled* column shows what's queued for each file: *Check queued*, *Replace queued*,
    *Replacing*, *Marked fine*.
  - "Check again next run" now really waits for the next run, where those files go first, instead of
    clearing their results straight away.
  - Buttons only offer what would change something, and a note says what was queued and what
    already was.
  - Every background task (connection tests, tool checks, drive checks, update checks, checking a
    file) runs once at a time with its button locked meanwhile. A scan can't start on top of the
    nightly run, and checking a single file waits until no scan is running.
- **Setup check as notices.** Its problems, warnings and tips now show as dashboard notices (most
  serious first, three at a time) instead of a separate section.
- **At a glance in the sidebar:** the current run or the next one, a dot for each connection, and drive
  health.
- **Replacements:** a *Completed* filter (verified and cleared), plus *In progress* and *Undone*;
  clearer status names.
- **Appearance:** follow Windows, or always light or dark (Settings > General). Switches immediately.
- Fixed a rare crash: Python's garbage collector could free a Qt window on a scan thread. Cycles are
  now collected on the window's thread only.

## 0.1.14

- **The scroll wheel no longer changes fields you haven't clicked.** Fields that had focus without
  being clicked (for example the first field of a Settings tab, which gets focus automatically) still
  took the wheel. Now a number field, drop-down or time field only reacts to the wheel after you click
  into it, until you leave it; otherwise the page scrolls. Tested with real Windows mouse messages.
- **Dark theme polish.** Text and number fields have their own background and visible borders,
  buttons stand out from the cards, and scrollbars, drop-down lists and menus match the theme (in
  light mode too).
- **Shorter help.** Every ⓘ hint, page description, dashboard notice and Setup check message was
  rewritten to the point.
- The Junk review's Kind column starts wide enough to read; the line under the Settings tabs is gone.

## 0.1.13

- **A more polished look throughout.**
  - Settings, the Plex settings and the connection dialog share one form layout: labels in one
    column, every control (text box, number, checkbox, choice) lined up in the next, each followed by
    its ⓘ hint. Clicking a label ticks its checkbox.
  - Section titles sit inside their cards instead of on the border.
  - Checkboxes and radio buttons are the same size and line up; checkboxes inside tables match too.
  - The optional end of active hours is its own "Stop at a set time" switch, so it no longer pushes
    the time field out of line.
  - Fields show a focus outline and a clear disabled state.
  - About shows the third-party notices formatted instead of as raw text; the Activity log says so
    when it's empty; dashboard tiles keep their text at the top.
- **No accidental changes while scrolling.** Number fields, drop-downs, time fields and the Settings
  tabs ignore the mouse wheel until you click into them, so scrolling a page scrolls the page.

## 0.1.12

- **Notification-area icon.** FrameMedic shows an icon near the clock while it runs:
  - Closing the window keeps FrameMedic running there, so a scan carries on in the background.
    Right-click the icon to open the window, run or stop a scan, or quit. Settings > General can
    switch this off.
  - The nightly run shows the icon too (when you're logged in), with its progress, a Stop option, and
    a notice when it finds new problems.
  - While the window is open, it shows the nightly run and can stop it.
  - Starting FrameMedic again brings the open window forward instead of opening a second copy.
- **Tips can be dismissed.** Each tip in the Setup check has a ✕; a dismissed tip doesn't come back.
  Settings > General can turn tips off altogether, or bring dismissed ones back. Problems and warnings
  are always shown.
- `run --no-tray` runs without the icon.

## 0.1.11

- **Clearer tables you can resize.** Every table has visible column dividers. Drag a divider to change
  a column's width, or double-click it to fit the column to its contents. Widths are remembered per
  table, and right-clicking a column header offers *Fit all columns* and *Reset column widths*.
- **Tidier Settings.** Settings are grouped into five tabs (General, Checks, Replacement, Integrity,
  Tools), every field lines up in one column, and the explanations moved into small ⓘ hints that
  show when you point at or click them. Labels are shorter, and Save stays in view.
- Dashboard tiles are evenly sized again; long tile text wraps.
- Fixed the "Junk & leftovers" settings title showing as "Junk _leftovers".

## 0.1.10

- **Connection problems are caught and explained.** FrameMedic checks Sonarr, Radarr and Plex at
  start-up, every 5 minutes, after each scan and whenever you press **Try again**. When one can't be
  reached, it says why in plain words (nothing answering, a refused API key or token, or an address
  that isn't Sonarr/Radarr) and what to check:
  - **Connections:** a Status column for each connection, an alert with **Try again**, and the Plex
    status under its settings
  - **Replacements:** an alert that replacements for that connection can't go ahead, with **Try
    again** and **Open Connections**
  - **Setup check:** listed as a problem
- **Red ! in the sidebar** on any page with something to fix: Connections (a connection can't be
  reached), Replacements (Sonarr/Radarr unreachable, safety brake on, or replacements needing
  attention), Files (silent corruption found), Drives (a failing drive), Settings (a required tool is
  missing, or the scheduled task is missing or starts a copy that's gone) and Dashboard (any of
  these). Hover over the item to see why.

## 0.1.9

- **The nightly task follows the copy of FrameMedic you use.** After switching from the portable exe
  to the installed app (or moving FrameMedic), the scheduled task kept starting the old copy, and
  pressing Save didn't fix it unless a schedule setting had changed. Now:
  - FrameMedic repoints the task automatically when it starts, if the copy the task runs no longer
    exists
  - Save always repoints a task that's missing or starts another copy
  - the Setup check shows which copy the task starts, flags it as a problem when that file is gone,
    and has a one-click **Point it here** (or **Create it**) button
- After an update of an all-users install, FrameMedic restarts with your normal rights instead of
  the installer's admin rights.

## 0.1.8

- **Update notice on the dashboard.** When a new version is out, the dashboard says so, with a button
  to see what's new and update (the status bar button stays too). The notice is remembered between
  launches until you update or skip that version.
- **Fewer, more useful notices.** The dashboard shows at most three notices at a time, most serious
  first: problems, then warnings, then updates, then information. The rest move up as those are
  cleared, and a *Show all* link lists everything.
- Fixed old notices and Setup check rows briefly showing through after the dashboard refreshed.

## 0.1.7

- **Deep checks go where the damage is likely.** After the quick check of every file, deep checks
  are ordered by risk instead of only by age:
  - files Plex couldn't analyse
  - files the quick check found odd
  - files shorter than their expected runtime
  - files in a folder that already has a corrupt file
  - files with much lower bitrate than the rest of their folder
  - files ffprobe warned about
  - files in a show with corrupt files

  Everything else follows, newest first.
- **Quick check everything now:** a new Run option (and `run --quick`) that does only the fast pass
  over every file, so you get the full picture of obviously broken files within hours.
- **First scan prompt:** once library folders are set up, the dashboard offers *Start the first
  scan* and explains what happens.
- The scan-time tile shows how many files with warning signs are waiting to go first.

## 0.1.6

- **Installer.** `FrameMedic-Setup.exe` installs FrameMedic properly:
  - per user by default (`%LOCALAPPDATA%\Programs\FrameMedic`, no admin), or for all users in
    Program Files
  - a Start menu shortcut, an optional desktop shortcut, and an uninstall entry in Windows Settings
    > Apps
  - upgrades in place, keeping settings, results and the scheduled task
  - the uninstaller removes the nightly task and asks whether to also delete settings, results and
    saved API keys; media files are never touched
  - the installer and uninstaller wait for FrameMedic to close (or ask you to close it) and never cut
    off a running scan; the uninstaller leaves a scheduled task alone if it belongs to another copy
- The portable `FrameMedic.exe` is still published for those who prefer it. About shows whether a
  copy is installed or portable, and a portable copy can be installed from there.
- Installed copies update through the new installer (quietly, then restart); portable copies keep
  swapping the exe in place. `FrameMedic.exe update --install --force` reinstalls the latest version.
- Release builds now include the installer, ready to be signed together with the app.

## 0.1.5

- **Custom tool locations.** If ffmpeg, ffprobe or smartctl isn't found automatically, set where it
  is in Settings > Tools.
  - You can enter the program itself or the folder it's in (its `bin` subfolder works too). Picking
    ffmpeg also fills in ffprobe from the same folder.
  - Each tool is test-run and its version shown, along with where it came from (your location or
    found automatically). A location that doesn't work is flagged.
  - The dashboard's missing-tool error has a *Set location* button.
  - On the command line: `FrameMedic.exe tools [--set NAME=PATH] [--clear NAME]`.
- Setup check: warns when a custom tool location doesn't work, and when ffmpeg and ffprobe come from
  different FFmpeg builds.
- Small interface polish in the sidebar and on the About page.

## 0.1.4

- **Update wizard.** FrameMedic checks this project's GitHub releases (at most once a day; can be
  turned off in Settings > Updates) and shows an "Update to x.y" button. About > Check for updates
  opens the wizard:
  1. shows what's new
  2. downloads the new exe with progress and a Cancel button
  3. verifies it against the published SHA-256 checksum
  4. swaps it in place and restarts

  Settings, results and the scheduled task are kept. The previous copy is removed on the next
  start. It refuses to install while a scan is running, and if FrameMedic can't write to its folder
  it offers to save the new exe to Downloads instead. On the command line:
  `FrameMedic.exe update [--install]`.
- **Release builds by GitHub Actions** on every version tag, ready for free code signing through the
  SignPath Foundation. Adds `CODE_SIGNING_POLICY.md` and `docs/SIGNING.md`.

## 0.1.3

- New app icon: a flat teal tile with a white "FM" monogram, drawn in code.
- New teal colour theme, light and dark (status and chart colours unchanged).
- The sidebar shows the icon. Checkbox and radio styling matches the theme.
- Settings: long checkbox descriptions now wrap instead of widening the page.
- **Average scan time.** Each check is timed. A dashboard tile shows the average per file (deep and
  quick, plus checksum speed) and estimates how many nights the remaining deep checks need with the
  current active hours and worker count.
- **Setup check.** A dashboard card lists anything wrong or improvable, each with a button to the
  page that fixes it:
  - missing API keys and unreachable library folders
  - automatic runs off, a missing or moved scheduled task, or no run for days
  - very short active hours or a slow backlog
  - GPU decoding off
  - corrupt files waiting while in Report-only mode
  - Plex or checksums off
  - failing or warning drives, limited SMART data, and low free space

## 0.1.2

- **Checksums against silent corruption (bitrot).**
  - A SHA-256 baseline of every file that passed its checks, re-verified every 90 days
    (configurable).
  - A changed checksum on an unmodified file is reported. It's report-only by default, or can be set
    to replace automatically.
  - Files are read in full, gradually, at background priority. Reading pauses with active hours and
    stops immediately on Stop now.
- **Zero-filled data detection.** A fast sampled check during the quick check, plus an exact count
  of zeroed MiB while checksumming. This catches incomplete downloads and copies.
- **Runtime check.** Files much shorter than the series or movie runtime known to Sonarr/Radarr are
  flagged: suspect under 50%, corrupt under 25%. Specials are skipped.
- **Content checks.** Picture that's black or frozen, or audio that's silent, in most deep-check
  samples is flagged as suspect.
- **Junk & leftovers.**
  - Programs, scripts and shortcuts, plus partial downloads and leftover archives, found in library
    folders.
  - A dashboard tile and warning, a Review dialog with "Move to quarantine", and a CSV export.
- New settings sections for all of the above. The dashboard shows checksum coverage.

## 0.1.1

- **FrameMedic active hours.** Daily start time plus an optional end time; windows can cross midnight.
  - At the end time, checks in progress get a configurable few minutes to finish and are then
    abandoned. Abandoned files stay unchecked and go first next time; a half-checked file is
    never recorded.
  - A replacement in progress is always completed or rolled back.
  - Work resumes where it left off at the next start. With no end time, a run continues until it's
    finished.
- **Crash and restart safety.**
  - Every run is recorded as it goes. An interrupted run is detected and the next run carries on.
  - Replacements are journaled (quarantine, then delete, then search). An interrupted replacement is
    rolled back, or finished if Sonarr/Radarr had already deleted the file.
  - The scheduled task also starts at log-on, so a run cut short by a restart picks up again within
    active hours.
- Replacements from earlier runs now happen at the start of each window, so a short window that's
  full of checks can't hold them up.
- **Dashboard.**
  - Explains a paused, stopped or interrupted run: how far it got, what's left, and when it resumes.
  - Shows an error with download links when FFmpeg or smartmontools is missing.
- **Settings.**
  - New "FrameMedic active hours" section. Changing it updates the scheduled task.
  - "Recheck for tools" button.
- **Run now** offers to keep to active hours or ignore them. **Stop** finishes the checks in
  progress, and **Stop now** abandons them.
- The command line gains `run --ignore-hours`.
- Fix: the deadline wasn't noticed while every worker was busy with a long check.
- Settings from 0.1.0 (`stop_at`) are migrated to `end_at` automatically.

## 0.1.0

- First version.
