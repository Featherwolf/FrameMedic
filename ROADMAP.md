# FrameMedic roadmap

What's being worked on and what's planned. There are no dates, and plans can change.
Ideas and votes are welcome in [Issues](https://github.com/Featherwolf/FrameMedic/issues).

**Status:** ✅ released · 🧪 in beta · 🔜 planned · 💡 being explored

## Now

| | What | |
|:---:|---|---|
| ✅ | **0.4.0** | Sonarr/Radarr health and download progress, new downloads checked soon after import, renamed files keep their results, tags and release groups, Plex/Jellyfin/Emby folder rescans, SABnzbd, Bazarr and Tdarr, ntfy/Discord notifications |
| 🧪 | **0.4.1** | Each kind of scan does only the work it needs, re-checks spread evenly over the nights, changed and copied-in files checked first, optional re-check of moved files |

## Next

### 🔜 Linux and Docker

Run FrameMedic on the same box as your media server.

- A headless version with a web interface, for Linux and a Docker image
- The same checks, safety brakes and Sonarr/Radarr replacements as on Windows
- Scheduled scans inside the container, with keys kept in the container's own secret store

### 🔜 Audio checking

Music libraries get the same care as video.

- Damage inside the audio, cut-off files and zero-filled holes in FLAC, MP3, AAC, Opus and more
- FLAC's built-in checksum verified, where the file has one
- Audiobooks too (M4B and MP3), for Audiobookshelf and similar libraries
- 💡 Replacement through Lidarr, the same safe way as Sonarr/Radarr

### 🔜 Photo checking

For photo libraries and backups.

- Images that won't open or are cut off (JPEG, PNG, HEIC, WebP and common RAW formats)
- Grey or half-loaded pictures from incomplete copies
- Checksums against bitrot, as for video

### 🔜 Finding duplicates

- Exact duplicates found from the checksums FrameMedic already keeps
- 💡 The same episode or movie in more than one copy or quality
- You choose what to keep. Duplicates are never deleted automatically: they're quarantined first, like
  everything else FrameMedic removes

## Later

### 💡 Wrong-language audio

- Files whose audio isn't in the language you want, such as a dubbed release grabbed instead of the original
- Tracks labelled with the wrong language, found from a short sample of the audio instead of the label
- Replacement through Sonarr/Radarr, the same safe way as broken files

### 💡 Subtitle checking

- Subtitle files that are empty, broken or badly out of sync
- Subtitles in the wrong language
- A new search through Bazarr when one is found

### 💡 Audio/video sync drift

- Files where the sound slowly drifts away from the picture, which players don't report

### 💡 Fake quality

- Files labelled 1080p or 4K that are really upscaled from a lower resolution

Something missing? [Suggest it](https://github.com/Featherwolf/FrameMedic/issues).
