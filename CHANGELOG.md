# Changelog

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
