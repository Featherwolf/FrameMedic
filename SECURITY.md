# Security policy

## Reporting a vulnerability

Please **don't** open a public issue for security problems. Report them privately through GitHub's
[private vulnerability reporting](https://github.com/Featherwolf/FrameMedic/security/advisories/new)
(Security > Report a vulnerability). Include what you found, how to reproduce it, and the
FrameMedic version.

You'll get a reply as soon as possible. Fixes are released as a new version, which FrameMedic's
built-in updater offers to install.

## Supported versions

Only the latest release gets fixes.

## How FrameMedic protects your data

- API keys and the Plex token are stored in Windows Credential Manager. They're sent only to the servers you
  configure, in request headers (SABnzbd's in the address, which its API requires), and never written to
  settings files, logs, messages or reports.
- Updates are downloaded only from this repository's GitHub releases and are checked against the
  published SHA-256 checksum before anything is replaced.
- Files are never deleted directly: bad files are moved to a quarantine folder first.

## Privacy

FrameMedic connects only to:

- the Sonarr, Radarr, Plex, Jellyfin and Emby servers you add under Connections, to read library information
  and see what a media server couldn't play. After FrameMedic moves a file into quarantine or back, it asks
  Plex, Jellyfin and Emby to rescan just that folder (optional, on by default). From Sonarr/Radarr it can also
  read their health checks (when a scan plans replacements), the download queue (once a minute while a
  replacement waits and the window is showing) and what they imported (every 15 minutes by default while
  FrameMedic is open); each is optional. A replacement asks them to delete a broken file's record, blocklist
  its download, monitor (and afterwards unmonitor) the item, and search; restoring a file asks them to rescan
  it. If you turn it on, a scan also sets the tag `framemedic-corrupt` on items with a broken file or a
  replacement under way, and removes it from the rest. Avoiding a release group adds a custom format and its
  quality-profile scores, only after you confirm the exact changes;
- SABnzbd, Bazarr and Tdarr, only if you add them under Connections: SABnzbd's history is read to say whether
  a replaced file's download had to be repaired; Bazarr is asked to search subtitles for a new copy that
  passed its check; Tdarr is read to see which files it's working on and which flow transcoded a broken file;
- ntfy (ntfy.sh, or the server you choose) and Discord (`discord.com`), only if you turn notifications on (Connections >
  Notifications): after a scan, a short message with counts only, never a file or show name;
- GitHub, for updates. The window checks `api.github.com` for new releases when it starts and every
  24 hours while it's open (scheduled scans never check). It downloads one from `github.com` (served
  from `*.githubusercontent.com`) when you choose to install it, or by itself if you turn on automatic
  installs. Both are in Settings > App > Updates.

Links in the app open in your browser only when you click them.

No telemetry, usage data or personal data is collected or sent.
