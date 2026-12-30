# Media Stack

## Overview

The media stack consists of the ARR suite for automated media management, qBittorrent for downloads, and Jellyfin for media streaming. All download-related traffic is routed through a Gluetun VPN container to enforce network isolation and prevent traffic leaks.

## Components

| Service      | Purpose                         | Port | Network |
|--------------|---------------------------------|------|---------|
| Gluetun      | VPN container (NordVPN, OpenVPN) | -    | traefik-net |
| Radarr       | Movie management                | 7878 | via Gluetun |
| Sonarr       | TV show management              | 8989 | via Gluetun |
| Lidarr       | Music management                | 8686 | via Gluetun |
| Chaptarr     | Ebook + audiobook management (beta) | 8789 | via Gluetun |
| Prowlarr     | Indexer management              | 9696 | via Gluetun |
| Bazarr       | Subtitle management             | 6767 | via Gluetun |
| Byparr       | Cloudflare challenge solver for Prowlarr (FlareSolverr API) | 8191 | via Gluetun |
| qBittorrent  | Torrent client                  | 8080 | via Gluetun |
| Jellyfin     | Media server                    | 8096 | traefik-net (no VPN) |
| Trailarr     | Downloads trailers for Radarr/Sonarr titles | 7889 | traefik-net (no VPN) |
| Calibre-Web-Automated | Ebook library + reader, converts imports to PDF | 8083 | traefik-net (no VPN) |
| Seerr        | Media requests (Jellyfin login) → Radarr/Sonarr | 5055 | traefik-net (no VPN) |

## Network Architecture

- All ARR services, Byparr and qBittorrent share Gluetun's network namespace (`network_mode: service:gluetun`)
- Their web UIs are published through Traefik labels on the Gluetun container
- Jellyfin remains on the local network to provide fast, reliable streaming to household devices
- Trailarr also stays off the VPN (YouTube blocks most VPN exit IPs) and reaches Radarr/Sonarr at `http://gluetun:7878` / `http://gluetun:8989`; Seerr does the same and talks to Jellyfin at `http://jellyfin:8096`
- Gluetun kill switch prevents any outbound traffic if the VPN tunnel disconnects
- VPN apps only start once Gluetun reports healthy (`depends_on: condition: service_healthy`)

## Storage Layout

Media and downloads live on **one** TrueNAS dataset (`datastore/data`, 1M recordsize), so imports never cross a filesystem. Lidarr and Chaptarr import as instant hardlinks. Radarr and Sonarr have hardlinks **turned off** (since November 2026) and import a separate copy, so library files can be edited in place, e.g. to rename subtitle tracks, without touching the data qBittorrent is still seeding. That costs double space until a torrent stops seeding and is removed:

```
/data
├── torrents/          # qBittorrent downloads, one folder per category
│   ├── movies/        #   category radarr
│   ├── tv/            #   category tv-sonarr
│   ├── music/         #   category lidarr
│   └── books/         #   for Chaptarr
└── media/             # Libraries the *arr apps import into
    ├── movies/
    ├── tv/
    ├── music/
    └── books/
        ├── ebooks/      # Chaptarr library (originals)
        ├── audiobooks/
        ├── cwa-ingest/  # hand-off to CWA, emptied after each import
        └── calibre/     # Calibre library (metadata.db + PDFs), read via calibre.lab
```

| Container | Mount |
|---|---|
| Radarr, Sonarr, Lidarr, Chaptarr, Bazarr, qBittorrent | `/data:/data` (same path everywhere, so imports stay on one filesystem) |
| Jellyfin | `/data/media:/data/media:ro` (read-only) |
| Trailarr | `/data/media:/data/media` (read-write: saves `<Title>-trailer.mkv` next to each movie/show, which Jellyfin picks up as a local trailer) |
| All apps | `/config` on the LXC's local disk (SQLite databases are kept off NFS) |

The dataset reaches the containers in two steps: TrueNAS exports it over NFS **to the Proxmox host only**, and the host bind-mounts it into LXC 103 (`mp0: /mnt/pve/truenas-data,mp=/data`). Files are written as a single non-root NAS user (`mapall`), and a guard on the empty mount point prevents writes to local disk if the NFS share is down.

## Quality Profiles

