#!/bin/sh
# Sonarr/Radarr Custom Script: queue imported files for subtitle-tidy (runs on CT 103)
Q=/data/.subtitle-tidy-queue
ev="${sonarr_eventtype:-$radarr_eventtype}"
[ "$ev" = "Download" ] || exit 0          # Test and other events: do nothing, succeed
mkdir -p "$Q"
paths="${sonarr_episodefile_paths:-${sonarr_episodefile_path:-$radarr_moviefile_path}}"
printf '%s\n' "$paths" | tr '|' '\n' | while IFS= read -r f; do
  [ -n "$f" ] || continue
  t="$Q/.$(date +%s%N)-$$.tmp"
  printf '%s\n' "$f" > "$t" && mv "$t" "${t%.tmp}.path"   # atomic hand-off
done
exit 0
