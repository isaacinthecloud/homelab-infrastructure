#!/usr/bin/env python3
"""Tidy embedded tracks in the media library.

1. Subtitle names: consistent names, e.g. "English (SDH)", "Spanish (Latin America, Forced)"
   (mkvpropedit, instant and lossless).
2. Audio languages: removes foreign-dub audio tracks. Kept: the title's original language,
   English, Spanish, untagged tracks. The default audio track becomes the original language
   (fallback English) and is moved to the first audio position. Removing tracks needs a remux
   (mkvmerge, video/audio streams are copied untouched). When a file is rewritten anyway, its
   foreign subtitle tracks are dropped too (same keep rule). MP4 files are remuxed to MKV only
   when they need a change.

Original language comes from Radarr (movie) / Sonarr (series) by matching the file's folder.
If it cannot be determined, nothing is removed from that file.

Safety:
- Only touches files that are no longer seeding (link count 1) and not modified in the last hour.
- Never removes the last audio track, and skips a file whose kept audio has neither the original
  language nor English.
- A remux is written next to the original as a hidden temp file, verified (duration, video
  track, Dolby Vision configuration, expected track list) and only then renamed over it.
- --output-dir writes results to that folder instead and never modifies the source (testing).
- Every rewritten file is logged to /var/lib/subtitle-tidy/changed.jsonl.

Usage: tidy-next.py [--dry-run] [--output-dir DIR] [--original LANGNAME] [--file PATH ...]
"""
import argparse, json, os, re, subprocess, sys, time, urllib.request

ROOTS = ["/data/media/movies", "/data/media/tv"]
STATE = "/var/lib/subtitle-tidy/state-v2.json"  # separate from tidy.py (v1) state
CHANGED = "/var/lib/subtitle-tidy/changed.jsonl"
MIN_AGE = 3600  # seconds since last modification
ALWAYS_KEEP = {"English", "Spanish"}
UNKNOWN = {"und", "zxx", "mul", ""}

LANG = {
    "eng": "English", "jpn": "Japanese", "spa": "Spanish", "fre": "French", "fra": "French",
    "ger": "German", "deu": "German", "ita": "Italian", "por": "Portuguese", "chi": "Chinese",
    "zho": "Chinese", "ara": "Arabic", "rus": "Russian", "kor": "Korean", "hin": "Hindi",
    "ind": "Indonesian", "tha": "Thai", "vie": "Vietnamese", "may": "Malay", "msa": "Malay",
    "pol": "Polish", "tur": "Turkish", "dut": "Dutch", "nld": "Dutch", "swe": "Swedish",
    "nor": "Norwegian", "nob": "Norwegian", "dan": "Danish", "fin": "Finnish", "cze": "Czech",
    "ces": "Czech", "gre": "Greek", "ell": "Greek", "heb": "Hebrew", "hun": "Hungarian",
    "rum": "Romanian", "ron": "Romanian", "ukr": "Ukrainian", "tam": "Tamil", "tel": "Telugu",
    "fil": "Filipino", "tgl": "Filipino", "cat": "Catalan", "hrv": "Croatian", "bul": "Bulgarian",
    "slo": "Slovak", "slk": "Slovak", "slv": "Slovenian", "srp": "Serbian", "est": "Estonian",
    "lav": "Latvian", "lit": "Lithuanian", "ice": "Icelandic", "isl": "Icelandic", "per": "Persian",
    "fas": "Persian", "ben": "Bengali", "mal": "Malayalam", "kan": "Kannada", "mar": "Marathi",
    "urd": "Urdu", "baq": "Basque", "eus": "Basque", "glg": "Galician", "mac": "Macedonian",
    "mkd": "Macedonian", "alb": "Albanian", "sqi": "Albanian", "bos": "Bosnian", "khm": "Khmer",
}
# Sonarr/Radarr language names that differ from ours
ARR_NAME = {"Portuguese (Brazil)": "Portuguese", "Spanish (Latino)": "Spanish", "Flemish": "Dutch",
            "Tagalog": "Filipino"}
