#!/usr/bin/env python3
"""Search for a few missing Radarr/Sonarr items per night, one at a time.

Radarr and Sonarr only read RSS feeds on a schedule; they never repeat a search.
Default is a dry run (GET requests only, no state written). --run searches, and
the apps then download acceptable matches automatically. This script never
removes, blocklists or changes a download. Anything already queued (including
stalled downloads) is skipped.

Exit codes: 0 = OK or nothing to do, 1 = a safety check or a search failed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

PER_APP = 3               # searches per app per night
COOLDOWN_DAYS = 3         # wait before searching the same item again
PAUSE_SECONDS = 60        # between searches, to go easy on the indexers
SEARCH_TIMEOUT = 180
MIN_AIRED_HOURS = 24      # leave brand-new episodes to RSS
MAX_QUEUE = 30            # unique downloads, both apps together
MIN_FREE_GB = 500         # on /data; an unmounted /data also fails this
GENERAL_INDEXERS = {"1337x", "Knaben", "The Pirate Bay"}
MIN_GENERAL = 2           # how many of those Prowlarr must have available

CONFIG = Path("/mnt/truenas/Config")
STATE = Path("/var/lib/arr-missing-search/state.json")
ACTIVE_RE = re.compile(r"Searching indexers for .*?(\d+) active indexers")


class Stop(Exception):
    """A safety check failed: do no more searches tonight."""


def now():
    return datetime.now(timezone.utc)


def parse_time(value):
    # Drop fractions: the apps send a varying number of digits.
    value = re.sub(r"\.\d+", "", value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def gluetun_ip():
    # The apps share Gluetun's network, and its IP can change when recreated.
    out = subprocess.run(["docker", "inspect", "gluetun"], capture_output=True,
                         text=True, check=True, timeout=30).stdout
    info = json.loads(out)[0]
    health = info["State"].get("Health", {}).get("Status")
    if health != "healthy":
        raise Stop(f"Gluetun is not healthy ({health})")
    for net in info["NetworkSettings"]["Networks"].values():
        if net.get("IPAddress"):
            return net["IPAddress"]
    raise Stop("Gluetun has no IP address")


class Api:
    def __init__(self, name, ip, port, version):
        self.name = name
        self.base = f"http://{ip}:{port}/api/{version}/"
        xml = (CONFIG / name / "config.xml").read_text()
        self.key = re.search(r"<ApiKey>(.*?)</ApiKey>", xml).group(1)

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers={
            "X-Api-Key": self.key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)

    def records(self, path):
        page = self.call(path + ("&" if "?" in path else "?") + "page=1&pageSize=1000")
        if page["totalRecords"] > len(page["records"]):
            raise Stop(f"{self.name}: {path} has over 1000 records")
        return page["records"]


def check_prowlarr(prowlarr):
    blocked = {s["indexerId"] for s in prowlarr.call("indexerstatus")
               if s.get("disabledTill") and parse_time(s["disabledTill"]) > now()}
    usable = {i["name"] for i in prowlarr.call("indexer")
              if i["enable"] and i["id"] not in blocked}
    general = usable & GENERAL_INDEXERS
    print(f"Prowlarr: general indexers available: {', '.join(sorted(general)) or 'none'}")
    if len(general) < MIN_GENERAL:
        raise Stop(f"only {len(general)} general indexers available, need {MIN_GENERAL}")


def check_disk():
    fs = os.statvfs("/data")
    free = fs.f_bavail * fs.f_frsize / 1e9
    if free < MIN_FREE_GB:
        raise Stop(f"/data has {free:.0f} GB free, need {MIN_FREE_GB} (is it mounted?)")


def check_queue(apps):
    ids = {r.get("downloadId") or f"{a.name}:{r['id']}"
           for a in apps for r in a.records("queue")}
    if len(ids) >= MAX_QUEUE:
        raise Stop(f"{len(ids)} downloads in the queue, limit is {MAX_QUEUE}")
    return len(ids)


def missing(app):
    """Yield (id, label) for released, monitored, missing items not in the queue."""
    id_field = "movieId" if app.name == "radarr" else "episodeId"
    queued = {r.get(id_field) for r in app.records("queue")}
    path = "wanted/missing?monitored=true"
    if app.name == "sonarr":
        path += "&includeSeries=true"
    for item in app.records(path):
        if item["id"] in queued or item.get("hasFile") or not item["monitored"]:
            continue
        if app.name == "radarr":
            if item.get("isAvailable"):
                yield item["id"], f"{item['title']} ({item['year']})"
        else:
            aired = item.get("airDateUtc")
            if aired and parse_time(aired) < now() - timedelta(hours=MIN_AIRED_HOURS):
                yield item["id"], (f"{item['series']['title']} "
                                   f"S{item['seasonNumber']:02}E{item['episodeNumber']:02}")


def pick(app, state):
    """Never-searched items first, then the ones searched longest ago."""
    cutoff = now() - timedelta(days=COOLDOWN_DAYS)
    due = []
    for item_id, label in missing(app):
        last = state.get(f"{app.name}:{item_id}")
        if last is None or parse_time(last) < cutoff:
            due.append((last or "", item_id, label))
    due.sort()
    return [(item_id, label) for _, item_id, label in due]


def active_indexers(app, since):
    """Highest indexer count the app logged for a search since `since`, or None."""
    logs = app.call("log?page=1&pageSize=200&sortKey=time&sortDirection=descending")
    counts = [int(m.group(1)) for r in logs["records"]
              if parse_time(r["time"]) >= since
              and (m := ACTIVE_RE.search(r.get("message") or ""))]
    return max(counts, default=None)


def search(app, item_id):
    """Run one search. Returns (ok, text); raises Stop if it had no indexers."""
    # One item per command: Sonarr can turn several episodes into a season search.
    if app.name == "radarr":
        body = {"name": "MoviesSearch", "movieIds": [item_id]}
    else:
        body = {"name": "EpisodeSearch", "episodeIds": [item_id]}
    since = now().replace(microsecond=0)
    cmd = app.call("command", body)
    deadline = time.monotonic() + SEARCH_TIMEOUT
    while cmd["status"] in ("queued", "started") and time.monotonic() < deadline:
        time.sleep(5)
        cmd = app.call(f"command/{cmd['id']}")
    count = active_indexers(app, since)
    if count == 0:
        raise Stop(f"{app.name} searched with 0 active indexers; will retry next run")
    text = f"{cmd['status']}, {cmd.get('message')}, active indexers: {count}"
    return cmd["status"] == "completed" and count is not None, text


def save(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(STATE)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="store_true",
                        help="really search (matches download automatically)")
    args = parser.parse_args()
    print("RUN" if args.run else "DRY RUN: nothing will be searched")

    ip = gluetun_ip()
    prowlarr = Api("prowlarr", ip, 9696, "v1")
    apps = [Api("radarr", ip, 7878, "v3"), Api("sonarr", ip, 8989, "v3")]
    check_disk()
    print(f"Queue: {check_queue(apps)} downloads (limit {MAX_QUEUE})")
    check_prowlarr(prowlarr)

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    problems = 0
    first = True
    for app in apps:
        due = pick(app, state)
        print(f"{app.name}: {len(due)} due, up to {PER_APP} tonight")
        for item_id, label in due[:PER_APP]:
            if not args.run:
                print(f"  would search: {label}")
                continue
            if not first:
                time.sleep(PAUSE_SECONDS)
            first = False
            # An earlier grab (such as a season pack) may already cover this one.
            if item_id not in dict(missing(app)):
                print(f"  skipped, no longer missing or now queued: {label}")
                continue
            check_queue(apps)
            check_prowlarr(prowlarr)
            ok, text = search(app, item_id)
            print(f"  {label}: {text}", flush=True)
            problems += not ok
            # Also saved on failure, so one bad title can't block the others.
            state[f"{app.name}:{item_id}"] = now().isoformat(timespec="seconds")
            save(state)
    return 1 if problems else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stop as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        sys.exit(1)
