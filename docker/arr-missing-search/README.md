# arr-missing-search — Nightly Search for Missing Items

Runs on the Docker LXC (CT 103), outside Docker. Radarr and Sonarr only read indexer RSS feeds; they **never repeat a search** for something that wasn't found when it was added (or when the VPN or indexers were down at the time). `search.py` searches a few missing items each night, one at a time.

| Setting | Value |
|---|---|
| Schedule | Daily 03:30 (+ up to 15 min random delay), no catch-up after boot |
| Per night | 3 movies + 3 episodes, 60 s apart; never-searched items first, then the oldest searches |
| Cooldown | 3 days before the same item is searched again |
| Skipped | Items already in the queue (including stalled downloads), unreleased movies, episodes aired less than 24 h ago |

The script only starts searches; Radarr/Sonarr grab acceptable matches as usual. It never removes, blocklists or changes a download.

## Safety Checks

The run stops for the night if any of these fail:

- Gluetun isn't healthy (the apps share its network)
- Fewer than 2 of the general public indexers are available in Prowlarr
- `/data` has under 500 GB free (also catches an unmounted share)
- 30 or more downloads are queued across both apps
- A search reports **0 active indexers**, i.e. Prowlarr's indexers dropped out mid-run

State (when each item was last searched) is kept in `/var/lib/arr-missing-search/state.json`. Without `--run` the script is a dry run that only lists what it would search.

## Install

```bash
cp search.py /root/docker/arr-missing-search/
cp arr-missing-search.service arr-missing-search.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now arr-missing-search.timer
python3 /root/docker/arr-missing-search/search.py   # dry run
```

After a VPN outage, check the logs (`journalctl -u arr-missing-search`) for `0 active indexers`; those items are retried on the next run.