Radarr and Sonarr both have a **Best Available** profile, the default for Seerr requests. The goal is 4K HDR without huge files:

- **Allowed:** HDTV, WEB and Bluray at 1080p and 2160p. Remux, BR-DISK and Raw-HD are disallowed in every profile.
- **Size cap** for Bluray-2160p: 250 MB/min in Radarr, 200 MB/min in Sonarr.
- **Upgrades** until Bluray-2160p **and** a custom format score of 100 (`minFormatScore` 0).

| Custom format | Matches | Score (all profiles) |
|---|---|---|
| HDR | HDR / DV in the release title | +100 (Best Available upgrades until it has it) |
| DV + HDR10+ | Both Dolby Vision and HDR10+ | 0 (kept for reference: Jellyfin won't fall back to HDR10 on these, so they transcode on the TV) |
| Dub only (no Japanese) | English dub tag, not Dual/Multi audio | -1000 (rejected: anime should keep Japanese audio) |
| French | VF / VOSTFR / FRENCH / TRUEFRENCH ... | -1000 (rejected) |

Gotcha: the *arr "Add" dialog has no server-side default profile. It remembers the last one used per browser and otherwise falls back to the first one ("Any", which never upgrades), so check the profile when adding manually.

Lidarr's **Best Available** accepts High Quality Lossy (MP3 V0/320, AAC-320, ...) and Lossless, upgrading until Lossless; it is the music root folder's default.

## Subtitles (Bazarr)

Language profile **English+Spanish** (en, es, es-419) is the default for movies and series. Sources need no accounts: embedded subtitles (already inside the file), Gestdown (TV), YIFY Subtitles (movies), Subtitulamos.tv and Subtis (Spanish). Podnapisi is gone from current Bazarr and TVsubtitles is forced off. OpenSubtitles.com is the best single source but needs a free account.

Latin American Spanish files must be named `.es-419` (Jellyfin doesn't recognise `.es-MX`). Since Bazarr 1.6.3 this is a built-in option: `use_m49_language_tag: true` under `general:` in Bazarr's `config.yaml` (edit it with Bazarr stopped). It replaces the startup patch used before; going back to 1.6.2 or older needs that patch from the git history.

## Helper Jobs

Two scripts run on the LXC next to the stack (systemd, not Docker):

- [subtitle-tidy](../subtitle-tidy/README.md): consistent subtitle names, foreign-dub audio removed, on import and daily
- [arr-missing-search](../arr-missing-search/README.md): searches a few missing movies/episodes every night, because Radarr and Sonarr never retry a search on their own

## Seeding (qBittorrent)

| Setting | Value |
|---|---|
| Share limit | Ratio 1.0 **or** 7 days of seeding (10080 min), whichever comes first, then the torrent is **stopped** |
| Queue | 45 active downloads, 140 active uploads, 150 active torrents; slow torrents don't count toward the limits |
| Peers | Announce to all trackers; trackers from [ngosang/trackerslist `trackers_best.txt`](https://github.com/ngosang/trackerslist) are added to every new torrent (2026-12-29) |
| Upload slots | 100 global, 10 per torrent (were 20 / 4; uploading back gets peers to unchoke us) |
| WebUI | "Bypass authentication for clients on localhost" is on (2026-12-29), so scripts in Gluetun's namespace can use the API without the password (e.g. `docker exec prowlarr curl http://localhost:8080/api/v2/...`). Traefik/LAN access still needs the password |
| Excluded file names | Executables, scripts, shortcuts, installers and disk images (`*.exe`, `*.scr`, `*.lnk`, `*.bat`, `*.ps1`, `*.msi`, `*.iso`, ...) are never downloaded |

Radarr and Sonarr have "Remove completed downloads" on, so they delete a torrent once qBittorrent has stopped it; the imported library file stays. The 7-day limit only counts time spent actively seeding, which is why the queue limits are generous: with the original 3 active uploads, queued torrents never aged out.

NordVPN offers no port forwarding, so public swarms are slower than on an open connection. Trackers often report several seeders while qBittorrent can connect to only one or none of them: when both sides are firewalled they can't reach each other. That, not a speed limit, is why older or less popular torrents stall (checked 2026-12-29: no global, alternative or per-torrent limits active, while the VPN itself downloads at ~19 MB/s). A provider with port forwarding in Gluetun (ProtonVPN, PIA, Perfect Privacy, PrivateVPN) would fix it.

## Indexers (Prowlarr, public only)

| Indexer | Use | Priority | Notes |
|---|---|---|---|
| SubsPlease | Anime | 10 | |
| Nyaa.si | Anime | 15 | |
| Anime Tosho | Anime | 20 | Aggregates Nyaa, Tokyo Toshokan and others |
| Knaben | General incl. music | 25 | Meta-search over many trackers |
| The Pirate Bay | General | 25 | Via the apibay API |
| 1337x | General | 25 | Needs Byparr (tag `flaresolverr`); broken 2026-12-21 to 12-29 while FlareSolverr failed the Cloudflare challenge |
| EZTV | TV | 25 | Byparr (tag `flaresolverr`) |
| LimeTorrents | General incl. ebooks | 25 | Added 2026-12-29 (had a book nothing else did). Apps' blank-search test fails (keywordless results are category 8000 only), so it is hand-added in Radarr and Chaptarr, see below |
| Internet Archive | Public-domain content | 25 | |

Left out on purpose: YTS (heavily compressed encodes and no custom formats to filter them), Torrent Downloads / Uindex (mostly duplicates of Knaben, more fakes). LimeTorrents was in this list until 2026-12-29, when it turned out to carry releases Knaben doesn't index. Prowlarr syncs everything to Radarr, Sonarr and Lidarr (full sync); a lower priority number wins ties.

Chaptarr is connected as a **Readarr** application (full sync, categories 3030 Audiobook, 7020 EBook, 7030 Comics and 7050 Other), which limits it to 1337x, Knaben, The Pirate Bay and LimeTorrents. 7030 and 7050 are there for manga (Knaben files most of it under 7050). Nyaa.si isn't used for manga: its Prowlarr entry is limited to English-translated anime, and Chaptarr's built-in Nyaa indexer can't search. Chaptarr can't import CBZ/CBR yet ([#324](https://github.com/Chaptarr/chaptarr/issues/324)), only EPUB, MOBI, AZW3 and PDF, so most manga releases won't import. Chaptarr 0.9.1000 rejects The Pirate Bay because its check uses a blank search, which returns nothing in those categories ([#131](https://github.com/Chaptarr/chaptarr/issues/131)); keyword searches work. Workaround: `POST /api/v1/indexer` with all three `enable*` flags off, then `PUT /api/v1/indexer/{id}?forceSave=true` with them on, using the name `The Pirate Bay (Prowlarr)` and Prowlarr's URL for that indexer, so Prowlarr adopts it on the next sync. Repeat this if it is ever deleted. LimeTorrents needs the same workaround, in Chaptarr (`LimeTorrents (Prowlarr)`, `http://localhost:9696/9/`) and also in Radarr (categories `[2000]`), whose test fails the same way; Sonarr's test passes and syncs normally. Changing its settings or the app's sync categories runs the same check again, which can pause the indexer for a minute even though Prowlarr's forced save then succeeds.

Both Chaptarr root folders default to monitoring nothing (existing and new books), so adding an author doesn't download their whole catalog. Pick books one by one.

Both Chaptarr metadata profiles allow `eng,spa,unknown`: English and Spanish editions, and releases that name another language in their title are rejected. Releases with no language in the title still pass, so check manga by hand (Interactive Search).

## Ebooks (Chaptarr → Calibre)

Text ebooks are the main use; audiobooks are rarely wanted, so the Ebooks root folder monitors new books by default and the Audiobooks one doesn't. The E-Book quality profile prefers **PDF**, then AZW3, EPUB, MOBI (no upgrades).

1. Chaptarr imports into `/data/media/books/ebooks` (hardlink from `/data/torrents/books`).
2. Its Connect entry **Calibre (CWA)** (Custom Script, on import + upgrade) runs [`to-cwa.sh`](../chaptarr/to-cwa.sh) (live copy: Chaptarr's `/config/scripts/`), which hardlinks each ebook into `/data/media/books/cwa-ingest`.
3. Calibre-Web-Automated converts it to **PDF** (target format in CWA settings), adds it to the Calibre library and deletes its ingest copy. "Keep originals" backups are off, because Chaptarr keeps the original and they would fill the container's local disk.

Chaptarr passes the script's environment with **lowercase** names (`chaptarr_eventtype`, `chaptarr_addedbookpaths`, `chaptarr_book_id`), not the `Chaptarr_EventType` spelling its code uses (.NET `StringDictionary` lowercases keys). The script accepts both and logs every call to Chaptarr's `/config/logs/to-cwa.log`.

**Books only sold as part of a collection:** Chaptarr searches with its own title for the entry, so a series collection named differently is never found. Grab the collection in Prowlarr (it sends to qBittorrent under category `prowlarr`), then use Chaptarr's Manual Import with mode **Copy** (hardlinks, keeps seeding) and map each EPUB to its book. Check the matches: in the Hyperion Cantos collection, Rise of Endymion was matched to Endymion.

`NETWORK_SHARE_MODE=true` because the library is on NFS (polling instead of inotify, no WAL, no chown). This script is a workaround: Chaptarr (still in 0.9.1001) copies imports into a "Calibre library" root folder without going through Calibre ([#205](https://github.com/Chaptarr/chaptarr/issues/205), fix in [#314](https://github.com/Chaptarr/chaptarr/pull/314)); switch to that once released. Until then CWA doesn't hear about deletes or replacements in Chaptarr; remove those books in CWA by hand.

## Moonfin (Jellyfin client + Moonbase plugin)

[Moonfin](https://github.com/Moonfin-Client) is a Jellyfin client (Roku, Xbox, Android TV, desktop, web) with Seerr built in. Its server plugin, **Moonbase**, runs inside Jellyfin:

- Plugin repository `https://raw.githubusercontent.com/Moonfin-Client/Plugin/refs/heads/master/manifest.json` (named "Moonbase" in Dashboard > Plugins > Repositories). Its manifest says targetAbi 10.10; it runs on Jellyfin 12.x.
- Serves the Moonfin web app at `https://media.<domain>/Moonfin/Web/` and the theme editor at `/Moonfin/Web/theme/`. Traefik already forwards all of `media.` to Jellyfin, so no extra routes are needed.
- Seerr: Integrations tab, Seerr URL `http://seerr:5055` (same traefik-net). Users sign in to Seerr from the app with their Jellyfin account (they must be imported in Seerr). On first sign-in the plugin registers a webhook in Seerr pointing at `https://media.<domain>/Moonfin/Seerr/Webhook`.
- Adds nightly tasks between 03:00 and 05:00 (Smart Search Index ships disabled) and a "Moonfin Recommends" similar-items provider ahead of the stock ones, so "More like this" changes in every client.
- Ignorable log warnings: "File Transformation plugin not found" (only needed for a Moonfin button in the stock web header) and "IMDb GraphQL returned status code 403" (IMDb list rows only).

## Hardware Transcoding

The Proxmox host's Intel iGPU render node is passed into LXC 103 and then into Jellyfin (`/dev/dri`). Jellyfin uses Intel Quick Sync (QSV) for decode and HEVC encode with VPP tone mapping; an HEVC transcode uses ~20% of one CPU core.

## Lessons Learned

- **Stale VPN server list.** Gluetun's bundled NordVPN server list was over a year old and the tunnel never came up. Fix: persist `/gluetun`, run the updater once, and set `UPDATER_PERIOD=24h`.
- **Start-order race.** See [systemd/README.md](../systemd/README.md).
- **Jellyfin migration crash.** An upgrade left Jellyfin crash-looping on a database migration; the fix was a fresh config. This is one reason images are now pinned and updated deliberately.

## Screenshots

### Portainer Media Stack Overview

![Portainer Dashboard](screenshots/portainer_dashboard.png)

*Portainer dashboard showing the running media stack containers, including Gluetun, ARR services, and Jellyfin.*

### Jellyfin Dashboard

![Jellyfin Dashboard](screenshots/jellyfin_dashboard.png)

*Jellyfin web interface displaying the media libraries, used for local media streaming.*

## Disclaimer

This repository and its documentation are provided **for educational and infrastructure demonstration purposes only**.

- No guidance is provided on acquiring copyrighted material
- The author does **not** condone or support piracy
- All media management and streaming tools shown here are intended for use with **legally obtained content only**

Users are responsible for ensuring compliance with all applicable laws and service terms in their jurisdiction.
