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

- API keys and the Plex token are stored in Windows Credential Manager. They're sent only in
  request headers to the servers you configure, and never written to settings files, logs or reports.
- Updates are downloaded only from this repository's GitHub releases and are checked against the
  published SHA-256 checksum before anything is replaced.
- Files are never deleted directly: bad files are moved to a quarantine folder first.

## Privacy

FrameMedic doesn't send any information to other networked systems unless you configure or request
it:

- It connects only to the Sonarr, Radarr and Plex servers you add under Connections, to read
  library information and to request replacements.
- It checks GitHub (`api.github.com` and `github.com`) for new FrameMedic releases, and downloads
  one only when you choose to install it. The check runs at most once a day when the app starts, and
  you can turn it off in Settings > Updates.

No telemetry, usage data or personal data is collected or sent.
