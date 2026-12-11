# Developing FrameMedic: rules of the road

These are the rules every change to FrameMedic follows, whoever makes it: a person, Claude or Codex. They
keep the project safe, focused and releasable. When a rule and a request conflict, stop and ask the owner.

## 1. What FrameMedic is for

**Goal:** find damaged or incomplete videos in a home media library, before someone hits them, and get good
copies back safely through Sonarr/Radarr. It's a Windows desktop app for people who run their own media
server.

**In scope:**
- checking files: quick checks, deep checks, checksums, drive health
- reporting what was found, clearly
- replacing broken files through Sonarr/Radarr, carefully
- running quietly on a schedule

**Not in scope (say no, or ask the owner first):**
- transcoding, remuxing, repairing or renaming media
- downloading anything itself
- managing libraries, metadata or Plex
- cloud services, accounts, telemetry or analytics
- platforms other than Windows (for now)

Every change should serve the goal above. If a request doesn't, say so before building it.

## 2. Principles, in priority order

1. **Never lose a user's file.** When in doubt, do nothing, keep both copies and tell the user.
2. **No surprises.** Out of the box FrameMedic only reads. Nothing is moved, deleted or replaced unless the
   user turned that on or asked for it.
3. **Evidence before action.** Act only on fresh, specific evidence about the exact file. A read that failed
   proves nothing. A guess or a coincidence is not evidence.
4. **Privacy and security.**
   - Keys live in Windows Credential Manager and never reach a log or a server other than their own.
   - There's no telemetry.
   - Updates come only from this project's releases and are verified.
5. **Plain, short words.** The UI and the docs explain what happened and what to do, briefly.
6. **Light on the PC.** Low priority, the user's active hours, the GPU where it helps.
7. **Stay in scope.** See section 1.

## 3. Safety rules (invariants)

These must always hold. A change that touches any of them needs a test that proves the rule still holds,
and a mention in the adversarial review brief.

- **Report only is the default.** In Report-only mode nothing is moved or deleted. The one exception is
  "Ready to delete", which the user asks for explicitly.
- **Not damage:** a file that can't be read (locked, permissions, a share or drive gone, a timeout) is an
  error to retry. A runtime shorter than expected is advisory only.
- **Before anything moves:**
  - The file is unchanged since its check.
  - A fresh check confirms the damage.
  - A verdict based only on counting error messages is confirmed by a second, plain CPU decode.
  - Nothing is queued for that file, and the user hasn't marked it fine.
- **Order of a replacement:**
  1. Move the file to quarantine (never overwrite anything; journal every step).
  2. Re-check the Sonarr/Radarr record, the download queue and the original path.
  3. Delete the record.
  4. Search for a new copy.
- **Uncertain outcomes are kept.** If a delete's outcome is unknown, the original stays in quarantine and
  is never put back where that delete could still reach it.
- **Permanent deletion of a quarantined original needs all of these:**
  - its replacement arrived
  - the replacement passed a check made after it arrived
  - the quarantine period passed since then
  - the replacement is still the exact verified file (fingerprint)
  - Sonarr/Radarr confirm, at that moment, that the replacement is the item's file
  - the quarantined copy is still the one FrameMedic put there (fingerprint)
  - the safety brake is off

  Entries without fingerprints are never deleted automatically. Every deletion is written to the deletion
  log.
- **Brakes and limits:**
  - per-run and per-day caps on automatic replacements
  - a pause when a replacement fails like its original
  - the safety brake when many files fail the same way, or a run finds many new problems
  - a pause while a drive reports failing
- **Folders:** a file belongs to the innermost library folder it's in. If any folder it's in isn't
  connected to Sonarr/Radarr, it's never sent to them. Quarantine folders are never scanned and never
  become libraries.
- **Going back** to an older version switches FrameMedic to Report only first.
- **Imported databases** are display-only history. Nothing in them counts as evidence and nothing in them
  is acted on.
- **Tests never touch the real world:**
  - a real library
  - the real scheduled task
  - Windows Credential Manager (except the opt-in vault test that CI runs)
  - Sonarr, Radarr or Plex
  - the network

  Use `FRAMEMEDIC_HOME` pointed at a temporary folder, and mocks.

## 4. Making a change

- **Start from a goal or a bug.** For a bug, first write a test that reproduces it, then fix it.
- **Keep changes small and focused.** One topic per commit, with a commit message that says why.
- **Tests:**
  - `python -B -m unittest discover -s tests` must pass, twice in a row for anything touching threads or the
    GUI.
  - Real-mouse tests: `tests/test_wheel_real.py`, run without `QT_QPA_PLATFORM=offscreen`.