# audio tracks tagged eng/und whose title clearly names another language (mis-tagged dubs)
MISTAG = {
    "Italian": r"\b(ita|italian[oa]?)\b", "French": r"\b(fre|fra|french|fran[cç]ais|truefrench|vff|vfq|vf2)\b",
    "German": r"\b(ger|deu|german|deutsch)\b", "Russian": r"\b(rus|russian|русский)\b",
    "Polish": r"\b(pol|polish|polski|lektor)\b", "Portuguese": r"\b(por|portuguese|portugu[eê]s)\b",
    "Hindi": r"\b(hin|hindi)\b",
}


# ---------------------------------------------------------------- subtitles (unchanged logic)
def tidy_name(lang, ietf, title, forced, hi):
    """Return (new_name, new_lang) for a subtitle track, or (None, lang) to leave it alone."""
    t = (title or "").strip()
    tl = t.lower()
    ietf = (ietf or "").lower()
    lang = (lang or "und").lower()
    if lang == "eng" and re.search(r"\bfrench\b", tl):  # e.g. "BTM FRENCH" mis-tagged as English
        lang = "fre"
    if lang not in LANG:
        return None, lang
    q = []
    if lang == "spa":
        if re.search(r"latin|\bla\b|419|latino|\bmx\b|mexic", tl) or ietf in ("es-419", "es-mx"):
            q.append("Latin America")
        elif re.search(r"spain|european|castil|\bes\b|españa", tl) or ietf == "es-es":
            q.append("Spain")
    elif lang == "por":
        if re.search(r"bra[sz]il|\bbr\b", tl) or ietf == "pt-br":
            q.append("Brazil")
        elif re.search(r"portugal|european|iberian|\bpt\b", tl) or ietf == "pt-pt":
            q.append("Portugal")
    elif lang in ("chi", "zho"):
        if re.search(r"tradition|hant|\bcht\b|繁", tl) or ietf in ("zh-hant", "zh-tw", "zh-hk"):
            q.append("Traditional")
        elif re.search(r"simpl|hans|\bchs\b|简", tl) or ietf in ("zh-hans", "zh-cn"):
            q.append("Simplified")
        if re.search(r"hong kong|cantonese", tl) or ietf == "zh-hk":
            q.append("Hong Kong")
    elif lang in ("fre", "fra") and (re.search(r"canad|\bca\b", tl) or ietf == "fr-ca"):
        q.append("Canada")
    if re.search(r"sign|song", tl):
        q.append("Signs & Songs")
    elif forced or "forced" in tl or re.search(r"\bfrc\b", tl):
        q.append("Forced")
    if "dubtitle" in tl:
        q.append("Dubtitle")
    if "commentary" in tl:
        q.append("Commentary")
    if hi or re.search(r"\bsdh\b|\bcc\b|hearing|\bhi\b|udenti", tl):
        q.append("SDH")
    return LANG[lang] + (f" ({', '.join(q)})" if q else ""), lang


def subtitle_edits(info):
    edits = []
    for tr in info.get("tracks", []):
        if tr.get("type") != "subtitles":
            continue
        p = tr.get("properties", {})
        old = p.get("track_name") or ""
        new, lang = tidy_name(p.get("language"), p.get("language_ietf"), old,
                              p.get("forced_track"), p.get("flag_hearing_impaired"))
        if new is None:
            continue
        args = []
        if p.get("_unforce"):  # see unforce_misflagged(); old name in the file may still say Forced
            old = old + " [flagged forced]"
            args += ["--set", "flag-forced=0"]
        if new != old:
            args += ["--set", f"name={new}"]
        if lang != (p.get("language") or ""):
            args += ["--set", f"language={lang}", "--set", f"language-ietf={'fr' if lang == 'fre' else lang}"]
        if "SDH" in new and not p.get("flag_hearing_impaired"):
            args += ["--set", "flag-hearing-impaired=1"]
        if args:
            edits.append((tr["id"], old, new, args))
    return edits


