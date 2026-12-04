#!/bin/sh
# Process paths queued by the Sonarr/Radarr hook. Only touches files that are no longer hardlinked.
Q=/data/.subtitle-tidy-queue
mkdir -p "$Q/failed"
for e in "$Q"/*.path; do
  [ -e "$e" ] || continue
  f=$(cat "$e")
  case "$f" in /data/media/*) ;; *) echo "skip, outside /data/media: $f"; rm -f "$e"; continue;; esac
  [ -f "$f" ] || { echo "missing: $f"; rm -f "$e"; continue; }
  links=$(stat -c %h "$f")
  [ "$links" -eq 1 ] || { echo "still hardlinked ($links links), leaving for daily job: $f"; rm -f "$e"; continue; }
  case "$f" in
    *.mkv|*.MKV|*.mp4|*.MP4) if /usr/bin/python3 /root/docker/subtitle-tidy/tidy.py --file "$f"; then rm -f "$e"
                 else echo "tidy failed: $f"; mv "$e" "$Q/failed/"; fi ;;
    *) echo "not MKV/MP4, skipped: $f"; rm -f "$e" ;;
  esac
done
