#!/usr/bin/env bash
# Download every icon the Homepage config uses into homepage/icons/, so the
# dashboard serves logos itself (mounted at /app/public/icons) instead of
# loading them from cdn.jsdelivr.net in the browser.
#
# Run from /root/docker:  ./homepage/fetch-icons.sh
# Only missing files are downloaded; existing ones are left alone.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
config="$here/config"
icons="$here/icons"
base="https://raw.githubusercontent.com/homarr-labs/dashboard-icons/main"

mkdir -p "$icons"

# Config entries look like:  icon: /icons/jellyfin.svg
names=$(grep -hoE 'icon: */icons/[A-Za-z0-9._-]+\.(svg|png|webp)' "$config"/*.yaml \
  | sed -E 's#.*/icons/##' | sort -u)

failed=0
for name in $names; do
  [ -s "$icons/$name" ] && continue
  ext="${name##*.}"
  if curl -fsS -o "$icons/$name.tmp" "$base/$ext/$name"; then
    mv "$icons/$name.tmp" "$icons/$name"
    echo "fetched $name"
  else
    rm -f "$icons/$name.tmp"
    echo "NOT FOUND: $name (add it to $icons by hand)" >&2
    failed=1
  fi
done

exit "$failed"