# ---------------------------------------------------------------- original language from the arrs
def arr_originals():
    """[(folder, original language name, is_anime)] from Radarr and Sonarr."""
    ip = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                         "gluetun"], capture_output=True, text=True, check=True).stdout.split()[0]
    out = []
    for app, port, kind in (("radarr", 7878, "movie"), ("sonarr", 8989, "series")):
        key = re.search(r"<ApiKey>([^<]+)", open(f"/mnt/truenas/Config/{app}/config.xml").read()).group(1)
        req = urllib.request.Request(f"http://{ip}:{port}/api/v3/{kind}", headers={"X-Api-Key": key})
        for it in json.load(urllib.request.urlopen(req, timeout=60)):
            name = (it.get("originalLanguage") or {}).get("name") or "Unknown"
            out.append((it["path"].rstrip("/"), ARR_NAME.get(name, name), it.get("seriesType") == "anime"))
    return out


def original_for(path, originals):
    best = None
    for folder, lang, anime in originals:
        if path.startswith(folder + "/") and (best is None or len(folder) > len(best[0])):
            best = (folder, lang, anime)
    if best is None or best[1] in ("Unknown", "Any", "Original"):
        return None
    return best[1]


# ---------------------------------------------------------------- audio plan
def track_lang(p, kind):
    code = (p.get("language") or "und").lower()
    name = LANG.get(code)
    title = (p.get("track_name") or "").lower()
    if kind == "audio" and (code == "eng" or code in UNKNOWN):
        for lang, rx in MISTAG.items():
            if re.search(rx, title):
                return lang, f"tagged {code} but titled {p.get('track_name')!r}"
    if code in UNKNOWN or name is None:
        return None, None  # unknown: always kept
    return name, None


def describe(tr):
    p = tr.get("properties", {})
    bits = [p.get("language") or "und", tr.get("codec", "?")]
    if p.get("audio_channels"):
        bits.append(f"{p['audio_channels']}ch")
    if p.get("track_name"):
        bits.append(repr(p["track_name"]))
    if p.get("default_track"):
        bits.append("default")
    return f"#{tr['id']} " + " ".join(bits)


def plan_file(info, original):
    """Return a plan dict: audio keep/drop, subtitle keep/drop (only used if remuxing), default."""
    keep_langs = ALWAYS_KEEP | ({original} if original else set())
    tracks = info.get("tracks", [])
    audio = [t for t in tracks if t["type"] == "audio"]
    subs = [t for t in tracks if t["type"] == "subtitles"]
    plan = {"keep_audio": [], "drop_audio": [], "keep_subs": [], "drop_subs": [], "notes": [], "skip": None}

    for t in audio:
        lang, note = track_lang(t["properties"], "audio")
        if note:
            plan["notes"].append(f"{describe(t)}: {note}")
        if original is None or lang is None or lang in keep_langs:
            plan["keep_audio"].append((t, lang))
        else:
            plan["drop_audio"].append((t, lang))
    for t in subs:
        lang, _ = track_lang(t["properties"], "subtitles")
        (plan["keep_subs"] if original is None or lang is None or lang in keep_langs else plan["drop_subs"]).append(t)

    if not audio:
        plan["skip"] = "no audio tracks"
        return plan
    if not plan["keep_audio"]:
        plan["skip"] = "would remove every audio track"
        return plan
    kept_names = {l for _, l in plan["keep_audio"]}
    if original and not ({original, "English"} & kept_names) and None not in kept_names:
        plan["skip"] = f"no {original} or English audio among kept tracks"
        return plan

    def main_track(t):
        n = (t["properties"].get("track_name") or "").lower()
        return not re.search(r"commentary|descri|\bad\b", n)

    want = original or "English"
    pick = ([t for t, l in plan["keep_audio"] if l == want and main_track(t)] or
            [t for t, l in plan["keep_audio"] if l == "English" and main_track(t)] or
            [t for t, l in plan["keep_audio"] if main_track(t)] or [plan["keep_audio"][0][0]])[0]
    plan["default"] = pick
    # subtitles on by default only for non-English originals: the first full English track
    # (forced tracks keep their default flag either way)
    plan["sub_default"] = None
    if original and original != "English":
        full = [t for t in plan["keep_subs"]
                if (t["properties"].get("language") or "") == "eng" and not t["properties"].get("forced_track")
                and not re.search(r"forced|sign|song|sdh|\bcc\b|commentary",
                                  (t["properties"].get("track_name") or "").lower())]
        plan["sub_default"] = full[0] if full else None
    order = [pick] + [t for t, _ in plan["keep_audio"] if t is not pick]
    plan["audio_order"] = order
    plan["defaults_ok"] = all(bool(t["properties"].get("default_track")) == (t is pick) for t in audio)
    plan["order_ok"] = [t["id"] for t in audio if t in order] == [t["id"] for t in order]
    if original is None:
        plan["notes"].append("original language unknown: nothing removed, default left alone")
        plan["defaults_ok"] = plan["order_ok"] = True
    return plan