- **UI changes:**
  - Take screenshots in light and dark, from demo data only (`tools/demo_data.py`, `tools/screenshots.py`).
  - Look at them before calling the change done.
- **UI conventions:**
  - Problems, warnings and tips appear as dashboard notices. The sidebar holds only glanceable status dots.
  - Explanations go behind (i) hints. Text stays short.
  - Tables get dividers, resizable columns, tick boxes where you act on rows, and Select all.
  - Number and choice fields ignore the scroll wheel until clicked.
  - One window per job; anything that runs in the background is never started twice.
- **Never weaken a safety rule (section 3) to make something work.** Ask the owner instead.
- **Documentation:**
  - User-visible changes go in `CHANGELOG.md`, in plain words.
  - Update `README.md` when what the app does changes.

## 5. Versions and releases

- **Versions** follow semantic versioning:
  - patch (0.2.1): fixes only
  - minor (0.3.0): features or behaviour changes
  - major: breaking changes to settings or data
- **Every release starts as a beta:**
  1. Tag `vX.Y.Z-beta.N`. GitHub Actions builds, tests and publishes it as a pre-release. Installed copies
     don't get it unless the user opted into betas.
  2. Smoke-test the published build in an isolated `FRAMEMEDIC_HOME`:
     - checksums match
     - a headless run on a test library behaves
     - the window starts
     - nothing outside the test folder changes
  3. If the database changes, try the upgrade on a copy of a real database (read-only, no scan, no service
     contact) and compare before and after.
  4. Run an adversarial review (section 6).
  5. The owner tests the beta.
- **Release blockers:** a finding blocks the final release if it can lose or wrongly change a user's file,
  leak a key, or run untrusted code, and it's real and reachable (checked against the code). Everything else
  goes into the next beta round.
- **Promoting a beta to the final release:**
  1. Bump `__version__` to `X.Y.Z`.
  2. Make sure `CHANGELOG.md` has the `## X.Y.Z` section.
  3. Tag `vX.Y.Z`. The final release is built from the same code as the beta that was reviewed.
- **Releases are built by GitHub Actions** from a tag, never on a personal PC. The workflow's actions are
  pinned to commit SHAs, and only tagged builds are signed.

## 6. Adversarial review

- **Who:** an independent reviewer (OpenAI Codex), run read-only. Preferred: the Codex CLI in a
  `read-only` sandbox with the brief on stdin and the report written to a file. Fallback: the Codex chat
  with "Ask for approval".
- **The brief contains:**
  - the tag and commit, and the diff range since the last review
  - the reviewer's **previous report, in full**, so every earlier finding gets a status
  - the areas that changed
  - the items deliberately deferred, so they aren't re-raised unless they've become more urgent
- **Verify before fixing:** check every finding against the code before fixing it; a confident finding can
  still be wrong. Say which findings were real, which were overstated, and which are deferred.
- **Keep the record:** save the briefs and reports outside the repository (they're working notes), and
  record the deferred list for the next round.

## 7. Privacy and publishing

- **Before every push, scan the staged changes for:**
  - API keys and tokens
  - LAN addresses
  - personal paths, names and e-mail addresses
  - real media titles
- **Screenshots and examples** use invented demo data only.
- **Commits** use the project's no-reply identity.
- **Secrets** never go in files, logs, issues or chat.

## 8. What FrameMedic defends against

**In scope:**
- **Its own mistakes:** wrong verdicts, bugs, crashes and interruptions at any point.
- **Everyday events:**
  - drives and shares going offline
  - files locked or in use
  - Sonarr/Radarr, Plex or the network failing or answering late
  - downloads and imports landing while it works
- **A user's ordinary use:** settings changes, restores, imports, upgrades and downgrades.
- **Malicious or broken input from outside:** media files, service answers, update downloads.

**Out of scope:**
- **Deliberate tampering with FrameMedic's own data folder** (settings, database, state files) by someone
  or something that can already write to the user's profile. That access can already do anything
  FrameMedic could.
- **Hand-crafted files made to match FrameMedic's private formats exactly,** for example a user's own file
  that copies a quarantine note's exact layout.
- **Sharing FrameMedic's data folder with other files** (by pointing `FRAMEMEDIC_HOME` at a folder used for
  other things). The data folder is FrameMedic's: it creates, cleans up and uninstalls its own named files
  there.

