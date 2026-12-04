# subtitle-tidy — Consistent Tracks in the Media Library

Runs on the Docker LXC (CT 103), outside Docker. Release groups label tracks however they like ("BTM LA", "Full Subtitles [Astral]", "Latin American (CC)"), and many files carry dubs nobody here watches. `tidy.py` cleans each movie and episode up:

1. **Subtitle names** become consistent, e.g. `English (SDH)`, `Spanish (Latin America, Forced)` (`mkvpropedit`, in place and lossless)
2. **Foreign-dub audio tracks are removed.** Kept: the title's original language (looked up in Radarr/Sonarr), English, Spanish and untagged tracks. The original-language track becomes the default and moves to the first audio position. When a file has to be rewritten anyway, foreign subtitle tracks go too (same rule)
3. **Radarr/Sonarr are told** which languages are left in a rewritten file, so the "foreign dub" custom format stops matching and no upgrade is triggered

## Safety

- Only files that are no longer seeding (link count 1) and weren't modified in the last hour. Radarr and Sonarr import copies, not hardlinks (see [media stack](../media-stack/README.md#storage-layout)), so new imports qualify right away
- If the original language is unknown, nothing is removed from that file
- Never removes the last audio track; skips a file whose kept audio has neither the original language nor English
- A remux (`mkvmerge`, streams copied untouched) is written as a hidden temp file next to the original and checked (duration, video track, Dolby Vision configuration, expected track list) before it replaces the original. MP4 files are remuxed to MKV only when they need a change
- Every rewritten file is logged to `/var/lib/subtitle-tidy/changed.jsonl`; processed files are remembered (path + size + mtime), so each is handled once
- `--dry-run` shows the plan, `--output-dir DIR` writes results elsewhere and never touches the source

## How It Runs

| Trigger | Files |
|---|---|
| **On import:** Radarr/Sonarr Custom Script `subtitle-tidy-hook.sh` (Connect → On Import, script in each app's `/config/scripts/`) writes the file path into `/data/.subtitle-tidy-queue/` | `subtitle-tidy-queue.path` notices it and starts `subtitle-tidy-queue.service`, which runs `drain-queue.sh` → `tidy.py --file` |
| **Daily 05:30:** `subtitle-tidy.timer` | Whole library (`/data/media/movies`, `/data/media/tv`), catching anything that was still seeding at import |

Both share `/run/subtitle-tidy.lock`, so they never run at the same time. Paths that fail are moved to `/data/.subtitle-tidy-queue/failed/`.

## Install

```bash
cp tidy.py drain-queue.sh /root/docker/subtitle-tidy/
cp subtitle-tidy.service subtitle-tidy.timer subtitle-tidy-queue.path subtitle-tidy-queue.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now subtitle-tidy.timer subtitle-tidy-queue.path
```

Needs `mkvtoolnix` (`mkvmerge`, `mkvpropedit`, `mkvinfo`). API keys are read from the apps' `config.xml` at run time.
