#!/bin/bash
# Chaptarr Custom Script (Settings > Connect): hand imported ebooks to Calibre-Web-Automated,
# which converts them to PDF and adds them to the Calibre library.
# Hardlinks the file (same NFS dataset, no extra space). CWA deletes its ingest copy after
# processing; the Chaptarr file in /data/media/books/ebooks stays untouched.
# Workaround until a Chaptarr Calibre root folder imports through Calibre (Chaptarr #205 / #314).
set -u
INGEST=/data/media/books/cwa-ingest

case "${Chaptarr_EventType:-}" in
  Test)
    if [ -d "$INGEST" ] && [ -w "$INGEST" ]; then exit 0; fi
    echo "ingest folder $INGEST missing or not writable" >&2
    exit 1
    ;;
  Download) ;;
  *) exit 0 ;;
esac

IFS="|" read -ra files <<< "${Chaptarr_AddedBookPaths:-}"
for f in "${files[@]}"; do
  case "$f" in /data/media/books/ebooks/*) ;; *) continue ;; esac   # ebooks only, not audiobooks
  case "${f,,}" in *.epub|*.kepub|*.mobi|*.azw|*.azw3|*.pdf) ;; *) continue ;; esac
  dest="$INGEST/${Chaptarr_Book_Id:-0}-$(basename "$f")"
  if ln "$f" "$dest" 2>/dev/null || cp "$f" "$dest"; then
    echo "to-cwa: queued $dest"
  else
    echo "to-cwa: FAILED $f" >&2
  fi
done
exit 0