## 9. Known limits (accepted for now)

These were weighed and accepted. Reviews don't re-raise them unless something makes them more likely; they
stay on the list until fixed.

- **Deletion by path.** A file is deleted by its path right after its identity was checked. Closing the
  moment in between needs Windows handle-based deletion.
- **Sampled fingerprint.** A replacement's identity is a fingerprint of its size and first and last
  megabyte, not a full hash; reading 40–70 GB per deletion isn't practical. Anything that would *delete*
  based on a guess (for example, rollback of a cut-off move) keeps both copies instead.
- **Rare Sonarr/Radarr and history cases:**
  - one two-episode file replaced by two single-episode files
  - a manually imported file reusing an old download's path, when blocklisting on a second try
- **Run-time edge cases:**
  - a foreign file named exactly like FrameMedic's numbered temporary copy
  - the time limit of the second CPU decode not covering a stalled share
- **Old imports:** databases imported with a pre-release older than 0.2.0-beta.7 may not be fully marked
  as imports (only betas could do that). Imported items can't authorize automatic deletion, and deleting
  them always needs explicit consent. "Replace on next run" marks brought in by those old imports aren't recognized
  either.
- **The safety brake's lock:** if releasing a brake hangs for over a minute (a stalled disk), a scan
  writes its new brake without the lock, and the release checks the brake again right before removing it.
  Only the instant between that check and the removal is open.
- **0.2.0-beta.8 only:** a brake release interrupted in that pre-release can leave the brake renamed aside.
  Check the Dashboard if you ran it.
- **What a check can and can't see** (judging good files corrupt is the bigger risk):
  - Sound errors alone never make a file corrupt, only suspect: a file whose picture decodes cleanly is
    reported, not replaced, even when its sound is damaged.
  - A sound track whose decoder says, while the file is being opened, that this ffmpeg hasn't implemented a
    feature is left out of the checks. The file is then suspect ("wasn't checked; this isn't damage"), never
    clean, so it can't verify a replacement; damage in that track alone isn't seen.
  - What ffmpeg says while opening a file (it decodes the first packets of every stream then) counts once per
    check, not once per sample (if that one jump-free opening fails, every sample counts all it said, as
    before); what a sample meets while jumping into the file still counts with it. Samples
    are placed as before, so damage confined to the first seconds of a file shows only in those few opening
    messages unless a sample lands there.
  - In AVI and MPEG files with one sound track, a jumped sample's "lost its place" sound messages (MPEG
    audio's "Header missing", a failure the decoder gives no reason for) count only as far as a second decode
    of its sound without that jump (from the start of the file; for files over 4 GB from 3 s earlier) reports
    them too. Unless that second decode runs cleanly at least 90% of the way through the sample and reports
    nothing else, nothing is taken off.
  - After a jump, up to two H.264 "mmco: unref short failure" per sample are forgiven.
  - Messages that can't be placed on a stream (no stream listing, an unknown decoder) can make a file
    suspect, never corrupt.
  - One failure is one error: ffmpeg's repeat of a decoder's failure is dropped when it comes right after
    that decoder's own message; with older ffmpeg's wording the repeat names no decoder, so it's paired with
    the message right before it whichever stream that was.
  - A sample decoded again with the start of the file first ("primed") counts only if that decode covered
    the sample (at least half the frames expected, not stopped); otherwise the plain decode stands. When it
    counts: frames are the larger of the two decodes' (even if ffmpeg ended the primed one with an error code),
    errors the larger of the two counts, not their sum, leaving out the plain decode's missing-setup messages
    (and, after one, H.264's "decode_slice_header error" and "no frame!" in that sample).
  - A file whose keyframes are minutes apart takes long to check (every sample decodes from the keyframe
    before it) and ends up suspect if its samples time out.
  - Samples cover part of a file: small damage between them (a few changed bytes, one short burst) can be
    missed, and the GPU decoder reports less than the CPU one does.
- **Setup and tools:**
  - exclusion between the installer, the uninstaller and a starting run
  - falling back to another tool when a configured one disappears
  - raw service error text in logs
- **Process and updates:**
  - stop-request run IDs
  - the manual portable downgrade route
  - identical-GPU deduplication
  - an access check under the scheduled-task account
  - staging the setup wizard's edits until Finish
  - an independently signed update manifest (waits for code signing)

## 10. When unsure

Ask the owner. Prefer doing less, keeping both copies and saying what's uncertain over guessing.
