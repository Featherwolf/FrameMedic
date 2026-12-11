# Developing FrameMedic: rules of the road

These are the rules every change to FrameMedic follows, whoever makes it: a person, Claude or Codex. They
keep the project safe, focused and releasable. When a rule and a request conflict, stop and ask the owner.

> [!IMPORTANT]
> **These rules are binding, with no exceptions** unless the owner explicitly authorises one, for a specific
> change. Every session and every piece of work checks itself against them before it commits, releases or
> reports that it's done (section 14). An authorised exception is recorded in the commit message.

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
  - Problems, warnings and tips appear as dashboard notices. The sidebar holds only glanceable status
    bubbles (section 13).
  - Explanations go behind (i) hints. Text stays short.
  - Tables get dividers, resizable columns, tick boxes where you act on rows, and Select all.
  - Number and choice fields ignore the scroll wheel until clicked.
  - One window per job; anything that runs in the background is never started twice.
- **Never weaken a safety rule (section 3) to make something work.** Ask the owner instead.
- **Documentation:** keep everything users see about the project current with every change (section 12).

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

## 11. Version control

- **`main` is always releasable.** Every commit on it builds and passes the tests.
- **Branches:**
  - Work that takes more than one commit happens on a topic branch, merged when it's done and checked.
  - Work running in parallel (several sessions or people) uses a separate git worktree and branch for each
    stream. Never switch branches, stash, reset or commit in someone else's checkout.
- **Commits:**
  - small and on one topic
  - a summary line under about 72 characters, saying what changed, then a body saying why
  - only the files you meant to change (`git status` and `git diff --cached` before every commit)
  - AI-assisted commits carry the co-author trailer
- **History:**
  - Never force-push `main`, and never rewrite history that's been pushed.
  - Tags are annotated (`vX.Y.Z`, `vX.Y.Z-beta.N`) and never moved or deleted once pushed. Old releases may
    be hidden as drafts; their tags stay.
  - Rebase your own unpushed branch onto `main` before merging. Resolve conflicts by reading both sides,
    never by taking one side blindly.
- **Never committed:** secrets, personal data, build output (`dist/`, `build/`), caches, virtual
  environments, review notes or scratch files. `.gitignore` covers the usual ones; check anything new.
- **Releases come only from tags** built by GitHub Actions (section 5). A tag is pushed only after the
  tests pass locally, and the build must pass before the release is used.

## 12. Keeping the project's public face current

Anything that changes what users see must update, in the same change or at the latest before its release:

- **`CHANGELOG.md`:** every user-visible change, in plain words. It also feeds *What's new* in the app and
  the GitHub release notes.
- **`README.md` and `docs/GUIDE.md`:** features, comparisons, requirements, FAQ, the command line and
  settings.
- **Screenshots** (`docs/screenshots/`): regenerate them in light and dark from demo data
  (`tools/demo_data.py`, `tools/screenshots.py`) whenever the UI they show changes. Never use real data.
- **The GitHub repository description and topics** (`gh repo edit`) when the pitch or the feature set
  changes. The social preview image when the branding changes.
- **In-app text:** info hints, notices, setup wizard text and About.

Before a final release, check every item above against the release. A stale screenshot or an outdated
claim is a bug.

## 13. Style

**Interface:**
- **Theme:** the teal accent and the light and dark palettes in `gui/theme.py`. Fusion style. Every screen
  works in both themes.
- **Status colours:** green is fine, yellow needs a look, red is a problem, grey is not checked yet.
  Colour is never the only signal: text, an icon or a tooltip says it too.
- **Forms:** labels in one column, controls in the next, then an (i) hint. Section titles sit inside
  their cards. Checkboxes and radio buttons are the same size and line up.
- **Sidebar:** the pages, then glanceable status bubbles. From 0.3.0 a group collapses to one bubble per
  item, and a caret opens the full list with names.
- **Dashboard notices:** problems, warnings and tips, most serious first, at most three at a time. Tips can
  be dismissed.
- **Tables:** dividers, resizable columns, tick boxes and Select all where you act on rows.
- **Fields** ignore the scroll wheel until clicked.
- **Confirmations** name the action and the files, and say whether it can be undone.
- **One window per job.** A background job is never started twice.

**Writing** (the UI, docs, changelog, release notes, issues):
- Plain, short sentences. Say what happened and what to do next.
- Talk to the user as "you". No jargon without a short explanation.
- Hints and notices: one or two sentences. Details go behind an (i) hint or in the user guide.
- Prose spelling leans British (colour, behaviour); match the text you're editing.

**Docs and README:**
- Easy to scan: short sections, tables, cards, collapsible FAQ.
- No walls of text. Reference detail goes in `docs/GUIDE.md`.
- Claims about other tools stay general and verifiable.

**Code:**
- Follow the patterns already in the codebase. Python 3.11+, type hints, docstrings that explain why.
- Plain standard-library solutions over new dependencies. A new dependency needs the owner's OK, a
  permissive license and an entry in `THIRD_PARTY_NOTICES.md`.
- No code copied from other projects.

## 14. Checking against these rules (no exceptions)

Every session and every contributor, human or AI, does this every time:

1. **Before starting:** read this document. Read it again if it changed since your last read.
2. **Before every commit:**
   - the tests pass
   - the privacy scan is clean (section 7)
   - the change keeps every safety rule (section 3)
   - it follows the making-a-change, version-control, public-face and style rules (sections 4, 11, 12, 13)
3. **Before every release:** the release steps (section 5), the review (section 6), and everything in
   section 12 is current.
4. **In every report** (a commit body for a notable change, a hand-over note, a session's final message):
   say which checks were done, and anything that couldn't be checked.
5. **Adversarial review briefs** ask the reviewer to check for rule violations too.
6. **Exceptions:** only the owner can authorise one, explicitly, for a specific change. Record it in the
   commit message as *Exception authorised by the owner: …*. A request that doesn't say so isn't an
   exception: stop and ask.
7. **A violation found later** is fixed first, before other work on that area continues.

