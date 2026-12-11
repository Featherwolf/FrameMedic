# Code signing policy

Windows releases of FrameMedic are built from this repository by GitHub Actions
(`.github/workflows/release.yml`) whenever a version tag is pushed.

Once the project is approved by the SignPath Foundation, releases will be signed with this notice:
"Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by
[SignPath Foundation](https://signpath.org)". Until then, releases are unsigned.

## Team roles

- **Committers and reviewers:** the repository owner ([@Featherwolf](https://github.com/Featherwolf)).
- **Approvers:** the repository owner. Every signing request is approved by hand.

All team members use multi-factor authentication on GitHub and SignPath.

## What gets signed

Only `FrameMedic.exe` (published as `FrameMedic-Portable.exe`, and also as `FrameMedic.exe` so older
versions' updaters find it) and its installer `FrameMedic-Setup.exe`, built by GitHub-hosted runners from a
tagged commit in this repository. The
build bundles the open-source components listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
No third-party binaries are signed with the project's certificate.

## Privacy

FrameMedic doesn't send any information to other networked systems unless you configure or request
it:

- It connects only to the Sonarr, Radarr and Plex servers you add under Connections, to read
  library information and to request replacements.
- It checks GitHub (`api.github.com` and `github.com`) for new FrameMedic releases, and downloads
  one only when you choose to install it. The check runs at most once a day when the app starts, and
  you can turn it off in Settings > Updates.

No telemetry, usage data or personal data is collected or sent.
