# Changelog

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
