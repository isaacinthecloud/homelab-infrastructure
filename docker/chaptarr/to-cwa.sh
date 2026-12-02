#!/bin/bash
# Chaptarr Custom Script (Settings > Connect): hand imported ebooks to Calibre-Web-Automated,
# which converts them to PDF and adds them to the Calibre library.
# Hardlinks the file (same NFS dataset, no extra space). CWA deletes its ingest copy after
# processing; the Chaptarr file in /data/media/books/ebooks stays untouched.
# Workaround until a Chaptarr Calibre root folder imports through Calibre (Chaptarr #205 / #314).
set -u
INGEST=/data/media/books/cwa-ingest
LOG=/config/logs/to-cwa.log

# Chaptarr builds the environment with .NET StringDictionary, which LOWERCASES names:
# the script gets chaptarr_eventtype, not Chaptarr_EventType. Accept both spellings.
EVENT="${chaptarr_eventtype:-${Chaptarr_EventType:-}}"
BOOK_ID="${chaptarr_book_id:-${Chaptarr_Book_Id:-0}}"
PATHS="${chaptarr_addedbookpaths:-${Chaptarr_AddedBookPaths:-}}"

# One line per call (event, book id, paths), so a missed hand-off can be traced. Kept under ~1 MB.
{ [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 1000000 ] && mv -f "$LOG" "$LOG.1"; } 2>/dev/null
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG" 2>/dev/null; }
log "event=${EVENT:-<none>} book=${BOOK_ID} paths=${PATHS:-<none>}"

case "$EVENT" in
  Test)
    if [ -d "$INGEST" ] && [ -w "$INGEST" ]; then exit 0; fi
    echo "ingest folder $INGEST missing or not writable" >&2
    exit 1
    ;;
  Download) ;;
  *) log "ignored event"; exit 0 ;;
esac

IFS="|" read -ra files <<< "$PATHS"
for f in "${files[@]}"; do
  case "$f" in /data/media/books/ebooks/*) ;; *) log "skip (not in ebooks root): $f"; continue ;; esac   # ebooks only, not audiobooks
  case "${f,,}" in *.epub|*.kepub|*.mobi|*.azw|*.azw3|*.pdf) ;; *) log "skip (not an ebook format): $f"; continue ;; esac
  dest="$INGEST/${BOOK_ID}-$(basename "$f")"
  if ln "$f" "$dest" 2>/dev/null || cp "$f" "$dest"; then
    echo "to-cwa: queued $dest"; log "queued $dest"
  else
    echo "to-cwa: FAILED $f" >&2; log "FAILED $f"
  fi
done
exit 0