# ---------------------------------------------------------------- execution
def mkvinfo_has_dv(path):
    r = subprocess.run(["mkvinfo", path], capture_output=True, text=True)
    return "Dolby Vision configuration" in r.stdout or "dvcC" in r.stdout or "dvvC" in r.stdout


def unforce_misflagged(info):
    """Some releases flag a FULL subtitle track as forced (seen 2026-12-06 on a Crunchyroll anime
    rip: the only English track was 'forced' with 318 events, same as every other language), so
    players treat it as signs-only. A forced text track with at least 60% of the events of the
    median non-forced text track is treated as full: its forced flag is cleared and a '(Forced)'
    in its name dropped. Marked with _unforce so the edit/remux paths write the change."""
    def frames(t):
        try:
            return int(t["properties"].get("tag_number_of_frames") or 0)
        except ValueError:
            return 0
    subs = [t for t in info.get("tracks", []) if t.get("type") == "subtitles"
            and t["properties"].get("text_subtitles")]
    ref = sorted(frames(t) for t in subs if not t["properties"].get("forced_track")
                 and not re.search(r"sign|song|forced", t["properties"].get("track_name") or "", re.I)
                 and frames(t) > 0)
    if not ref:
        return info
    median = ref[len(ref) // 2]
    for t in subs:
        p = t["properties"]
        if p.get("forced_track") and median >= 100 and frames(t) >= 0.6 * median \
                and not re.search(r"sign|song", p.get("track_name") or "", re.I):
            p["forced_track"] = False
            p["track_name"] = re.sub(r"\s*\(\s*forced\s*\)|\s*\bforced\b", "", p.get("track_name") or "", flags=re.I).strip()
            p["_unforce"] = True
    return info


def identify(path):
    info = json.loads(subprocess.run(["mkvmerge", "-J", path], capture_output=True, text=True, check=True).stdout)
    return unforce_misflagged(info)


def remux(src, info, plan, dest):
    tmp = os.path.join(os.path.dirname(dest), "." + os.path.basename(dest) + ".tidy-tmp")
    video = [t for t in info["tracks"] if t["type"] == "video"]
    audio_ids = [t["id"] for t in plan["audio_order"]]
    sub_ids = [t["id"] for t in plan["keep_subs"]]
    cmd = ["mkvmerge", "--quiet", "-o", tmp, "--audio-tracks", ",".join(map(str, audio_ids))]
    cmd += ["--subtitle-tracks", ",".join(map(str, sub_ids))] if sub_ids else ["--no-subtitles"]
    for t in plan["audio_order"]:
        cmd += ["--default-track-flag", f"{t['id']}:{1 if t is plan['default'] else 0}"]
    sub_default = plan["sub_default"]
    for t in plan["keep_subs"]:
        cmd += ["--default-track-flag", f"{t['id']}:{1 if t is sub_default or t['properties'].get('forced_track') else 0}"]
    for tid, _, new, args in subtitle_edits(info):  # subtitle names/languages applied during the remux
        if tid in sub_ids:
            cmd += ["--track-name", f"{tid}:{new}"]
            for v in args:
                if v.startswith("language="):
                    cmd += ["--language", f"{tid}:{v.split('=', 1)[1]}"]
                elif v == "flag-hearing-impaired=1":
                    cmd += ["--hearing-impaired-flag", f"{tid}:1"]
                elif v == "flag-forced=0":
                    cmd += ["--forced-display-flag", f"{tid}:0"]
    order = [t["id"] for t in video] + audio_ids + sub_ids
    cmd += ["--track-order", ",".join(f"0:{i}" for i in order), src]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode not in (0, 1):  # 1 = warnings
        _rm(tmp)
        raise RuntimeError(f"mkvmerge failed ({r.returncode}): {r.stdout[-500:]} {r.stderr[-500:]}")
    try:
        verify(src, info, plan, tmp)
    except Exception:
        _rm(tmp)
        raise
    os.replace(tmp, dest)


def _rm(p):
    try:
        os.remove(p)
    except FileNotFoundError:
        pass


def verify(src, info, plan, out):
    o = identify(out)
    d_in = info.get("container", {}).get("properties", {}).get("duration") or 0
    d_out = o.get("container", {}).get("properties", {}).get("duration") or 0
    if d_in and abs(d_in - d_out) > 2e9:  # nanoseconds
        raise RuntimeError(f"duration changed {d_in/1e9:.1f}s -> {d_out/1e9:.1f}s")
    vi = [t for t in info["tracks"] if t["type"] == "video"]
    vo = [t for t in o["tracks"] if t["type"] == "video"]
    if [(t["codec"], t["properties"].get("pixel_dimensions")) for t in vi] != \
       [(t["codec"], t["properties"].get("pixel_dimensions")) for t in vo]:
        raise RuntimeError("video track mismatch")
    ao = [t for t in o["tracks"] if t["type"] == "audio"]
    want = [(t["codec"], t["properties"].get("language")) for t in plan["audio_order"]]
    if [(t["codec"], t["properties"].get("language")) for t in ao] != want:
        raise RuntimeError(f"audio tracks mismatch: {want}")
    if not ao[0]["properties"].get("default_track"):
        raise RuntimeError("first audio track is not default")
    so = [t for t in o["tracks"] if t["type"] == "subtitles"]
    if len(so) != len(plan["keep_subs"]):
        raise RuntimeError("subtitle count mismatch")
    src_dv = mkvinfo_has_dv(src) if src.lower().endswith(".mkv") else bool(
        re.search(r"\b(DV|DoVi|Dolby[ ._-]?Vision)\b", os.path.basename(src), re.I))
    if src_dv and not mkvinfo_has_dv(out):
        raise RuntimeError("Dolby Vision configuration lost")
    if os.path.getsize(out) < 0.5 * os.path.getsize(src):
        raise RuntimeError("output is less than half the source size")


def process(path, a, state, originals):
    st = os.stat(path)
    seeding = st.st_nlink > 1
    if not a.file:
        if seeding and not (a.dry_run and a.report_all):
            return "seeding"
        if time.time() - st.st_mtime < MIN_AGE:
            return "too new"
        if state.get(path) == [st.st_size, st.st_mtime_ns] and not a.report_all:
            return "done before"
    original = a.original or original_for(path, originals)
    info = identify(path)
    plan = plan_file(info, original)
    is_mp4 = not path.lower().endswith(".mkv")
    print(f"--- {path}\n    original language: {original or 'UNKNOWN'}" + ("   [SEEDING: later]" if seeding else ""))
    for n in plan["notes"]:
        print(f"    note: {n}")
    if plan["skip"]:
        print(f"    SKIP: {plan['skip']}")
        return "skipped"
    for t, l in plan["keep_audio"]:
        print(f"    keep audio  {describe(t)}" + ("  <- default" if t is plan["default"] else ""))
    for t, l in plan["drop_audio"]:
        print(f"    DROP audio  {describe(t)}  ({l})")
    if plan["sub_default"] is not None:
        print(f"    default sub {describe(plan['sub_default'])}")
    need_remux = bool(plan["drop_audio"])  # order alone is fixed with the default flag (no rewrite)
    if need_remux:
        for t in plan["drop_subs"]:
            print(f"    DROP sub    {describe(t)}")
    sub_edits = subtitle_edits(info)
    if not need_remux and not plan["defaults_ok"]:
        action = "set default"
    elif need_remux:
        action = "remux"
    elif is_mp4 or not sub_edits:
        action = "nothing"
    else:
        action = "rename subs"
    if is_mp4 and action == "set default":
        action = "nothing"  # MP4 can't be edited in place; the right track is already first
    if a.force_remux:
        action = "remux"
    if is_mp4 and action == "rename subs":
        action = "nothing"
    print(f"    action: {action}")
    if a.dry_run or action == "nothing":
        if not a.dry_run:
            state[path] = [st.st_size, st.st_mtime_ns]
        return action if not a.dry_run else f"would {action}" + (" (seeding)" if seeding else "")

    dest = path if not is_mp4 else os.path.splitext(path)[0] + ".mkv"
    if a.output_dir:
        dest = os.path.join(a.output_dir, os.path.splitext(os.path.basename(path))[0] + ".mkv")
        action = "remux"  # test mode never edits the source
    elif is_mp4 and os.path.exists(dest):
        raise RuntimeError(f"{dest} already exists")

    if action == "remux":
        t0 = time.time()
        remux(path, info, plan, dest)
        print(f"    remuxed in {time.time()-t0:.0f}s -> {dest}")
        if not a.output_dir:
            if dest != path:
                os.remove(path)
            entry = {"time": int(time.time()), "old": path, "new": dest, "original": original,
                     "audio": [l or "und" for t, l in plan["keep_audio"]]}
            os.makedirs(os.path.dirname(CHANGED), exist_ok=True)
            with open(CHANGED, "a") as f:
                f.write(json.dumps(entry) + "\n")
            pending = load_json(PENDING, [])
            pending.append(entry)
            save_json(PENDING, pending)
    else:
        cmd = ["mkvpropedit", "--quiet", path]
        if action == "set default":
            for t in info["tracks"]:
                if t["type"] == "audio":
                    cmd += ["--edit", f"track:@{t['properties']['number']}",
                            "--set", f"flag-default={1 if t is plan['default'] else 0}"]
        num = {t["id"]: t["properties"]["number"] for t in info["tracks"]}
        for tid, old, new, args in sub_edits:
            print(f"    sub #{tid}: {old!r} -> {new!r}")
            cmd += ["--edit", f"track:@{num[tid]}"] + args
        subprocess.run(cmd, check=True)
    if not a.output_dir:
        st = os.stat(dest)
        state[dest] = [st.st_size, st.st_mtime_ns]
    return action


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--output-dir", help="write results here, never modify the source (testing)")
    ap.add_argument("--original", help="override the original language name, e.g. English")
    ap.add_argument("--report-all", action="store_true", help="with --dry-run: also plan seeding files")
    ap.add_argument("--force-remux", action="store_true", help="remux even if nothing changes (testing)")
    ap.add_argument("--file", nargs="+", help="process only these files (ignores seeding/age/state checks)")
    a = ap.parse_args()
    state = load_state()
    originals = arr_originals()
    files = a.file or sorted(
        os.path.join(d, f) for r in ROOTS for d, _, fs in os.walk(r) for f in fs
        if f.lower().endswith((".mkv", ".mp4")) and "-trailer." not in f and os.sep + "Trailers" not in d
        and not f.startswith("."))
    counts = {}
    for path in files:
        try:
            res = process(path, a, state, originals)
        except (subprocess.CalledProcessError, RuntimeError, OSError) as e:
            res = "error"
            print(f"    ERROR: {e}")
        counts[res] = counts.get(res, 0) + 1
        sys.stdout.flush()
    if not a.dry_run and not a.output_dir:
        state = {p: v for p, v in state.items() if os.path.exists(p)}
        save_state(state)
        try:
            arr_sync()
        except Exception as e:  # files stay pending and are retried next run
            print(f"arr sync failed, will retry next run: {e}")
    print("summary:", counts)


# ---------------------------------------------------------------- tell Sonarr/Radarr what is left in the file
PENDING = "/var/lib/subtitle-tidy/arr-pending.json"
ARR_LANG = {"Filipino": "Tagalog"}  # our name -> Sonarr/Radarr name where they differ


def load_json(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w") as f:
        json.dump(data, f, indent=1)
    os.replace(p + ".tmp", p)


def arr_sync():
    """Rescan the titles of rewritten files, then set each file's languages to the audio that is left,
    so custom formats (Foreign dub) no longer match and no upgrade is triggered."""
    pending = load_json(PENDING, [])
    if not pending:
        return
    ip = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                         "gluetun"], capture_output=True, text=True, check=True).stdout.split()[0]
    apps = {}
    for app, port, kind in (("radarr", 7878, "movie"), ("sonarr", 8989, "series")):
        key = re.search(r"<ApiKey>([^<]+)", open(f"/mnt/truenas/Config/{app}/config.xml").read()).group(1)

        def api(path, method="GET", body=None, port=port, key=key):
            req = urllib.request.Request(f"http://{ip}:{port}/api/v3/{path}", method=method,
                                         headers={"X-Api-Key": key, "Content-Type": "application/json"},
                                         data=json.dumps(body).encode() if body is not None else None)
            r = urllib.request.urlopen(req, timeout=120).read()
            return json.loads(r) if r else None
        apps[app] = (api, kind, {it["path"].rstrip("/"): it["id"] for it in api(kind)},
                     {l["name"]: l for l in api("language")})

    def owner(path):
        for app, (api, kind, items, langs) in apps.items():
            for folder, iid in items.items():
                if path.startswith(folder + "/"):
                    return app, iid
        return None, None

    # 1. one rescan per title, so the arr re-reads media info and picks up MP4 -> MKV renames
    titles = {owner(e["new"]) for e in pending} - {(None, None)}
    for app, iid in titles:
        api, kind = apps[app][0], apps[app][1]
        name, field = ("RescanMovie", "movieId") if kind == "movie" else ("RescanSeries", "seriesId")
        cmd = api("command", "POST", {"name": name, field: iid})
        for _ in range(120):
            time.sleep(2)
            if api(f"command/{cmd['id']}")["status"] in ("completed", "failed", "aborted"):
                break

    # 2. languages per file
    left = []
    for e in pending:
        app, iid = owner(e["new"])
        if app is None:
            print(f"arr sync: no {e['new']} owner in Sonarr/Radarr, dropping from pending")
            continue
        api, kind, _, langs = apps[app]
        files = api(f"moviefile?movieId={iid}") if kind == "movie" else api(f"episodefile?seriesId={iid}")
        f = next((x for x in files if x["path"] == e["new"]), None)
        if f is None:
            print(f"arr sync: {e['new']} not (yet) known to {app}, retry next run")
            left.append(e)
            continue
        names = []
        for l in e["audio"]:
            n = ARR_LANG.get(l, l)
            if n in langs and n not in names:
                names.append(n)
        if not names:
            continue
        f["languages"] = [{"id": langs[n]["id"], "name": n} for n in names]
        if kind == "movie":
            res = api(f"moviefile/{f['id']}", "PUT", f)
        else:  # Sonarr's single-file PUT ignores languages; the bulk editor applies them
            api("episodefile/editor", "PUT", {"episodeFileIds": [f["id"]], "languages": f["languages"]})
            res = api(f"episodefile/{f['id']}")
        got = [l["name"] for l in res.get("languages", [])]
        cfs = [c["name"] for c in res.get("customFormats", [])]
        print(f"arr sync: {app} file {f['id']} languages {got} custom formats {cfs} score {res.get('customFormatScore')}")
        if sorted(got) != sorted(names):
            left.append(e)
    save_json(PENDING, left)


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.replace(tmp, STATE)


if __name__ == "__main__":
    main()
