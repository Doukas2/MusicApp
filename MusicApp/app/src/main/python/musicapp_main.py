#!/usr/bin/env python3
"""Music App (Android version) - the same app as version 5, running inside an Android WebView app (Chaquopy)."""
import base64, concurrent.futures as cf, copy, difflib, importlib.util, io, json, shutil, os, re, subprocess, sys, threading, time, unicodedata, urllib.parse, urllib.request, zipfile, secrets, traceback, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mutagen

HOME = os.environ.get("MUSICAPP_HOME") or os.path.expanduser("~")   # set to the app's private folder by start()
BASE = os.environ.get("MUSICAPP_BASE") or "/storage/emulated/0"
MUSIC_DIR = BASE + "/Music"
APP_DIR = MUSIC_DIR + "/music app"
CFG_FILE = APP_DIR + "/settings.json"
CTX = None        # the Android context, given by start()
BRIDGE = None     # the Java helper (folder picker), given by start()
TOKEN = ""        # secret for this run: only this app's own screen can talk to the server
SERVER = None
LOG_NAME = "music_app_log.txt"
_cl = {}
CFG = {"scan": MUSIC_DIR, "dest": MUSIC_DIR, "types": ["mp3"], "folders": [], "active": [], "lastfm": "", "playlists": "", "setup": 0, "move": 0}
ALL_TYPES = ["mp3", "flac", "m4a", "wav", "mp4", "mkv", "aac", "ogg"]
KEYS = {"title": "title", "artist": "artist", "album": "album", "genre": "genre", "year": "date", "track": "tracknumber", "albumartist": "albumartist"}
LOCK = threading.Lock()
MIME = {"mp3": "audio/mpeg", "m4a": "audio/mp4", "mp4": "video/mp4", "flac": "audio/flac", "wav": "audio/x-wav", "aac": "audio/aac", "ogg": "audio/ogg", "mkv": "video/x-matroska"}


# ---------------------------------------------------------------- Android helpers
def log(msg):
    """Append to the log file: inside the app, and (when the folder exists) in Music/music app."""
    line = time.strftime("%Y-%m-%d %H:%M:%S") + "  " + str(msg) + "\n"
    for d in (HOME, APP_DIR):
        try:
            if not os.path.isdir(d): continue
            f = os.path.join(d, LOG_NAME)
            if os.path.exists(f) and os.path.getsize(f) > 400000:
                keep = open(f, "rb").read()[-200000:]; open(f, "wb").write(keep)
            with open(f, "a", encoding="utf-8") as fh: fh.write(line)
        except Exception: pass

def log_exc(where=""):
    log("ERROR " + where + "\n" + traceback.format_exc())

def err_obj(e, where=""):
    tb = traceback.format_exc(); log("ERROR in " + str(where) + "\n" + tb)
    return {"error": str(e) or e.__class__.__name__, "trace": tb[-1500:]}

def ensure_dirs():
    """Self-repair: recreate Music, Music/music app and Music/playlists if they are missing. Only folders, never contents."""
    made = []
    for d in (MUSIC_DIR, APP_DIR, MUSIC_DIR + "/playlists", CFG.get("dest") or MUSIC_DIR, pl_dir()):
        try:
            if d and not os.path.isdir(d):
                os.makedirs(d, exist_ok=True); made.append(d)
        except Exception: log_exc("could not create folder " + str(d))
    if made: log("Recreated missing folders: " + ", ".join(made))
    return made

def media_scan(paths):
    """Tell Android's music library about changed files (replaces termux-media-scan)."""
    try:
        from java import jarray, jclass
        String = jclass("java.lang.String"); MSC = jclass("android.media.MediaScannerConnection")
        for i in range(0, len(paths), 40):
            MSC.scanFile(CTX, jarray(String)(list(paths[i:i + 40])), None, None)
        print("\nTold Android to refresh the music library.")
    except Exception as e:
        print("\nRefresh failed:", e)

def bridge_pick_uri():
    """Ask the Android folder picker (Java side) and wait for the answer."""
    if BRIDGE is None: return ""
    rid = "p%d" % int(time.time() * 1000)
    BRIDGE.pickFolder(rid)
    for _ in range(1500):                    # up to 5 minutes
        r = BRIDGE.takeResult(rid)
        if r is not None: return str(r)
        time.sleep(0.2)
    return ""

CL_LOCK = threading.RLock()
def cleaner_ok(): return True

def patched(srcdir=None):
    src = base64.b64decode("".join(CLEANER_B64.split())).decode("utf-8")
    for name, val in (("DOWNLOADS", srcdir or sources()[0]), ("MUSIC", CFG["dest"]), ("REVIEW", to_review_dir()), ("REVIEW_NOW", review_now_dir()),
                      ("ARTISTS_FILE", APP_DIR + "/artists.txt"), ("CACHE_FILE", APP_DIR + "/cleaner_cache.json"), ("LIB_DIRS", [CFG["dest"], BASE + "/Download"])):
        src = re.sub(r"(?m)^%s = .*$" % name, lambda _m, n=name, v=val: "%s = %r" % (n, v), src)
    return src.replace("Check the name, or run 'termux-setup-storage' and tap Allow.", "Check the folder name, and that the app has file access.")

def _load_cleaner(argv, srcdir=None):
    mod = types.ModuleType("music_cleaner_run"); mod.__file__ = "cleaner.py"
    old = sys.argv; sys.argv = ["cleaner"] + list(argv)
    try: exec(compile(patched(srcdir), "cleaner.py", "exec"), mod.__dict__)
    finally: sys.argv = old
    mod.run_scan = media_scan
    return mod

def run_cleaner(srcdir, argv):
    """Runs the cleaner inside the app (no separate process) and captures what it prints."""
    buf = io.StringIO(); rc = 0
    with CL_LOCK:
        old = (sys.stdin, sys.stdout, sys.stderr)
        sys.stdin, sys.stdout, sys.stderr = io.StringIO(""), buf, buf
        try:
            _load_cleaner(argv, srcdir).main()
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except Exception:
            traceback.print_exc(); rc = 1
        finally:
            sys.stdin, sys.stdout, sys.stderr = old
    out = buf.getvalue()
    if rc: log("Cleaner problem:\n" + out[-3000:])
    return types.SimpleNamespace(returncode=rc, stdout=out, stderr="")


def load_cfg():
    try: CFG.update(json.load(open(CFG_FILE)))
    except Exception:
        try:  # first run in the new layout: keep what still applies from the old settings file
            old = json.load(open(HOME + "/.music_app.json"))
            for k in ("lastfm", "types"):
                if old.get(k): CFG[k] = old[k]
        except Exception: pass
    if not CFG.get("folders"): CFG["folders"] = [CFG["scan"]]
    if not CFG.get("active"): CFG["active"] = [CFG["folders"][0]]
    CFG["scan"] = CFG["active"][0]

# markers only: songs are no longer moved to review folders, they carry a hidden tag instead
def review_now_dir(): return APP_DIR + "/.review_now"
def to_review_dir(): return APP_DIR + "/.to_review"
def eff_folders(): return {"dest": CFG["dest"], "playlists": pl_dir(), "app": APP_DIR}

def actives():
    a = [p for p in CFG.get("active", []) if os.path.isdir(p)]
    return a or [CFG["scan"]]

def sources():
    out = [os.path.abspath(p) for p in actives() if os.path.isdir(p)]
    return out or [CFG["scan"]]
def save_cfg():
    ensure_dirs()
    os.makedirs(os.path.dirname(CFG_FILE), exist_ok=True); json.dump(CFG, open(CFG_FILE, "w"))

def ensure_layout():
    """Music/music app holds the app, Music/playlists holds the playlists."""
    for d in (APP_DIR, CFG["dest"], pl_dir()):
        try: os.makedirs(d, exist_ok=True)
        except Exception: pass
    for src, dst in ((HOME + "/artists.txt", APP_DIR + "/artists.txt"), (HOME + "/.music_cleaner_cache.json", APP_DIR + "/cleaner_cache.json")):
        try:
            if os.path.exists(src) and not os.path.exists(dst): shutil.copy2(src, dst)
        except Exception: pass

def uri_to_path(uri):
    m = re.search(r"/tree/([^/?]+)", uri.strip())
    if not m: return None
    vol, _, rel = urllib.parse.unquote(m.group(1)).partition(":")
    root = BASE if vol == "primary" else "/storage/" + vol
    return (root + "/" + rel).rstrip("/") if rel else root

def _read_song_raw(p):
    ext = p.rsplit(".", 1)[-1].lower()
    d = {"path": p, "format": ext.upper(), "added": os.path.getmtime(p),
         "title": os.path.basename(p).rsplit(".", 1)[0], "artist": "", "album": "", "genre": "", "year": "", "track": "", "len": "",
         "size": "%.1f MB" % (os.path.getsize(p) / 1048576), "mime": MIME.get(ext, "audio/" + ext)}
    try:
        f = mutagen.File(p, easy=True)
        if f is not None:
            for k, t in KEYS.items():
                v = f.get(t)
                if v: d[k] = str(v[0]).split("/")[0] if k == "track" else str(v[0])
            if f.info and getattr(f.info, "length", 0):
                s = int(f.info.length); d["len"] = "%d:%02d" % (s // 60, s % 60)
    except Exception: pass
    d["track"] = d["track"] if re.fullmatch(r"\d+", d["track"] or "") else ""
    m2 = re.match(r"\d{4}", d["year"] or ""); d["year"] = m2.group(0) if m2 else ""
    d["ma"] = song_state(p)
    return d

def _scan_raw(folder=None):
    out, seen = [], set()
    for base in ([folder] if folder else actives()):
        for root, _, files in os.walk(base):
            for fn in files:
                p = os.path.join(root, fn)
                if fn.rsplit(".", 1)[-1].lower() in CFG["types"] and p not in seen: seen.add(p); out.append(read_song(p))
    return out

def write_tags(path, tags):
    f = mutagen.File(path, easy=True)
    if f.tags is None: f.add_tags()
    for k, v in tags.items():
        if k in KEYS:
            if k == "track" and not str(v).isdigit(): v = ""
            if k == "year": v = re.sub(r"\D", "", str(v))[:4]
            if v: f[KEYS[k]] = [v]
            elif KEYS[k] in f: del f[KEYS[k]]
    f.save()

def song_state(p):
    """The hidden tag only this app reads: '1' renamed, 'review' to review, 'now' review now, '' untouched."""
    try:
        ext = p.rsplit(".", 1)[-1].lower()
        if ext == "mp3":
            from mutagen.id3 import ID3
            f = ID3(p).get("TXXX:MUSICAPP")
            return str(f.text[0]) if f is not None and f.text else ""
        if ext in ("m4a", "mp4"):
            from mutagen.mp4 import MP4
            v = MP4(p).get("----:com.apple.iTunes:MUSICAPP")
            return bytes(v[0]).decode("utf-8", "ignore") if v else ""
        if ext in ("flac", "ogg"):
            if ext == "flac":
                from mutagen.flac import FLAC as VF
            else:
                from mutagen.oggvorbis import OggVorbis as VF
            v = VF(p).get("musicapp")
            return str(v[0]) if v else ""
    except Exception: pass
    return ""

def mark(p, state="1"):
    """Write the hidden tag ('1' renamed, 'review', 'now'); an empty state removes it."""
    try:
        ext = p.rsplit(".", 1)[-1].lower()
        if ext == "mp3":
            from mutagen.id3 import ID3, TXXX, ID3NoHeaderError
            try: t = ID3(p)
            except ID3NoHeaderError: t = ID3()
            t.delall("TXXX:MUSICAPP")
            if state: t.add(TXXX(encoding=3, desc="MUSICAPP", text=[state]))
            t.save(p, v2_version=3)
        elif ext in ("m4a", "mp4"):
            from mutagen.mp4 import MP4
            f = MP4(p)
            if state: f["----:com.apple.iTunes:MUSICAPP"] = [state.encode()]
            else: f.pop("----:com.apple.iTunes:MUSICAPP", None)
            f.save()
        elif ext in ("flac", "ogg"):
            if ext == "flac":
                from mutagen.flac import FLAC as VF
            else:
                from mutagen.oggvorbis import OggVorbis as VF
            f = VF(p)
            if state: f["MUSICAPP"] = [state]
            else: f.pop("MUSICAPP", None)
            f.save()
    except Exception: pass

def is_marked(p): return song_state(p) == "1"

def count(folder):
    return sum(len(fs) for _, _, fs in os.walk(folder)) if os.path.isdir(folder) else 0

def audio_in(folder):
    try: return [f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f)) and f.rsplit(".", 1)[-1].lower() in CFG["types"]]
    except Exception: return []

def rename_one(srcdir):
    todo = [f for f in audio_in(srcdir) if f.lower().endswith((".mp3", ".m4a", ".flac", ".ogg")) and not song_state(os.path.join(srcdir, f))]
    if not todo: return {"ok": 0, "failed": 0}
    before = sum(1 for f in audio_in(srcdir) if song_state(os.path.join(srcdir, f)) == "1")
    r = run_cleaner(srcdir, ["--go"])
    tail = "\n".join((r.stdout + "\n" + r.stderr).strip().splitlines()[-6:])
    if r.returncode != 0: return {"error": "The cleaner stopped with an error:\n" + tail}
    after = sum(1 for f in audio_in(srcdir) if song_state(os.path.join(srcdir, f)) == "1")
    ok = max(0, after - before)
    return {"ok": ok, "failed": max(0, len(todo) - ok), "tail": tail}

def quick_rename():
    if not cleaner_ok():
        return {"error": "music_cleaner.py not found in Termux home folder"}
    ok = failed = 0; err = None; tail = ""
    for s in sources():
        r = rename_one(s)
        if "error" in r: err = err or r["error"]; continue
        ok += r["ok"]; failed += r["failed"]; tail = r.get("tail", tail)
    if ok == 0 and failed == 0:
        return {"error": err or "There are no songs to rename in the selected folders.\n" + "\n".join(sources())}
    return {"ok": ok, "failed": failed}

def apply_edits(edits, skips=(), rechecks=(), moves=()):
    if not cleaner_ok(): return {"error": "The cleaner is missing from the app file"}
    tmpd = os.path.join(APP_DIR, ".skipped"); held = []
    if skips:  # songs you skipped stay exactly as they are, with no tag, and are offered again next time
        os.makedirs(tmpd, exist_ok=True)
        for base in sources():
            for fn in os.listdir(base):
                if fn in skips and os.path.isfile(os.path.join(base, fn)):
                    s = os.path.join(base, fn); d = os.path.join(tmpd, fn); shutil.move(s, d); held.append((d, s))
    try: res = quick_rename()
    finally:
        for d, orig in held:
            try: shutil.move(d, orig)
            except Exception: pass
    updated = 0; rcmv = []
    for rc in rechecks:  # already renamed songs whose name or tags no longer line up
        p = rc.get("path")
        if not p or not os.path.exists(p): continue
        try:
            np_ = os.path.join(os.path.dirname(p), rc["new"])
            if np_ != p and not os.path.exists(np_): os.rename(p, np_)
            else: np_ = p
            tags = {"title": rc.get("title", ""), "artist": rc.get("artist", "")}; tags.update(rc.get("tags") or {})
            write_tags(np_, tags); mark(np_); updated += 1; rcmv.append((p, np_))
        except Exception: pass
    if "error" in res:
        if updated or held: res = {"ok": 0, "failed": 0}
        else: return res
    for e in edits:
        p = os.path.join(os.path.dirname(e["src"]) if e.get("src") else CFG["dest"], e["new"])
        if not os.path.exists(p): continue
        try:
            if e.get("tags"): write_tags(p, e["tags"])
            if e.get("cover"): set_cover(p, base64.b64decode(e["cover"]))
        except Exception: pass
    pairs = list(rcmv)  # playlists: songs that belonged to a playlist follow their new name
    cand = [n_ for _, n_ in rcmv]
    for mv in moves:
        s_ = mv.get("src"); n_ = os.path.join(os.path.dirname(s_), mv.get("new", "")) if s_ else None
        if s_ and os.path.exists(n_): cand.append(n_)
        if s_ and os.path.exists(n_) and not os.path.exists(s_): pairs.append((s_, n_))
    moved = 0
    if CFG.get("move") and CFG.get("dest"):   # the dedicated folder chosen in the first-run question
        dd = os.path.abspath(CFG["dest"]); remap = {}
        for n_ in cand:
            try:
                if os.path.abspath(os.path.dirname(n_)) == dd or not os.path.exists(n_): continue
                os.makedirs(dd, exist_ok=True); t_ = os.path.join(dd, os.path.basename(n_))
                if os.path.exists(t_): continue          # never overwrite a song that is already there
                shutil.move(n_, t_); remap[n_] = t_; moved += 1
            except Exception: log_exc("move to the dedicated folder")
        done = {b for _, b in pairs}
        pairs = [(a, remap.get(b, b)) for a, b in pairs] + [(n_, t_) for n_, t_ in remap.items() if n_ not in done]
    res["moved"] = moved
    try: res["playlists"] = pl_remap(pairs)
    except Exception: res["playlists"] = []
    res["updated"] = updated; _cl.clear()
    return res


def cleaner():
    if "m" not in _cl:
        with CL_LOCK:
            mod = _load_cleaner(["--go"])
            counts = mod.scan_library()
            _cl.update(m=mod, idx=mod.ArtistIndex(counts), known=mod.load_known(counts), scan=[])
    return _cl

def state_songs(state):
    out = []
    for p in lib_files():
        try:
            if read_song(p).get("ma") == state: out.append(p)
        except Exception: pass
    return out

def review_list():
    if not cleaner_ok(): return {"error": "The cleaner is missing from the app file"}
    c = cleaner(); m = c["m"]; out = []
    for path in sorted(state_songs("now")):  # songs the cleaner wants you to look at right now
        f = os.path.basename(path); stem = os.path.splitext(f)[0]; o = {}
        try:
            for key, mode in (("y", "keep"), ("n", "drop")):
                kind, data, _ = m.decide(stem, c["known"], c["idx"], mode, path)
                o[key] = m.label(*data) if kind == "ok" else None
        except Exception: o = {"y": None, "n": None}
        out.append({"file": f, "path": path, "dir": "now", "y": o["y"], "n": o["n"], "why": ""})
    keep, moved = [], 0
    for it in out:  # no artist can be found either way: it becomes To review instead of being asked about
        if it["y"] is None and it["n"] is None: mark(it["path"], "review"); moved += 1
        else: keep.append(it)
    return {"items": keep, "moved": moved}

def review_answer(f, ans, d="now", text="", path=""):
    c = cleaner(); m = c["m"]
    if not path or not os.path.exists(path):
        hit = [p for p in state_songs("now") if os.path.basename(p) == f]
        if not hit: return {"error": "That song is no longer waiting"}
        path = hit[0]
    stem, ext = os.path.splitext(os.path.basename(path))
    if ans == "t":
        title, _, rest = text.strip().rpartition(" - ")
        names = [x.strip() for x in rest.split(",") if x.strip()]
        if not title.strip() or not names: return {"error": "Write it as Title - Artist"}
        artists, seen = [], set()
        for x in names:
            x = c["idx"].lookup(x)
            if x.lower() not in seen: seen.add(x.lower()); artists.append(x)
        data = (title.strip(), artists)
    else:
        kind, data, _ = m.decide(stem, c["known"], c["idx"], "keep" if ans == "y" else "drop", path)
        if kind != "ok": return {"error": "Can't use that option for this song"}
    folder = os.path.dirname(path); before = set(os.listdir(folder))
    if not m.finish(path, data[0], data[1], ext, c["known"], c["scan"]):
        mark(path, "review"); return {"error": "A song with that name already exists, so it was put in To review"}
    newf = sorted(set(os.listdir(folder)) - before)
    try: pl_remap([(path, os.path.join(folder, f2)) for f2 in newf])
    except Exception: pass
    return {"ok": 1}

def review_skip(paths):
    for p in paths:
        if os.path.exists(p): mark(p, "review")
    return {"ok": 1}

def review_retry(paths):
    """Take songs out of To review so the next quick rename looks at them again."""
    for p in paths:
        if os.path.exists(p) and song_state(p) == "review": mark(p, "")
    return {"ok": 1}

def review_done():
    c = cleaner()
    try:
        if c["scan"]: c["m"].run_scan(c["scan"]); c["scan"].clear()
    except Exception: pass
    return {"ok": 1}

def get_art(p):
    try:
        f = mutagen.File(p)
        if f is None: return None, None
        data = None
        if getattr(f, "pictures", None): data = f.pictures[0].data
        elif f.tags is not None:
            for k in list(f.tags.keys()):
                if str(k).startswith("APIC"): data = f.tags[k].data; break
            if data is None and "covr" in f.tags: data = bytes(f.tags["covr"][0])
        if not data: return None, None
        return data, "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    except Exception: return None, None

def set_cover(path, data):
    mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "mp3":
        from mutagen.id3 import ID3, APIC, ID3NoHeaderError
        try: t = ID3(path)
        except ID3NoHeaderError: t = ID3()
        t.delall("APIC"); t.add(APIC(encoding=3, mime=mime, type=3, desc="", data=data)); t.save(path, v2_version=3)
    elif ext in ("m4a", "mp4"):
        from mutagen.mp4 import MP4, MP4Cover
        f = MP4(path)
        f["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if mime.endswith("png") else MP4Cover.FORMAT_JPEG)]; f.save()
    elif ext == "flac":
        from mutagen.flac import FLAC, Picture
        f = FLAC(path); pic = Picture(); pic.type = 3; pic.mime = mime; pic.data = data
        f.clear_pictures(); f.add_picture(pic); f.save()
    else: raise ValueError("This file type can't hold a photo")

def ls_dirs(p):
    p = os.path.abspath(p or BASE)
    if not p.startswith("/storage") and not p.startswith("/tmp") or not os.path.isdir(p): p = BASE
    try: dirs = sorted(d for d in os.listdir(p) if os.path.isdir(os.path.join(p, d)) and not d.startswith("."))
    except Exception: dirs = []
    return {"path": p, "dirs": dirs}

FOLDER_KEYS = ("dest", "playlists")

def set_folder(key, path, move=False):
    """Folders the app uses (Done, Review Now, To review, Playlists): change the location or the name, remembered in the settings file."""
    path = str(path or "").strip(); old = eff_folders()[key]
    if not path:
        if key == "dest": return {"error": "The destination folder needs a path"}
        CFG[key] = ""; save_cfg(); _cl.clear(); return {"ok": 1, "path": eff_folders()[key]}
    path = os.path.abspath(os.path.expanduser(path))
    if os.path.abspath(old) == path: return {"ok": 1, "path": path}
    moved = False
    try:
        if move and os.path.isdir(old) and not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True); shutil.move(old, path); moved = True
        os.makedirs(path, exist_ok=True)
    except Exception as e: return {"error": str(e)}
    CFG[key] = path
    if moved or key == "dest":  # the folder was renamed, moved or replaced: scan lists that pointed at it follow
        fix = lambda p: path + p[len(old):] if p == old or p.startswith(old + os.sep) else p
        CFG["folders"] = [fix(p) for p in CFG.get("folders", [])]; CFG["active"] = [fix(p) for p in CFG.get("active", [])]
        if CFG["active"]: CFG["scan"] = CFG["active"][0]
    save_cfg(); _cl.clear()
    return {"ok": 1, "path": path}

def set_dir(which, path, move=False):
    if which in FOLDER_KEYS: return set_folder(which, path, move)
    else:
        if path not in CFG["folders"]: CFG["folders"].append(path)
        if path not in CFG["active"]: CFG["active"].append(path)
        CFG["scan"] = CFG["active"][0]
    save_cfg(); _cl.clear()

def finish_setup(move, path="", name=""):
    """The first-run question: move songs to a dedicated folder after renaming them (off by default)."""
    if move:
        if not path:
            name = re.sub(r'[\\/:*?"<>|]', "", str(name or "")).strip() or "Renamed songs"
            path = os.path.join(MUSIC_DIR, name)
        path = os.path.abspath(os.path.expanduser(str(path)))
        try: os.makedirs(path, exist_ok=True)
        except Exception as e: return {"error": str(e)}
        if not CFG.get("playlists"): CFG["playlists"] = pl_dir()      # the playlists stay where they are
        CFG["dest"] = path; CFG["move"] = 1
        inside = any(path == a or path.startswith(a.rstrip(os.sep) + os.sep) for a in CFG.get("active", []))
        if not inside:                                                  # make sure the songs that are moved there are shown
            if path not in CFG["folders"]: CFG["folders"].append(path)
            if path not in CFG["active"]: CFG["active"].append(path)
    else:
        CFG["move"] = 0
    CFG["setup"] = 1; save_cfg(); _cl.clear()
    return {"ok": 1, "path": CFG["dest"], "move": CFG["move"]}

def pick(which):
    uri = bridge_pick_uri()
    p = uri_to_path(uri) if uri else None
    if not p: return {"error": "No folder chosen"}
    r2 = set_dir(which, p)
    if isinstance(r2, dict) and r2.get("error"): return r2
    return {"path": p}


def recheck():
    """Songs the app renamed before: do name, title and artist still line up? Only the ones that do not are listed."""
    c = cleaner(); m = c["m"]; out = []; seen = set()
    for p in lib_files():
        fn = os.path.basename(p)
        if p in seen or not fn.lower().endswith(m.EXTS): continue
        seen.add(p)
        if song_state(p) != "1": continue
        stem, ext = os.path.splitext(fn)
        kind, data, _ = m.decide(stem, c["known"], c["idx"], "auto", p)
        if kind != "ok": continue
        label = m.label(*data); artist = data[1][0] if data[1] else ""
        inf = read_song(p)
        if stem == label and inf["title"] == label and inf["artist"] == artist: continue
        out.append({"old": fn, "new": label + ext, "title": label, "artist": artist, "album": inf["album"], "genre": inf["genre"], "year": inf["year"],
                    "track": inf["track"], "len": inf["len"], "format": ext[1:].upper(), "size": inf["size"], "src": p, "recheck": True})
    return out

def plan():
    if not cleaner_ok(): return {"error": "The cleaner is missing from the app file"}
    items, review, rev = [], 0, []
    for sd in sources():
        r = run_cleaner(sd, [])
        if r.returncode != 0: return {"error": "The cleaner stopped with an error:\n" + "\n".join((r.stdout + r.stderr).strip().splitlines()[-6:])}
        srcmap = {}
        for root, _, files in os.walk(sd):
            for fn in files: srcmap.setdefault(fn, os.path.join(root, fn))
        for line in r.stdout.splitlines():
            m = re.match(r"^OK\s+(.*)  ->  (.*)$", line)
            if m:
                new = m.group(2).strip(); stem, ext = os.path.splitext(new)
                _, _, artist = stem.rpartition(" - "); artist = artist.split(", ")[0].strip()
                it = {"old": m.group(1).strip(), "new": new, "title": stem, "artist": artist, "album": "", "genre": "", "year": "", "track": "", "len": "", "format": ext[1:].upper(), "size": ""}
                sp = srcmap.get(it["old"])
                if sp:
                    try:
                        inf = read_song(sp); it.update(src=sp, album=inf["album"], genre=inf["genre"], year=inf["year"], track=inf["track"], len=inf["len"], size=inf["size"])
                    except Exception: it["src"] = sp
                items.append(it)
            elif line.startswith("REVIEW"):
                review += 1
                mm = re.match(r"^(REVIEW NOW|REVIEW)\s+(.*?)\s+\((.*)\)\s*$", line)
                if mm and mm.group(1) == "REVIEW": rev.append({"file": mm.group(2), "path": srcmap.get(mm.group(2), ""), "why": mm.group(3)})
    try: items += recheck()
    except Exception: pass
    return {"items": items, "review": review, "rev": rev}

# ---------------------------------------------------------------- playlists
PL_FILE = APP_DIR + "/playlists.json"
PL = {"lists": []}          # each: {name, songs[path or "?entry"], file, mt, dirty}
PL_LOCK = threading.RLock()
SYNC = {"running": False, "ver": 0, "changes": {}}
SNAP = []
PL_EXT = (".m3u", ".m3u8")

TAGC_FILE = APP_DIR + "/tag_cache.json"; TAGC = {}; TAGC_DIRTY = [False]

def tagc_load():
    try: d = json.load(open(TAGC_FILE, encoding="utf-8"))
    except Exception: d = {}
    TAGC.clear(); TAGC.update({p: e for p, e in d.items() if isinstance(e, dict) and "sig" in e and "d" in e and os.path.exists(p)})

def tagc_save():
    if not TAGC_DIRTY[0]: return
    ensure_dirs()
    try:
        tmp = TAGC_FILE + ".tmp"; json.dump(TAGC, open(tmp, "w", encoding="utf-8"), ensure_ascii=False); os.replace(tmp, TAGC_FILE); TAGC_DIRTY[0] = False
    except Exception: pass

def read_song(p):
    """Tags are read once per file version and remembered, so reopening the app is fast."""
    try: st = os.stat(p); sig = [st.st_mtime_ns, st.st_size]
    except OSError: return _read_song_raw(p)
    e = TAGC.get(p)
    if e and e["sig"] == sig: return dict(e["d"])
    d = _read_song_raw(p)
    try: json.dumps(d); TAGC[p] = {"sig": sig, "d": d}; TAGC_DIRTY[0] = True
    except Exception: pass
    return d

def scan(folder=None):
    r = _scan_raw(folder); tagc_save(); return r

def pl_dir(): return CFG.get("playlists") or os.path.join(CFG["dest"], "playlists")

def pl_load():
    try: d = json.load(open(PL_FILE, encoding="utf-8"))
    except Exception: d = {}
    PL["lists"] = [l for l in d.get("lists", []) if isinstance(l, dict) and l.get("name")]
    for l in PL["lists"]:
        l.setdefault("songs", []); l.setdefault("file", None); l.setdefault("mt", 0); l.setdefault("dirty", False)

def pl_store():
    ensure_dirs()
    tmp = PL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(PL, f, ensure_ascii=False)
    os.replace(tmp, PL_FILE)

def _nz(s):
    s = unicodedata.normalize("NFD", str(s or "")).lower().replace("\u03c2", "\u03c3")
    return "".join(c for c in s if not unicodedata.combining(c))
def pnorm(s): return re.sub(r"[\W_]+", "", _nz(s))
def pkey(s): return "".join(sorted(re.findall(r"[^\W_]+", _nz(s))))

def lib_files():
    """Every song file the app knows about (fast: names only, no tags)."""
    skip = {os.path.abspath(APP_DIR), os.path.abspath(pl_dir())}
    bases = []
    for x in actives() + [CFG["dest"]]:
        a = os.path.abspath(x)
        if os.path.isdir(a) and a not in bases: bases.append(a)
    out, seen = [], set()
    for base in bases:
        for dp, dn, files in os.walk(base):
            dn[:] = [d for d in dn if not d.startswith(".") and os.path.abspath(os.path.join(dp, d)) not in skip]
            for fn in files:
                if fn.rsplit(".", 1)[-1].lower() in CFG["types"]:
                    p = os.path.join(dp, fn)
                    if p not in seen: seen.add(p); out.append(p)
    return out

def lib_index():
    files = lib_files(); I = {"base": {}, "norm": {}, "key": {}, "n": len(files)}
    for p in files:
        fn = os.path.basename(p); stem = os.path.splitext(fn)[0]
        I["base"].setdefault(fn.lower(), p)
        if pnorm(stem): I["norm"].setdefault(pnorm(stem), p)
        if pkey(stem): I["key"].setdefault(pkey(stem), p)
    return I

def pl_resolve(entry, base_dir, I):
    e = entry.strip().replace("\\", "/")
    if e.startswith("file://"): e = urllib.parse.unquote(e[7:])
    c = e if os.path.isabs(e) else os.path.normpath(os.path.join(base_dir, e))
    if os.path.isfile(c): return c
    fn = os.path.basename(e); stem = os.path.splitext(fn)[0]
    return I["base"].get(fn.lower()) or (I["norm"].get(pnorm(stem)) if pnorm(stem) else None) or (I["key"].get(pkey(stem)) if pkey(stem) else None)

def m3u_parse(text):
    out = []
    for ln in str(text).replace("\ufeff", "").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"): out.append(ln)
    return out

def m3u_read(path):
    raw = open(path, "rb").read()
    try: return raw.decode("utf-8-sig")
    except UnicodeDecodeError: return raw.decode("latin-1")

def pl_songs_from(entries, base_dir, I):
    return [(pl_resolve(e, base_dir, I) or "?" + e) for e in entries]

def m3u_text(songs):
    d = pl_dir(); lines = ["#EXTM3U"]
    for s in songs:
        if s.startswith("?"): lines.append(s[1:]); continue
        try: r = os.path.relpath(s, d)
        except ValueError: r = s
        lines.append(r.replace(os.sep, "/"))
    return "\n".join(lines) + "\n"

def pl_fname(name):
    n = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name)).strip().strip(".")
    return (n or "Playlist") + ".m3u"

def pl_uniq(name, taken):
    low = {x.lower() for x in taken}
    if name.lower() not in low: return name
    n = 2
    while "%s (%d)" % (name, n) in taken or ("%s (%d)" % (name, n)).lower() in low: n += 1
    return "%s (%d)" % (name, n)

def pl_sim(a, b):
    ka = [os.path.basename(x.lstrip("?")).lower() for x in a]; kb = [os.path.basename(x.lstrip("?")).lower() for x in b]
    if not ka or not kb: return 0.0
    return difflib.SequenceMatcher(None, ka, kb, autojunk=False).ratio()

def pl_sync():
    """Mirror of the .m3u files Samsung Music exported into <dest>/playlists. Holds PL_LOCK: edits made meanwhile wait and are applied on top."""
    global SNAP
    with PL_LOCK:
        ch = {"added": [], "removed": [], "updated": [], "renamed": []}
        SNAP = copy.deepcopy(PL["lists"])
        try:
            d = pl_dir()
            try: os.makedirs(d, exist_ok=True)
            except Exception: pass
            if os.path.isdir(d):
                I = lib_index(); L = PL["lists"]; parsed = {}
                for fn in sorted(f for f in os.listdir(d) if f.lower().endswith(PL_EXT) and os.path.isfile(os.path.join(d, f))):
                    p = os.path.join(d, fn)
                    try: parsed[fn] = {"mt": os.path.getmtime(p), "songs": pl_songs_from(m3u_parse(m3u_read(p)), d, I)}
                    except Exception: continue
                linked = {}
                for l in L:
                    if l.get("file") and l["file"] in parsed: linked[l["file"]] = l
                for fn in parsed:                      # app-made list that Samsung now exported under the same name
                    if fn in linked: continue
                    stem = os.path.splitext(fn)[0].lower(); used = {id(x) for x in linked.values()}
                    for l in L:
                        if not l.get("file") and l["name"].lower() == stem and id(l) not in used:
                            l["file"] = fn; linked[fn] = l; break
                for fn, l in linked.items():           # changes made outside the app
                    pf = parsed[fn]
                    if abs(pf["mt"] - l.get("mt", 0)) > 1 and not l.get("dirty"):
                        if pf["songs"] != l["songs"]: l["songs"] = pf["songs"]; ch["updated"].append(l["name"])
                        l["mt"] = pf["mt"]
                for fn in list(parsed):                # files nobody owns yet: a renamed playlist, or a new one
                    if fn in linked: continue
                    pf = parsed[fn]; name = os.path.splitext(fn)[0]; best, bs = None, 0.0
                    for l in L:
                        if not l.get("file") or l["name"] == name: continue
                        s = pl_sim(l["songs"], pf["songs"])
                        gone = l["file"] not in parsed
                        older = (not gone) and parsed[l["file"]]["mt"] < pf["mt"]
                        if s >= 0.8 and s > bs and (gone or older): best, bs = l, s
                    if best is not None:
                        old = best["file"]
                        if old in parsed:              # the old file is still there: park it instead of deleting it
                            park = os.path.join(d, ".replaced"); os.makedirs(park, exist_ok=True)
                            try: os.replace(os.path.join(d, old), os.path.join(park, old))
                            except Exception: pass
                            parsed.pop(old, None); linked.pop(old, None)
                        ch["renamed"].append([best["name"], name])
                        best["name"] = pl_uniq(name, [x["name"] for x in L if x is not best]); best["file"] = fn; best["mt"] = pf["mt"]
                        if not best.get("dirty"): best["songs"] = pf["songs"]
                        linked[fn] = best
                    else:
                        nm = pl_uniq(name, [x["name"] for x in L])
                        l = {"name": nm, "songs": pf["songs"], "file": fn, "mt": pf["mt"], "dirty": False}
                        L.append(l); linked[fn] = l; ch["added"].append(nm)
                used = {id(x) for x in linked.values()}
                for l in list(L):                      # file is gone: the playlist was deleted
                    if l.get("file") and id(l) not in used: L.remove(l); ch["removed"].append(l["name"])
                if I["n"]:                             # songs that moved or were deleted
                    rev = []
                    for l in L:
                        new, changed = [], False
                        for s in l["songs"]:
                            if s.startswith("?") or os.path.isfile(s): new.append(s); continue
                            q = pl_resolve(s, os.path.dirname(s), I)
                            if not q:
                                for rd in rev:
                                    if os.path.isfile(os.path.join(rd, os.path.basename(s))): q = os.path.join(rd, os.path.basename(s)); break
                            if q: new.append(q); changed = True
                            elif os.path.isdir(os.path.dirname(s)): changed = True          # the song was deleted
                            else: new.append(s)                                                # folder not reachable right now: leave it
                        if changed:
                            l["songs"] = new
                            if l.get("file"): l["dirty"] = True
                            if l["name"] not in ch["updated"]: ch["updated"].append(l["name"])
            for l in list(PL["lists"]):          # lists changed behind the scenes (songs renamed or deleted): rewrite their files
                if l.get("dirty"):
                    try: pl_api_write(l["name"])
                    except Exception: pass
            pl_store()
        except Exception as e:
            ch["error"] = str(e)
        finally:
            SYNC.update(running=False, ver=SYNC["ver"] + 1, changes=ch)

def pl_sync_start():
    if SYNC["running"]: return False
    SYNC["running"] = True
    threading.Thread(target=pl_sync, daemon=True).start()
    return True

def pl_list():
    if SYNC["running"]: lists = SNAP
    else:
        with PL_LOCK: lists = copy.deepcopy(PL["lists"])
    return {"lists": lists, "running": SYNC["running"], "folder": pl_dir()}

def pl_find(name):
    for l in PL["lists"]:
        if l["name"] == name: return l

def pl_api_save(b):
    with PL_LOCK:
        orig, name, songs = b.get("orig"), str(b.get("name", "")).strip(), list(b.get("songs", []))
        l = pl_find(orig) if orig else None
        if orig and l is None: return {"gone": 1}
        if not name: return {"error": "Give the playlist a name"}
        if any(x["name"].lower() == name.lower() and x is not l for x in PL["lists"]): return {"error": "A playlist with that name already exists"}
        if l is None:
            l = {"name": name, "songs": songs, "file": None, "mt": 0, "dirty": True}; PL["lists"].append(l)
        else:
            if songs != l["songs"] or name != l["name"]:
                if l.get("file"): l["dirty"] = True
            l["name"], l["songs"] = name, songs
        pl_store()
        res = {"ok": 1, "name": name}
        try: res["file"] = pl_api_write(name).get("file")
        except Exception as e: res["file_error"] = str(e)
        return res

def pl_api_delete(name):
    with PL_LOCK:
        l = pl_find(name)
        if not l: return {"ok": 1}
        if l.get("file"):
            try: os.remove(os.path.join(pl_dir(), l["file"]))
            except Exception: pass
        PL["lists"].remove(l); pl_store()
        return {"ok": 1}

def pl_api_write(name):
    with PL_LOCK:
        l = pl_find(name)
        if not l: return {"gone": 1}
        ensure_dirs(); d = pl_dir(); os.makedirs(d, exist_ok=True)
        old = l.get("file")
        fn = old if old and os.path.splitext(old)[0] == l["name"] else pl_fname(l["name"])
        path = os.path.join(d, fn)
        with open(path, "w", encoding="utf-8", newline="\n") as f: f.write(m3u_text(l["songs"]))
        if old and old != fn:
            try: os.remove(os.path.join(d, old))
            except Exception: pass
        l["file"], l["mt"], l["dirty"] = fn, os.path.getmtime(path), False
        pl_store()
        return {"ok": 1, "file": fn}

def pl_export_bytes(names):
    with PL_LOCK:
        ls_ = [pl_find(n) for n in names]; ls_ = [l for l in ls_ if l]
        if not ls_: return None, None, None
        for l in ls_: l["dirty"] = False
        pl_store()
        if len(ls_) == 1: return m3u_text(ls_[0]["songs"]).encode("utf-8"), "audio/x-mpegurl", pl_fname(ls_[0]["name"])
        buf = io.BytesIO(); used = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for l in ls_:
                fn = pl_fname(l["name"]); n = 2
                while fn in used: fn = pl_fname("%s (%d)" % (l["name"], n)); n += 1
                used.add(fn); z.writestr(fn, m3u_text(l["songs"]))
        return buf.getvalue(), "application/zip", "Playlists.zip"

def pl_pick():
    uri = bridge_pick_uri()
    p = uri_to_path(uri) if uri else None
    if not p: return {"error": "No folder chosen"}
    try: files = sorted(f for f in os.listdir(p) if f.lower().endswith(PL_EXT) and os.path.isfile(os.path.join(p, f)))
    except Exception as e: return {"error": str(e)}
    return {"path": p, "files": files}

def pl_import(files, commit):
    I = lib_index(); out = []
    for f in files:
        base = pl_dir()
        if f.get("path"):
            try: text = m3u_read(f["path"])
            except Exception as e: return {"error": str(e)}
            base = os.path.dirname(f["path"]); f = {"name": os.path.basename(f["path"]), "text": text}
        name = os.path.splitext(os.path.basename(str(f.get("name") or "Playlist")))[0] or "Playlist"
        songs = pl_songs_from(m3u_parse(f.get("text", "")), base, I)
        miss = [s[1:] for s in songs if s.startswith("?")]
        out.append({"name": name, "total": len(songs), "found": len(songs) - len(miss), "missing": miss[:60], "songs": songs})
    if commit:
        with PL_LOCK:
            for it in out:
                it["name"] = pl_uniq(it["name"], [x["name"] for x in PL["lists"]])
                PL["lists"].append({"name": it["name"], "songs": it["songs"], "file": None, "mt": 0, "dirty": True})
            pl_store()
            for it in out:
                try: pl_api_write(it["name"])
                except Exception: pass
    for it in out: it.pop("songs", None)
    return {"items": out}

def pl_affected(paths):
    ps = {p for p in paths if p}
    with PL_LOCK:
        return [l["name"] for l in PL["lists"] if any(s in ps for s in l["songs"])]

def pl_remap(pairs):
    """Songs were renamed or moved: point every playlist at the new location."""
    pairs = [(a, b) for a, b in pairs if a and b and a != b]
    if not pairs: return []
    full = dict(pairs); base = {os.path.basename(a): b for a, b in pairs}; hit = []
    with PL_LOCK:
        for l in PL["lists"]:
            ch, out = False, []
            for s in l["songs"]:
                if s in full: s = full[s]; ch = True
                elif not s.startswith("?") and not os.path.exists(s) and os.path.basename(s) in base: s = base[os.path.basename(s)]; ch = True
                out.append(s)
            if ch:
                l["songs"] = out; hit.append(l["name"])
                if l.get("file"): l["dirty"] = True
        if hit: pl_store()
        for n in hit:
            try: pl_api_write(n)
            except Exception: pass
    return hit

def http_json(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "MusicApp/1.0 (personal)"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode("utf-8"))

def sim_lastfm(title, artist, key):
    q = urllib.parse.urlencode({"method": "track.getsimilar", "artist": artist, "track": title, "api_key": key, "format": "json", "limit": 60, "autocorrect": 1})
    d = http_json("https://ws.audioscrobbler.com/2.0/?" + q)
    if d.get("error"): raise RuntimeError(d.get("message", "Last.fm error"))
    return [(t.get("name", ""), (t.get("artist") or {}).get("name", "")) for t in (d.get("similartracks") or {}).get("track", []) if t.get("name")]

def deezer_seed(title, artist):
    q = ('track:"%s" artist:"%s"' % (title, artist)) if artist else title
    d = http_json("https://api.deezer.com/search?" + urllib.parse.urlencode({"q": q, "limit": 1}))
    data = d.get("data") or []
    if not data and artist: data = (http_json("https://api.deezer.com/search?" + urllib.parse.urlencode({"q": title + " " + artist, "limit": 1})).get("data") or [])
    return data[0] if data else None

def sim_deezer(seed):
    aid = seed["artist"]["id"]; out = []
    try:
        for x in (http_json("https://api.deezer.com/artist/%d/radio" % aid).get("data") or []): out.append((x.get("title", ""), (x.get("artist") or {}).get("name", "")))
    except Exception: pass
    def top(a):
        try: return [(x.get("title", ""), (x.get("artist") or {}).get("name", "")) for x in (http_json("https://api.deezer.com/artist/%d/top?limit=5" % a["id"]).get("data") or [])]
        except Exception: return []
    try:
        rel = (http_json("https://api.deezer.com/artist/%d/related" % aid).get("data") or [])[:8]
        with cf.ThreadPoolExecutor(6) as ex:
            for r in ex.map(top, rel): out.extend(r)
    except Exception: pass
    return [o for o in out if o[0]]

def sim_lastfm_artists(artist, key):
    d = http_json("https://ws.audioscrobbler.com/2.0/?" + urllib.parse.urlencode({"method": "artist.getsimilar", "artist": artist, "api_key": key, "format": "json", "limit": 8, "autocorrect": 1}))
    if d.get("error"): raise RuntimeError(d.get("message", "Last.fm error"))
    arts = [a.get("name") for a in (d.get("similarartists") or {}).get("artist", []) if a.get("name")]
    def top(a):
        try:
            t = http_json("https://ws.audioscrobbler.com/2.0/?" + urllib.parse.urlencode({"method": "artist.gettoptracks", "artist": a, "api_key": key, "format": "json", "limit": 4, "autocorrect": 1}))
            return [(x.get("name", ""), a) for x in (t.get("toptracks") or {}).get("track", []) if x.get("name")]
        except Exception: return []
    out = []
    with cf.ThreadPoolExecutor(6) as ex:
        for r in ex.map(top, arts): out.extend(r)
    return out

def sim_merge(sources, seed):
    score, info = {}, {}
    sk = pnorm(seed[0])
    for lst in sources:
        for r, (t, a) in enumerate(lst):
            k = pnorm(t) + "|" + pnorm(a)
            if pnorm(t) == sk and sk: continue
            score[k] = score.get(k, 0) + 1.0 / (r + 1) + 0.5; info.setdefault(k, (t, a))
    keys = sorted(score, key=lambda k: (-score[k], info[k][0].lower()))
    return [{"t": info[k][0], "a": info[k][1]} for k in keys[:200]]

def pl_similar(title, artist):
    title, artist = str(title).strip(), str(artist).strip()
    if not title: return {"error": "Enter a song title"}
    srcs, names, errs, seed, found = [], [], [], None, (title, artist)
    try:
        seed = deezer_seed(title, artist)
        if seed: found = (seed.get("title", title), seed["artist"]["name"])
    except Exception as e: errs.append("Deezer: " + str(e))
    key = (CFG.get("lastfm") or "").strip(); tasks = {}
    with cf.ThreadPoolExecutor(4) as ex:   # every source is asked at the same time
        if key and found[1]:
            tasks["Last.fm songs"] = ex.submit(sim_lastfm, found[0], found[1], key)
            tasks["Last.fm artists"] = ex.submit(sim_lastfm_artists, found[1], key)
        if seed: tasks["Deezer"] = ex.submit(sim_deezer, seed)
        for name, f in tasks.items():
            try: r = f.result(timeout=45)
            except Exception as e: errs.append(name + ": " + str(e)); continue
            if r: srcs.append(r); names.append(name)
    if not srcs:
        return {"error": "Couldn't get similar songs." + (" " + "; ".join(errs) if errs else " The song wasn't found online, or the phone is offline.")}
    return {"items": sim_merge(srcs, found), "found": {"t": found[0], "a": found[1]}, "sources": names, "key": bool(key)}

def pl_route(path, b):
    if path == "/api/pl_sync": return {"started": pl_sync_start()}
    if path == "/api/pl_save": return pl_api_save(b)
    if path == "/api/pl_delete": return pl_api_delete(b.get("name"))
    if path == "/api/pl_write": return pl_api_write(b.get("name"))
    if path == "/api/pl_pick": return pl_pick()
    if path == "/api/pl_import": return pl_import(b.get("files", []), b.get("commit"))
    if path == "/api/pl_similar": return pl_similar(b.get("title", ""), b.get("artist", ""))
    return {}

def icon_png(n):
    """The app icon as a PNG, drawn here so no image file is needed."""
    import zlib, struct, math
    bg, blue = (21, 26, 35), (56, 160, 255)
    rows = []
    for y in range(n):
        row = bytearray([0])
        for x in range(n):
            u, v = x / n, y / n; c = bg
            if (u - .5) ** 2 + (v - .5) ** 2 < .27 ** 2:
                c = blue
                head = ((u - .445) / .085) ** 2 + ((v - .665) / .062) ** 2 < 1
                stem = .50 <= u <= .545 and .33 <= v <= .665
                flag = .50 <= u <= .66 and .33 <= v <= .41 + (u - .50) * .4
                if head or stem or flag: c = bg
            row += bytes(c)
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0)) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")

def install_shortcuts():
    """Termux:Boot starts the app when the phone starts; Termux:Widget gives a button that opens it."""
    me = os.path.join(APP_DIR, "music_app.py"); me = me if os.path.exists(me) else os.path.abspath(__file__)
    start = ("#!/data/data/com.termux/files/usr/bin/sh\ntermux-wake-lock\n"
             "cd \"%s\"\npgrep -f \"music_app[.]py\" >/dev/null 2>&1 || nohup python \"%s\" --no-open >> \"%s/app.log\" 2>&1 &\n" % (APP_DIR, me, APP_DIR))
    out = []
    for path, extra in ((HOME + "/.termux/boot/music_app.sh", ""), (HOME + "/.shortcuts/tasks/Music.sh", "sleep 3\ntermux-open-url http://localhost:8765\n")):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "w").write(start + extra); os.chmod(path, 0o755); out.append(path)
        except Exception as e: print("Could not write", path, e)
    return out

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, obj, code=200, ctype="application/json", cookie=None):
        b = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
        if cookie: self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def authed(self):
        return bool(TOKEN) and ("musicapp_t=" + TOKEN) in [c.strip() for c in self.headers.get("Cookie", "").split(";")]
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/" and TOKEN and urllib.parse.parse_qs(u.query).get("t", [""])[0] == TOKEN:
            return self.send(PAGE, ctype="text/html", cookie="musicapp_t=%s; Path=/; HttpOnly; SameSite=Strict" % TOKEN)
        if not self.authed(): return self.send({"error": "forbidden"}, 403)
        try: self._get()
        except Exception as e: self.send(err_obj(e, self.path), 500)
    def _get(self):
        if self.path.startswith("/api/art"):
            data, mime = get_art(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("p", [""])[0])
            if not data: return self.send({}, 404)
            self.send_response(200); self.send_header("Content-Type", mime); self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
        if self.path == "/": self.send(PAGE, ctype="text/html")
        elif self.path == "/manifest.json":
            self.send({"name": "Music", "short_name": "Music", "id": "/", "start_url": "/", "scope": "/", "display": "standalone", "orientation": "portrait",
                       "background_color": "#151a23", "theme_color": "#151a23",
                       "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                                 {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                                 {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}, ctype="application/manifest+json")
        elif self.path in ("/icon-192.png", "/icon-512.png"):
            data = icon_png(192 if "192" in self.path else 512)
            self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        elif self.path == "/sw.js":
            self.send("self.addEventListener('install',e=>self.skipWaiting());self.addEventListener('activate',e=>self.clients.claim());self.addEventListener('fetch',e=>{});", ctype="application/javascript")
        elif self.path == "/icon.svg":
            self.send('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect width="96" height="96" rx="22" fill="#151a23"/><circle cx="48" cy="48" r="26" fill="#38a0ff"/><path d="M42 36v22a6 6 0 1 0 4 5V44h10v-8z" fill="#151a23"/></svg>', ctype="image/svg+xml")
        elif self.path.startswith("/api/songs"): self.send(scan(CFG["dest"] if "f=dest" in self.path else None))
        elif self.path.startswith("/api/ls"): self.send(ls_dirs(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("path", [""])[0]))
        elif self.path == "/api/settings": self.send({**CFG, "scan": actives()[0], "all": ALL_TYPES, "eff": {**eff_folders(), "app": APP_DIR}})
        elif self.path.startswith("/api/playlists"): self.send(pl_list())
        elif self.path.startswith("/api/pl_status"): self.send({"running": SYNC["running"], "ver": SYNC["ver"], "changes": SYNC["changes"]})
        elif self.path.startswith("/api/pl_file") or self.path.startswith("/api/pl_zip"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            names = [q.get("name", [""])[0]] if "pl_file" in self.path else json.loads(q.get("names", ["[]"])[0])
            data, ct, fn = pl_export_bytes(names)
            if data is None: return self.send({}, 404)
            self.send_response(200); self.send_header("Content-Type", ct)
            self.send_header("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (re.sub(r'[^\x20-\x7e]', "_", fn), urllib.parse.quote(fn)))
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        else: self.send({}, 404)
    def do_POST(self):
        if not self.authed(): return self.send({"error": "forbidden"}, 403)
        n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/log":
            log("Screen error: " + str(body.get("msg", ""))[:4000]); return self.send({"ok": 1})
        ensure_dirs()
        if self.path.startswith("/api/pl_"):  # playlists have their own lock so a running sync never blocks the rest of the app
            try: self.send(pl_route(self.path, body))
            except Exception as e: self.send(err_obj(e, self.path))
            return
        with LOCK:
            try:
                if self.path == "/api/tags": write_tags(body["path"], body["tags"]); self.send({"ok": 1})
                elif self.path == "/api/tags_bulk":
                    for it in body["items"]: write_tags(it["path"], it["tags"])
                    self.send({"ok": 1})
                elif self.path == "/api/settings":
                    for k in ("types", "folders", "active", "lastfm"):
                        if k in body: CFG[k] = body[k]
                    if CFG["active"]: CFG["scan"] = CFG["active"][0]
                    save_cfg(); _cl.clear(); self.send({"ok": 1})
                elif self.path == "/api/pick": self.send(pick(body["which"]))
                elif self.path == "/api/pick_path":
                    uri = bridge_pick_uri(); p = uri_to_path(uri) if uri else None
                    self.send({"path": p} if p else {"error": "No folder chosen"})
                elif self.path == "/api/setup": self.send(finish_setup(body.get("move"), body.get("path", ""), body.get("name", "")))
                elif self.path == "/api/mark": mark(body["path"], body.get("state", "1")); _cl.clear(); self.send({"ok": 1})
                elif self.path == "/api/rename_plan": self.send(plan())
                elif self.path == "/api/review_list": self.send(review_list())
                elif self.path == "/api/review_answer": self.send(review_answer(body["file"], body["ans"], body.get("dir", "now"), body.get("text", ""), body.get("path", "")))
                elif self.path == "/api/review_skip": self.send(review_skip(body.get("paths", [])))
                elif self.path == "/api/review_retry": self.send(review_retry(body.get("paths", [])))
                elif self.path == "/api/review_done": self.send(review_done())
                elif self.path == "/api/rename_apply": self.send(apply_edits(body.get("edits", []), set(body.get("skips", [])), body.get("rechecks", []), body.get("moves", [])))
                elif self.path == "/api/cover": set_cover(body["path"], base64.b64decode(body["data"])); self.send({"ok": 1})
                elif self.path == "/api/setdir":
                    r = set_dir(body["which"], body["path"], body.get("move")); self.send(r if isinstance(r, dict) else {"ok": 1})
                else: self.send({}, 404)
            except Exception as e: self.send(err_obj(e, self.path))

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><link rel="icon" href="/icon.svg"><meta name="theme-color" content="#151a23"><title>Music</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;background:#151a23}
.ph{position:relative;container-type:inline-size;width:100%;height:100dvh;background:#151a23;overflow:hidden;color:#e8ecf3;font-family:Roboto,"Segoe UI",system-ui,sans-serif;display:flex;flex-direction:column}
.ph button{background:none;border:none;color:inherit;font:inherit;cursor:pointer}
.hw{overflow:hidden;max-height:130px;transition:max-height .25s,opacity .2s;flex:none}.hw.h{max-height:0;opacity:0}
.tabs{display:flex;gap:26px;white-space:nowrap;padding:16px 18px 6px;flex:none;align-items:baseline;overflow-x:auto;scrollbar-width:none;touch-action:pan-x}.tabs::-webkit-scrollbar{display:none}
.tabs span{font-size:19px;color:#8a93a5;cursor:pointer;flex:none}.tabs span:first-child{margin-left:auto}.tabs span:last-child{margin-right:auto}.tabs .on{font-size:26px;color:#fff;font-weight:500}
.sr{display:flex;align-items:center;gap:8px;background:#1b2740;border-radius:24px;padding:0 16px;margin:6px auto 0;width:min(88%,330px);flex:none;color:#8fa6c4}
.sr input{flex:1;background:none;border:none;outline:none;color:#dbe6f5;font-size:14px;padding:10px 0;min-width:0}.sr input::placeholder{color:#8fa6c4}
.srt{display:flex;align-items:center;gap:8px;padding:8px 18px;font-size:13px;color:#8a93a5;flex:none}
.srt button{display:flex;align-items:center;gap:4px;background:#1c2230;border-radius:12px;padding:2px 10px;font-size:13px;line-height:18px;color:#8a93a5}
.ls,.pl,.pn{overflow-y:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch}
.ls{flex:1;min-height:0;padding:8px 18px 160px 10px;user-select:none}
.r{display:flex;gap:12px;align-items:center;padding:8px 6px;border-radius:12px;cursor:pointer;user-select:none}
.r.sel,.tk.sel{background:rgba(56,160,255,.29);border-radius:12px}
.art{position:relative;width:44px;height:44px;border-radius:10px;background:#2a3140;display:flex;align-items:center;justify-content:center;color:#cfd6e4;flex:none;overflow:hidden}
.art img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.art.on:after{content:"";position:absolute;inset:0;border-radius:inherit;background:rgba(56,160,255,.55)}
.tk2{position:absolute;color:#fff;z-index:1;display:flex}
.art.big{width:64px;height:64px;border-radius:14px}
.t{font-size:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.s{font-size:13px;color:#8a93a5}
.fab{position:fixed;right:16px;bottom:calc(16px + env(safe-area-inset-bottom));z-index:3;cursor:pointer}
.mn{position:fixed;max-height:68dvh;overflow-y:auto;right:16px;bottom:84px;background:#232a3a;border-radius:12px;padding:6px;z-index:7;display:none}
.mi{display:flex;gap:10px;align-items:center;padding:10px 14px;font-size:15px;cursor:pointer;white-space:nowrap}
.pg{position:absolute;inset:0;background:#151a23;z-index:4;display:none;flex-direction:column}
.hd{display:flex;align-items:center;gap:14px;padding:16px 16px 8px;flex:none}.bk{cursor:pointer;display:flex;padding:4px}.pt{font-size:24px;font-weight:500}
.pl{flex:1;min-height:0;padding-bottom:30px}
.ab{display:flex;gap:16px;align-items:center;padding:12px 16px}
.tk{display:flex;align-items:center;gap:6px;padding:12px 16px 12px 6px;border-radius:12px;cursor:pointer}
.nm{width:56px;text-align:center;font-size:17px;flex:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.wrap{white-space:normal!important;overflow:visible!important;text-overflow:clip!important;word-break:break-word}.du{font-size:13px;color:#8a93a5}
.cv{position:relative;width:150px;height:150px;border-radius:18px;background:#2a3140;margin:8px auto 14px;display:flex;align-items:center;justify-content:center;color:#cfd6e4;overflow:hidden}
.cv img,.pa img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.an{text-align:center;font-size:22px;padding:0 16px}.aa{text-align:center;font-size:15px;color:#cfd6e4;margin-top:6px}
.pn{position:fixed;top:0;right:0;bottom:0;width:54%;background:#1d2331;border-left:.5px solid #2c3446;padding:0 14px 14px;z-index:6;display:none}
.pa{position:relative;width:calc(100% + 28px);aspect-ratio:1;border-radius:0 0 14px 14px;margin:0 -14px 12px;background:#2a3140;display:flex;align-items:center;justify-content:center;color:#cfd6e4;cursor:pointer;overflow:hidden}
.k{font-size:11px;color:#8a93a5;margin-top:12px}
.v{outline:none;caret-color:#38a0ff;font-size:15px;min-height:20px;word-break:break-word}
.v.hl{background:rgba(56,160,255,.2);border-radius:8px;padding:6px}
.tl{font-size:17px;font-weight:500}
.v:empty:before{content:"-";color:#8a93a5}
.bar{position:fixed;right:0;bottom:0;width:54%;display:none;gap:10px;padding:10px 12px;background:#1d2331;border-top:.5px solid #2c3446;border-left:.5px solid #2c3446;z-index:8}
.rb,.xb{position:fixed;left:0;right:0;bottom:0;display:none;gap:12px;padding:12px 16px;background:#151a23;border-top:.5px solid #2c3446;z-index:5;align-items:center}
.bc,.bsv{flex:1;border-radius:12px;padding:10px 0;font-size:14px}.bc{border:1.5px solid #5a6479}.bsv{background:#38a0ff;color:#06182e;font-weight:500}
.bt{flex:1;background:#2a3140;border-radius:10px;padding:10px 0;font-size:14px}
#tts{position:fixed;left:50%;bottom:90px;transform:translateX(-50%);display:flex;flex-direction:column-reverse;gap:8px;z-index:12;pointer-events:none;align-items:center}
.tt2{background:#2a3140;padding:10px 18px;border-radius:12px;font-size:14px;white-space:nowrap;max-width:90vw;overflow:hidden;text-overflow:ellipsis}
.md{position:fixed;inset:0;background:rgba(5,8,14,.65);z-index:9;display:none;align-items:center;justify-content:center}
.cd{position:relative;width:88%;max-width:420px;max-height:86dvh;overflow-y:auto;background:#1d2331;border-radius:16px;padding:16px}
.sk{position:absolute;right:16px;bottom:64px;background:#2a3140;border-radius:12px;padding:6px;display:none;z-index:2}
.in{width:100%;margin-top:6px;background:#151a23;color:#e8ecf3;border:.5px solid #2c3446;border-radius:8px;padding:10px;font-size:15px}
.ft{position:fixed;right:3px;width:5px;border-radius:3px;background:#38a0ff;opacity:0;transition:opacity .25s;z-index:3;touch-action:none}
.ft:before{content:"";position:absolute;top:0;bottom:0;left:-16px;right:-4px}
.ix{position:fixed;right:6px;display:none;flex-direction:column;justify-content:flex-start;align-items:center;padding:6px 4px;background:rgba(35,42,58,.92);border-radius:14px;width:30px;overflow:hidden;z-index:4;touch-action:none;pointer-events:none}
.bb{position:fixed;right:48px;width:54px;height:54px;border-radius:50%;background:#38a0ff;color:#06182e;display:none;align-items:center;justify-content:center;font-size:24px;font-weight:500;z-index:4}
.sh{font-size:13px;color:#38a0ff;margin:22px 0 8px}
.ck{display:flex;align-items:center;gap:8px;padding:9px 14px;background:#1c2230;border-radius:12px;cursor:pointer;font-size:15px}
.bx{width:18px;height:18px;border-radius:5px;border:1.5px solid #5a6479;display:flex;align-items:center;justify-content:center;font-size:13px;color:#06182e}
.ck.on .bx{background:#38a0ff;border-color:#38a0ff}
.sw{display:flex;align-items:center;gap:12px;padding:12px 14px;background:#1c2230;border-radius:14px;cursor:pointer}
.nt{font-size:12px;color:#8a93a5;margin-top:8px;line-height:1.4}
.fp{position:fixed;inset:0;background:#151a23;z-index:11;display:none;flex-direction:column}
.fr{display:flex;align-items:center;gap:12px;padding:12px 18px;cursor:pointer;font-size:16px}
@media(min-width:0){.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}}
.gt{position:relative;background:#1c2230;border-radius:14px;padding:12px 28px 12px 12px;cursor:pointer;min-height:66px;overflow:hidden}.gt.on{outline:1.5px solid #38a0ff;background:rgba(56,160,255,.29)}
.gt.add{display:flex;align-items:center;justify-content:center;color:#38a0ff;padding:12px}.gtn{font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.gts{font-size:11px;color:#8a93a5;margin-top:4px;word-break:break-all}
.gx{position:absolute;top:2px;right:6px;color:#8a93a5;font-size:13px;padding:6px}.gck{position:absolute;right:8px;bottom:6px;color:#38a0ff;display:flex}
#ptr{position:fixed;left:50%;top:96px;width:38px;height:38px;margin-left:-19px;border-radius:50%;background:#2a3140;display:none;align-items:center;justify-content:center;z-index:5;transform:translateY(-50px)}
@keyframes sp{to{transform:rotate(360deg)}}
@container (min-width:560px){.pn,.bar{width:42%}.pa{width:120px;margin:28px auto 12px;border-radius:14px}.v{font-size:18px;min-height:24px}.k{font-size:13px;margin-top:14px}.tl{font-size:22px}}
.ix{display:none;padding:0!important;overflow:hidden;width:30px;border-radius:12px;background:#232a3a;right:6px}
.spn{width:16px;height:16px;border:2px solid #2c3446;border-top-color:#38a0ff;border-radius:50%;animation:sp .8s linear infinite;flex:none}
.er.sel{background:rgba(56,160,255,.29)}
.v[data-ph]:empty:before{content:attr(data-ph);color:#8a93a5}
.er,.er .v{-webkit-touch-callout:none;-webkit-user-select:none;user-select:none}
.er .v[contenteditable=true]{-webkit-user-select:text;user-select:text}
.pa{position:relative;width:100%;aspect-ratio:1;margin:58px 0 14px;border-radius:16px}
@container (min-width:560px){.pa{width:120px;margin:58px auto 14px}}
.hd.ov{position:absolute;top:0;left:0;right:0;z-index:3;padding:12px 0 0;gap:0;pointer-events:none}
.hd.ov .bk{pointer-events:auto;background:#38a0ff;color:#06182e;border-radius:0 18px 18px 0;padding:8px 16px 8px 10px;box-shadow:0 2px 8px rgba(0,0,0,.35)}
.hd.ov #rmv{pointer-events:auto;margin-right:14px}
.pl.ov{padding-top:64px}
.art.xl{width:94px;height:94px;border-radius:14px}
.ft,.ix{z-index:6!important}
#bb,.bb{z-index:7!important}
#md2{z-index:10}
.r,.tk{-webkit-touch-callout:none}
:is(.r,.tk).sel+:is(.r,.tk).sel{border-top-left-radius:0;border-top-right-radius:0}
:is(.r,.tk).sel:has(+:is(.r,.tk).sel){border-bottom-left-radius:0;border-bottom-right-radius:0}
</style></head><body>
<div class="ph" id="ph">
<div class="hw" id="hw"><div class="tabs" id="tb"><span data-t="4">Playlists</span><span class="on" data-t="0">Songs</span><span data-t="1">Artists</span><span data-t="2">Albums</span><span data-t="3">Settings</span></div>
<div class="sr" id="sr0"><span id="srI"></span><input id="q" placeholder="Search" autocomplete="off"></div></div>
<div class="srt" id="srt"><button id="sb"><span id="sbI"></span><span id="sl">Date added</span></button><button id="fc" style="display:none"></button><span id="cnt" style="margin-left:auto"></span></div>
<div id="ptr"><svg id="ptri" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#38a0ff" stroke-width="2.4" stroke-linecap="round"><path d="M20 12a8 8 0 1 1-2.5-5.8"/><path d="M20 4v5h-5"/></svg></div>
<div class="ls" id="ls"></div>
<div class="ft" id="ft"></div><div class="ix" id="ix"></div><div class="bb" id="bb"></div>
<svg class="fab" id="fab" width="52" height="52" viewBox="0 0 52 52" role="button" aria-label="Add"></svg>
<div class="mn" id="mn"></div>
<div class="pg" id="pg"></div>
<div class="rb" id="rb"><button class="bc" id="rc">Cancel</button><button class="bsv" id="rs">Save</button></div>
<div class="rb" id="pk"><span id="pkn" style="color:#8a93a5;font-size:14px;min-width:90px"></span><button class="bc" id="pkc">Cancel</button><button class="bsv" id="pks">Skip these</button></div>
<div class="rb" id="mb"><button class="bc" id="mc">Cancel</button></div>
<div class="rb" id="eb"><span id="ebn" style="color:#8a93a5;font-size:14px;min-width:90px"></span><button class="bc" id="ebc">Cancel</button><button class="bsv" id="ebs">Export</button></div>
<div class="xb" id="xb"><button class="bc" id="xc">Cancel</button><button class="bsv" id="xn">Next</button></div>
<div class="pn" id="pn"></div>
<div class="bar" id="bar"><button class="bc" id="bc">Cancel</button><button class="bsv" id="bsv">Save</button></div>
<div id="tts"></div>
<div class="md" id="md"><div class="cd" id="cd"></div></div>
<div class="md" id="md2"><div class="cd" id="cd2"></div></div>
<div class="fp" id="fp"><div style="display:flex;align-items:center;gap:12px;padding:16px 16px 6px"><div id="fup" role="button" aria-label="Up" style="cursor:pointer;display:flex;padding:4px"></div><div style="font-size:20px;font-weight:500" id="ftl"></div></div><div style="padding:0 18px 8px;font-size:12px;color:#8a93a5;word-break:break-all" id="fth"></div><div id="ffl" style="flex:1;overflow-y:auto"></div><div style="display:flex;gap:12px;padding:12px 16px;border-top:.5px solid #2c3446"><button class="bc" id="fcn">Cancel</button><button class="bsv" id="fok">Use this folder</button></div></div>
<input type="file" id="fi" accept="image/*" hidden><input type="file" id="fm3" multiple hidden>
</div>
<script>
const IC={music:'<path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/>',check:'<path d="M5 12l5 5 9-10"/>',left:'<path d="M15 6l-6 6 6 6"/>',x:'<path d="M6 6l12 12M18 6L6 18"/>',search:'<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',sort:'<path d="M4 7h10M4 12h7M4 17h4M17 6v12m0 0l-3-3m3 3l3-3"/>',user:'<circle cx="9" cy="8" r="4"/><path d="M3 20c0-3.5 3-6 6-6M18 8v6M15 11h6"/>',playlist:'<path d="M4 6h12M4 11h12M4 16h6M17 15v6M14 18h6"/>',album:'<rect x="4" y="4" width="16" height="16" rx="3"/><circle cx="12" cy="12" r="3.5"/>',pencil:'<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',folder:'<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',plus:'<path d="M12 5v14M5 12h14"/>'};
IC.minus='<path d="M5 12h14"/>';
const ic=(n,s)=>'<svg width="'+(s||20)+'" height="'+(s||20)+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+IC[n]+'</svg>';
const $=id=>document.getElementById(id),ls=$('ls'),pn=$('pn'),pg=$('pg'),md=$('md'),cd=$('cd'),mn=$('mn'),bar=$('bar'),rb=$('rb'),xb=$('xb'),fab=$('fab'),mb=$('mb');
const api=(u,b)=>fetch(u,b?{method:'POST',body:JSON.stringify(b)}:{}).then(r=>r.json()).then(j=>{if(j&&j.trace&&window.__crash)window.__crash(j.error+'\n'+j.trace);return j}).catch(e=>({error:'The app could not reach its server: '+e}));
$('srI').innerHTML=ic('search',18);$('sbI').innerHTML=ic('sort',16);$('fup').innerHTML=ic('left',26);
const NM=["Date added","A–Z, then Α–Ω","Α–Ω, then A–Z"],F=[["Artist","a"],["Album","al"],["Album artist","aa"],["Genre","g"],["Length","len"],["Year","y"],["Track","tr"]],RO={len:1,f:1,p:1,sz:1,aa:1};
const FM={MP3:'audio/mpeg',M4A:'audio/mp4',FLAC:'audio/flac',WAV:'audio/wav',OGG:'audio/ogg',AAC:'audio/aac',MP4:'video/mp4',MKV:'video/x-matroska'};
const OPT=[["Quick rename","pencil"],["Add new artist","user"],["Add songs to artist","playlist"],["Add entire albums to artist","album"],["Create new album","album"],["Edit album","pencil"],["Add songs to this artist","playlist"],["Export song names","music"],["Create new playlist","plus"],["Edit playlist","pencil"],["Import playlist","folder"],["Export playlist","folder"]];
const SHOW=[[0,1,2,3,4,5,8,9,10,11],[1,2,3],[4,5],[1],[6],[2,4,8],[8,9,10,11]];
const PLUS='<circle cx="26" cy="26" r="26" fill="#38a0ff"/><circle cx="26" cy="26" r="22" fill="none" stroke="#151a23" stroke-width="1.2"/><rect x="15" y="24" width="22" height="4" rx="2" fill="#151a23"/><rect x="24" y="15" width="4" height="22" rx="2" fill="#151a23"/>';
const PEN='<circle cx="26" cy="26" r="26" fill="#38a0ff"/><circle cx="26" cy="26" r="22" fill="none" stroke="#151a23" stroke-width="1.2"/><path d="M16 36l1.6-6.4L30 17.2l4.8 4.8L22.4 34.4z" fill="#151a23"/><path d="M32 15.2l1.6-1.6a2 2 0 0 1 2.8 0l2 2a2 2 0 0 1 0 2.8L36.8 20z" fill="#151a23"/>';
let D=[],ST={types:[],all:[],scan:'',dest:'',folders:[],active:[]},m=0,tab=0,cur=-1,pend={},page=null,q='',msOn=false,msel=new Set(),ps=new Set(),kid=0,vf=0,SK=[],artV=Date.now();
const esc=s=>String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'),get=(i,f)=>(i===cur&&f in pend)?pend[f]:D[i][f];
const gr=x=>/[\u0370-\u03ff]/.test((x.t||'')[0]||''),open=()=>pn.style.display=='block',stem=f=>String(f||'').replace(/\.[^.]+$/,'');
const sec=s=>{const p=(s||'0:0').split(':');return(+p[0])*60+(+p[1]||0)},fmt=t=>Math.floor(t/60)+':'+String(t%60).padStart(2,'0'),num=i=>/^\d+$/.test(D[i].tr||'')&&+D[i].tr>0?D[i].tr:'-';
const np=o=>Object.assign({sub:0,sel:new Set(),selA:new Set(),selR:new Set(),selP:new Set(),ord:[],q:'',m:0},o);
const snap=d=>({t:d.t,a:d.a,al:d.al,g:d.g,y:d.y,tr:d.tr});
const img=p=>p?(p.startsWith('data:')?'<img src="'+p+'">':'<img loading="lazy" decoding="async" src="/api/art?p='+encodeURIComponent(p)+'&v='+artV+'" onerror="this.remove()">'):'';
const tl=(on,p)=>'<div class="art'+(on?' on':'')+'">'+ic('music',22)+img(p)+(on?'<span class="tk2">'+ic('check',26)+'</span>':'')+'</div>';
const okb=t=>'<button class="bsv" style="width:100%;margin-top:14px;flex:none" onclick="$(\'md\').style.display=\'none\'">'+(t||'OK')+'</button>';
function pop(h,b){cd.innerHTML=h;md.style.display='flex';if(b)b()}
function toasts(l){return new Promise(res=>{const b=$('tts');l.forEach((t,i)=>setTimeout(()=>{const e=document.createElement('div');e.className='tt2';e.textContent=t;b.appendChild(e);setTimeout(()=>e.remove(),1800)},i*350));setTimeout(res,350*l.length+1900)})}
const toast=t=>toasts([t]);
const rowH=i=>{const on=(msOn&&msel.has(i))||ps.has(i);return'<div class="r'+((open()&&i===cur)||on?' sel':'')+'" data-i="'+i+'">'+tl(on,D[i].p||D[i].ap)+'<div style="min-width:0"><div class="t">'+esc(get(i,'t'))+'</div><div class="s">'+esc(D[i].rc?'Was: '+D[i].old:D[i].a)+'</div></div></div>'};
const SR=(v,id)=>'<div class="sr">'+ic('search',18)+'<input id="'+id+'" placeholder="Search" autocomplete="off" value="'+esc(v)+'"></div>';
const scrollPos={};let restoreT=null,tabHist=[];
function rs0(){if(restoreT!==null){const v=scrollPos[restoreT]||0;restoreT=null;ls.scrollTop=v;lastT=v}}
function setTab(i){if(i!==tab){scrollPos[tab]=ls.scrollTop;restoreT=i;ls.scrollTop=0}tab=i;[...$('tb').children].forEach(x=>x.classList.toggle('on',+x.dataset.t==i));$('srt').style.display=$('sr0').style.display=i==3?'none':'';hw.classList.remove('h');const t=$('tb'),o=t.querySelector('.on');if(o)t.scrollLeft=o.offsetLeft-(t.clientWidth-o.offsetWidth)/2}
function albs(){const M=new Map();D.forEach(d=>{if(!d.al||d.rn)return;const o=M.get(d.al)||{n:d.al,k:0,ar:new Set(),p:''};o.k++;o.ar.add(d.a);if(!o.p&&d.p)o.p=d.p;M.set(d.al,o)});return[...M.values()].map(o=>({n:o.n,p:o.p,s:[...o.ar].join(', ')+' | '+o.k+(o.k==1?' track':' tracks')}))}
function artists(){const M=new Map();D.forEach(d=>{if(d.rn)return;const k=d.a||'Unknown',o=M.get(k)||{t:k,n:0,al:new Set(),p:''};o.n++;if(d.al)o.al.add(d.al);if(!o.p&&d.p)o.p=d.p;M.set(k,o)});return[...M.values()].map(o=>({t:o.t,p:o.p,s:o.al.size+(o.al.size==1?' album':' albums')+' | '+o.n+(o.n==1?' track':' tracks')}))}
const nz=s=>String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/ς/g,'σ');const flt=(a,s)=>s?a.filter(x=>nz(x.t+' '+(x.s||'')).includes(nz(s))):a;
const G2L={α:'a',β:'v',γ:'g',δ:'d',ε:'e',ζ:'z',η:'i',θ:'th',ι:'i',κ:'k',λ:'l',μ:'m',ν:'n',ξ:'x',ο:'o',π:'p',ρ:'r',σ:'s',τ:'t',υ:'y',φ:'f',χ:'ch',ψ:'ps',ω:'o'};
function skel(s){let x=nz(s).replace(/ου/g,'u').replace(/μπ/g,'b').replace(/ντ/g,'d').replace(/γγ/g,'ng').replace(/τσ/g,'ts').replace(/αυ/g,'av').replace(/ευ/g,'ev').replace(/[α-ω]/g,c=>G2L[c]||c);x=x.replace(/ph/g,'f').replace(/th/g,'t').replace(/kh|ch/g,'x').replace(/ou/g,'u').replace(/ei|oi|ee|ii|y/g,'i').replace(/w/g,'v').replace(/[^a-z0-9]/g,'').replace(/(.)\1+/g,'$1');return x}
let DYM=[];const fz=(a,s)=>{if(!s)return[];const k=skel(s);return k.length>=3?a.filter(x=>{const tx=x.t+' '+(x.s||'');return !nz(tx).includes(nz(s))&&skel(tx).includes(k)}):[]};
function ord(a,mm){if(!mm)return a;const L=a.filter(x=>!gr(x)).sort((x,y)=>x.t.localeCompare(y.t,'en',{sensitivity:'base'})),G=a.filter(gr).sort((x,y)=>x.t.localeCompare(y.t,'el',{sensitivity:'base'})),g=L.length&&G.length?[{gap:1}]:[];return mm==1?[...L,...g,...G]:[...G,...g,...L]}
function items(){let a;if(tab==0)a=D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn);else if(tab==1)a=artists();else if(tab==4)a=plRows();else a=albs().map(o=>({t:o.n,s:o.s,p:o.p}));DYM=q?ord(fz(a,q),m):[];return ord(flt(a,q),m)}
function render(){$('fc').style.display=vf?'':'none';$('fc').textContent=(ST.dest||'').split('/').pop()+'  ✕';if(tab==3){renderSet();rs0();return}const a=items();const rowX=x=>x.gap?'<div style="height:120px"></div>':tab==0?rowH(x.i):'<div class="r" data-n="'+encodeURIComponent(x.t)+'">'+tl(0,x.p)+'<div style="min-width:0"><div class="t'+(tab==2?' wrap':'')+'">'+esc(x.t)+'</div><div class="s">'+esc(x.s)+'</div></div></div>',dy=DYM.filter(x=>!x.gap);
ls.innerHTML=(tab==4&&SYN?SYNB:'')+a.map(rowX).join('')+(dy.length?'<div id="dym">'+(a.length?'<div style="height:60px"></div><div style="border-top:1px solid #3a4357;margin:0 6px"></div><div style="height:60px"></div>':'')+'<div style="color:#8a93a5;font-size:13px;padding:0 6px 8px">Did you mean this?</div>'+dy.map(rowX).join('')+'</div>':'')+(a.length||dy.length?'':q?'<div style="padding:30px 12px;color:#8a93a5;font-size:14px">No results</div>':tab==4?PLEMPTY:'<div style="padding:30px 12px;color:#8a93a5;font-size:14px;line-height:1.5">No songs found in<br>'+esc(vf?ST.dest:ST.scan)+'<br><br>Pull down to refresh, or choose another folder in Settings.</div>');$('cnt').textContent=msOn?msel.size+(msel.size==1?' song selected':' songs selected'):a.filter(x=>!x.gap).length+[' songs',' artists',' albums','',' playlists'][tab];$('sl').textContent=NM[m];lmap=null;rs0();ftPos()}
const srow=(n,nm)=>'<div class="sw" data-w="'+n+'">'+ic('folder',22)+'<div style="min-width:0"><div>'+nm+'</div><div class="s" style="word-break:break-all">'+esc(ST[n])+'</div></div></div>';
function renderSet(){const st=ls.scrollTop;ls.innerHTML='<div style="padding:4px 8px 0"><div class="sh">Folders with songs</div><div class="grid">'+(ST.folders||[]).map(p=>{const on=(ST.active||[]).includes(p);return'<div class="gt'+(on?' on':'')+'" data-fp="'+esc(p)+'"><span class="gx" data-rm="'+esc(p)+'">✕</span><div class="gtn">'+esc(p.split('/').pop()||p)+'</div><div class="gts">'+esc(p.replace('/storage/emulated/0','Internal storage'))+'</div>'+(on?'<div class="gck">'+ic('check',16)+'</div>':'')+'</div>'}).join('')+'<div class="gt add" data-add="1">'+ic('plus',22)+'<span style="margin-left:6px">Add folder</span></div></div><div class="nt">Tap folders to choose which ones are shown. Songs from all the selected folders appear together.</div><button class=\"bt\" id=\"rnset\" style=\"width:100%;flex:none;padding:12px 0;margin-top:22px\">After renaming</button><div class=\"nt\">Choose whether renamed songs are moved to a dedicated folder.</div><button class="bt" id="adv" style="width:100%;flex:none;padding:12px 0;margin-top:22px">Advanced settings</button><div class="nt">Folders the app uses, file types and the Last.fm key. The app remembers your choices.</div><div style="height:60px"></div></div>';ls.scrollTop=st;ftPos()}
function chooseFolder(w){pop('<div style="font-size:18px;font-weight:500;margin-bottom:6px">Choose folder</div><button class="bsv" style="width:100%;margin-top:10px;flex:none" id="c1">Choose a folder</button><button class="bc" style="width:100%;margin-top:10px;flex:none" id="c2">Browse inside the app</button><button class="bc" style="width:100%;margin-top:10px;flex:none;border-color:transparent" id="c3">Cancel</button>',()=>{$('c3').onclick=()=>md.style.display='none';$('c2').onclick=()=>browse(w,ST[w]);$('c1').onclick=async()=>{pop('<div style="font-size:18px">Opening the folder picker…</div><div style="color:#8a93a5;margin-top:10px;font-size:14px">Choose a folder, then tap Use this folder.</div>');const r=await api('/api/pick',{which:w});if(r.path){md.style.display='none';ST[w]=r.path;await load()}else pop('<div style="word-break:break-word">'+esc(r.error||'No folder chosen')+'</div><button class="bsv" style="width:100%;margin-top:14px;flex:none" id="c4">Browse inside the app instead</button><button class="bc" style="width:100%;margin-top:10px;flex:none" onclick="$(\'md\').style.display=\'none\'">Cancel</button>',()=>$('c4').onclick=()=>browse(w,ST[w]))}})}
let fw='scan',fcur='';
async function browse(w,p){const r=await api('/api/ls?path='+encodeURIComponent(p||''));if(r.error){pop('<div>'+esc(r.error)+'</div>'+okb());return}fw=w;fcur=r.path;md.style.display='none';$('ftl').textContent=({scan:'Scan folder',dest:'Destination folder',review_now:'Review now folder',to_review:'To review folder',playlists:'Playlists folder'})[w]||'Folder';$('fth').textContent=r.path;$('ffl').innerHTML=r.dirs.map(d=>'<div class="fr" data-f="'+esc(d)+'">'+ic('folder',22)+esc(d)+'</div>').join('')||'<div class="fr" style="color:#8a93a5">No subfolders</div>';$('fp').style.display='flex'}
$('ffl').onclick=e=>{const f=e.target.closest('.fr[data-f]');if(f)browse(fw,fcur+'/'+f.dataset.f)};
$('fup').onclick=()=>{const up=fcur.replace(/\/[^/]+$/,'');if(up.length>='/storage/emulated/0'.length)browse(fw,up);else $('fp').style.display='none'};
$('fcn').onclick=()=>$('fp').style.display='none';
$('fok').onclick=async()=>{await api('/api/setdir',{which:fw,path:fcur});ST[fw]=fcur;$('fp').style.display='none';await load();toast('Folder saved')};
function fabU(){const k=page&&page.k;fab.style.display=((!page&&tab!=3)||k=='pa'||k=='ar'||((k=='al'||k=='pl')&&!asel.size))?'block':'none';fab.style.zIndex=page?5:(msOn?6:3);fab.style.bottom=msOn&&!page?'80px':'';fab.innerHTML=(k=='al'||k=='pl')?PEN:PLUS}
const asel=new Set();
function exitAs(){asel.clear();if(!msOn)mb.style.display='none';fabU();if(page)rp()}
async function removeFromAlbum(){const L=[...asel].map(i=>D[i]);L.forEach(d=>d.al='');asel.clear();mb.style.display='none';await persist(L);toast(L.length+(L.length==1?' song':' songs')+' removed from the album');const n=page.n;if(!D.some(d=>!d.rn&&d.al===n)){page=page.prev||null;renderPage()}else{fabU();rp()}render()}
function exitMs(){msOn=false;msel.clear();mb.style.display='none';fabU();render()}
function msRow(r,i){const on=msel.has(i);r.classList.toggle('sel',on);const a=r.querySelector('.art');if(a){a.classList.toggle('on',on);let k=a.querySelector('.tk2');if(on&&!k){k=document.createElement('span');k.className='tk2';k.innerHTML=ic('check',26);a.appendChild(k)}else if(!on&&k)k.remove()}}
function cntMs(){$('cnt').textContent=msel.size+(msel.size==1?' song selected':' songs selected')}
function enterMs(i){const was=open();if(was){discard();pn.style.display='none'}msOn=true;msel=new Set([i]);mb.style.display='flex';fabU();const r=!was&&tab==0?ls.querySelector('.r[data-i="'+i+'"]'):null;if(r){msRow(r,i);cntMs()}else render()}
const firstP=L=>{const d=L.map(i=>D[i]).find(d=>d.p);return d?d.p:''};
function albumRow(a,L){const y=L.map(i=>D[i].y).find(Boolean)||'Unknown';return'<div class="ab" data-al="'+encodeURIComponent(a||'')+'" style="cursor:pointer"><div class="art big">'+ic('music',30)+img(firstP(L))+'</div><div><div class="t wrap" style="font-size:18px">'+esc(a||'Unknown album')+'</div><div class="s" style="font-size:15px">'+esc(y)+'</div></div></div>'}
function trk(i,sa){return'<div class="tk'+((open()&&i===cur)||asel.has(i)?' sel':'')+'" data-i="'+i+'"><div class="nm">'+num(i)+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:17px">'+esc(get(i,'t'))+'</div>'+(sa?'<div class="s" style="font-size:15px">'+esc(D[i].a)+'</div>':'')+'</div><div class="du">'+esc(D[i].len)+'</div></div>'}
function pkKind(){const mo=page.mode;if(mo=='simseed'||mo=='simpick')return's';if(mo=='plnew'||mo=='pladd')return['s','r'][page.sub];if(mo=='albums')return'a';if(mo=='to'||mo=='alb')return's';return page.sub==1?'a':'s'}
function fillPk(){if(page.k!='pk')return fillSimple();const l=$('pkl'),st=l.scrollTop,kd=pkKind();let a;
if(kd=='a')a=albs().map(o=>({t:o.n,s:o.s,p:o.p}));else if(kd=='r')a=artists();else if(kd=='p')a=plRows();
else{a=D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn);if(page.only)a=a.filter(x=>page.only.has(x.i));if(page.mode=='add'||page.mode=='pladd'){const ex=new Set(page.prev.rows.map(r=>r.i));a=a.filter(x=>!ex.has(x.i))}}
const base0=a;a=ord(flt(a,page.q),page.m);const dyl=page.q?ord(fz(base0,page.q),page.m).filter(x=>!x.gap).map(x=>({...x,dym:1})):[];if(dyl.length)a=a.concat([{dymHead:1,first:!a.length}],dyl);
l.innerHTML=a.map(x=>{if(x.dymHead)return(x.first?'':'<div style="height:60px"></div><div style="border-top:1px solid #3a4357;margin:0 6px"></div><div style="height:60px"></div>')+'<div style="color:#8a93a5;font-size:13px;padding:0 6px 8px">Did you mean this?</div>';if(x.gap)return'<div style="height:120px"></div>';if(kd=='a')return albBlock(x.t,alIds(x.t))+'<div style="height:22px"></div>';let on,att,sub,p;
if(kd=='a'){on=allSel(alIds(x.t));att='data-a="'+encodeURIComponent(x.t)+'"';sub=x.s;p=x.p}else if(kd=='r'){on=allSel(arIds(x.t));att='data-pkar="'+encodeURIComponent(x.t)+'"';sub=x.s;p=x.p}else if(kd=='p'){on=page.selP.has(x.t);att='data-pkpl="'+encodeURIComponent(x.t)+'"';sub=x.s;p=x.p}else{on=page.sel.has(x.i);att='data-p="'+x.i+'"';sub=D[x.i].a;p=D[x.i].p}
return'<div class="r'+(on?' sel':'')+'" '+att+'>'+tl(on,p)+'<div style="min-width:0"><div class="t'+(kd=='a'?' wrap':'')+'">'+esc(x.t)+'</div><div class="s">'+esc(sub)+'</div></div></div>'}).join('')+'<div style="height:100px"></div>';l.scrollTop=st;lmap=null;$('pc2').textContent=a.filter(x=>!x.gap&&!x.dymHead&&!x.dym).length+{s:' songs',a:' albums',r:' artists',p:' playlists'}[kd]}
function renderPage(){const k=page&&page.k;rb.style.display=k=='rn'&&!ps.size?'flex':'none';$('pk').style.display=k=='rn'&&ps.size?'flex':'none';$('pkn').textContent=ps.size+' selected';xb.style.display=(k=='pk'||k=='ed'||k=='ped')?'flex':'none';$('eb').style.display=k=='pll'&&page.mode=='export'&&page.psel.size?'flex':'none';if(k=='pll')$('ebn').textContent=page.psel.size+' selected';fabU();if(!page){pg.style.display='none';return}const ids=D.map((d,i)=>i),bk='<div class="bk" id="bk" role="button" aria-label="Back">'+ic('left',28)+'</div>';let h;
if(k=='pl'||k=='pll'||k=='ped'){h=plPage(k,bk)}
else if(k=='rn'){h='<div class="hd" style="justify-content:center;padding-bottom:0"><div class="tabs" style="padding:0"><span data-rt="0" class="'+(page.rt?'':'on')+'">Renamed songs</span><span data-rt="1" class="'+(page.rt?'on':'')+'">To review</span></div></div><div class="pl" style="padding:0 10px">'+(page.rt?rnReview():(()=>{const rr=ids.filter(i=>D[i].rn),nw=rr.filter(i=>!D[i].rc),rcs=rr.filter(i=>D[i].rc);if(!rr.length)return'<div style="padding:24px 12px;color:#8a93a5;font-size:14px;line-height:1.5">No songs need renaming.</div>';return nw.map(rowH).join('')+(nw.length&&rcs.length?'<div style="height:60px"></div><div style="border-top:1px solid #3a4357;margin:0 6px"></div><div style="height:60px"></div>':'')+rcs.map(rowH).join('')})())+'<div style="height:100px"></div></div>'}
else if(k=='pk'){$('xn').textContent=page.mode=='pladd'||page.mode=='simpick'?'Add':page.mode=='simseed'?'Search':page.target!==undefined?'Save':'Next';const so=page.mode=='to'||page.mode=='alb',hd=page.mode=='simseed'?'<div class="pt">Find songs similar to…</div>':page.mode=='simpick'?'<div class="pt">Similar songs</div>':PLM()?'<div class="tabs" style="padding:0">'+['Songs','Artists'].map((n,j)=>'<span data-sub="'+j+'" class="'+(page.sub==j?'on':'')+'">'+n+'</span>').join('')+'</div>':page.mode=='albums'?'<div class="pt">Albums</div>':so?'<div class="pt">Songs</div>':'<div class="tabs" style="padding:0"><span data-sub="0" class="'+(page.sub==0?'on':'')+'">Songs</span><span data-sub="1" class="'+(page.sub==1?'on':'')+'">Albums</span></div>';h=page.open?'<div class="hd ov">'+bk+'</div><div class="pl ov" id="pkl" style="padding:64px 10px 0"></div>':'<div class="hd" style="justify-content:center;padding-bottom:0">'+hd+'</div>'+SR(page.q,'pq')+'<div class="srt"><button id="psb">'+ic('sort',16)+'<span id="psl">'+NM[page.m]+'</span></button><span style="margin-left:auto" id="pc2"></span></div><div class="pl" id="pkl" style="padding:0 10px"></div>'}
else if(k=='pa'){h=simpleHd(bk,'Choose an artist')}
else if(k=='el'){h=simpleHd(bk,'Albums')}
else if(k=='ed'){$('xn').textContent='Save';const T=page.tags,cp=page.photo||firstP(page.rows.map(r=>r.i));h='<div class="pl" style="padding:14px 18px 0"><div class="cv" id="cvr">'+ic('music',56)+img(cp)+'</div><div class="v tl" style="text-align:center;font-size:22px" data-ed="name">'+esc(page.name)+'</div>'+[['Artist','a'],['Genre','g'],['Year','y']].map(x=>'<div class="k">'+x[0]+'</div><div class="v" data-ed="'+x[1]+'">'+esc(T[x[1]])+'</div>').join('')+'<div class="k" style="margin-top:22px">Songs</div><div style="display:flex;padding:8px 0;font-size:12px;color:#8a93a5"><div class="nm" style="width:48px;font-size:12px">No</div><div>Title</div></div><div id="rows">'+page.rows.map(r=>'<div class="er" data-k="'+r.k+'" style="display:flex;align-items:center;gap:6px;padding:8px 0;border-radius:10px"><div class="v nm" style="width:48px;font-size:15px" data-ed="n'+r.k+'">'+esc(r.num)+'</div><div class="v" style="flex:1" data-ed="t'+r.k+'">'+esc(r.t)+'</div></div>').join('')+'</div><div style="display:flex;justify-content:center;padding:14px"><div id="addS" role="button" aria-label="Add songs" style="width:44px;height:44px;border-radius:50%;background:#2a3140;display:flex;align-items:center;justify-content:center;color:#cfd6e4;cursor:pointer">'+ic('plus',24)+'</div></div><div style="height:90px"></div></div>'}
else{h='<div class="hd ov">'+bk;
if(k=='ar'){const L=ids.filter(i=>!D[i].rn&&(D[i].a||'Unknown')===page.n),als=[...new Set(L.map(i=>D[i].al))];h+='</div><div class="pl ov"><div class="pt" style="padding:0 16px 8px">'+esc(page.n)+'</div>';als.forEach(a=>{const S=L.filter(i=>D[i].al===a);h+=albumRow(a,S)+S.map(i=>trk(i,0)).join('')});h+='<div style="height:90px"></div></div>'}
else{const L=ids.filter(i=>!D[i].rn&&D[i].al===page.n).sort((x,y)=>(+D[x].tr||99)-(+D[y].tr||99)),tot=L.reduce((s,i)=>s+sec(D[i].len),0),y=L.map(i=>D[i].y).find(Boolean);h+=(asel.size?'<div id="rmv" role="button" aria-label="Remove from album" style="margin-left:auto;width:40px;height:40px;border-radius:50%;background:rgba(255,92,92,.45);display:flex;align-items:center;justify-content:center;color:#151a23;cursor:pointer">'+ic('minus',22)+'</div>':'')+'</div><div class="pl ov"><div class="cv">'+ic('music',56)+img(firstP(L))+'</div><div class="an">'+esc(page.n||'Unknown album')+'</div><div class="aa">'+esc([...new Set(L.map(i=>D[i].a))].join(', '))+'</div><div class="aa">'+(y?y+' | ':'')+fmt(tot)+'</div><div style="height:14px"></div>'+L.map(i=>trk(i,1)).join('')+'<div style="height:90px"></div></div>'}}
pg.innerHTML=h;pg.style.display='flex';if(k=='pk'||k=='pa'||k=='el'||k=='pll')page.open?fillDetail():fillPk()}
function rp(){const p=pg.querySelector('.pl'),s=p?p.scrollTop:0;renderPage();const n=pg.querySelector('.pl');if(n)n.scrollTop=s}
function go(p){if(p.q===undefined)p.q='';if(p.m===undefined)p.m=0;p.prev=page;page=p;mn.style.display='none';renderPage()}
function sync(){bar.style.display=Object.keys(pend).length?'flex':'none';mn.style.display='none'}
function discard(){pend={};sync()}
function closeP(){discard();pn.style.display='none';render();if(page)rp()}
function pick(i){if(open()&&i===cur){closeP();return}if(open())discard();openP(i)}
async function persist(list){const ch=(list||D).filter(d=>d.p&&d._o&&['t','a','al','g','y','tr'].some(k=>d[k]!==d._o[k]));if(!ch.length)return true;const r=await api('/api/tags_bulk',{items:ch.map(d=>({path:d.p,tags:{title:d.t,artist:d.a,album:d.al,albumartist:d.al?d.a:'',genre:d.g,year:d.y,track:d.tr}}))});if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return false}ch.forEach(d=>d._o=snap(d));return true}
function setArtist(d,name){const p=d.t.lastIndexOf(' - ');if(p>0){const tr=d.t.slice(p+3).split(', ');tr[0]=name;d.t=d.t.slice(0,p)+' - '+tr.join(', ')}else d.t=d.t+' - '+name;d.a=name}
function apply(src,name){const idx=new Set(src.sel);D.forEach((d,i)=>{if(src.selA.has(d.al))idx.add(i)});const als=new Set();idx.forEach(i=>{const x=(D[i].al||'').trim();if(x&&!/^(singles?|unknown)$/i.test(x))als.add(x)});D.forEach((d,i)=>{if(!d.rn&&als.has((d.al||'').trim()))idx.add(i)});const L=[];idx.forEach(i=>{setArtist(D[i],name);L.push(D[i])});return L}
const msg=(c,n)=>c+(c==1?' song':' songs')+' moved to '+n;
async function finish(src,name){const L=apply(src,name);md.style.display='none';await persist(L);if(msOn){msOn=false;msel.clear();mb.style.display='none'}page=null;renderPage();setTab(1);render();toast(msg(L.length,name))}
function pickPhoto(cb){const f=$('fi');f.onchange=e=>{const file=e.target.files[0];e.target.value='';if(!file)return;const rd=new FileReader();rd.onload=()=>cb(String(rd.result));rd.readAsDataURL(file)};f.click()}
async function setCover(p,url){return api('/api/cover',{path:p,data:url.split(',')[1]})}
function newAlbum(){md.style.display='flex';cd.innerHTML='<div style="font-size:18px;font-weight:500">Create new album</div><div style="font-size:13px;color:#8a93a5;margin-top:14px">Album title</div><input class="in" id="nm" autocomplete="off"><div id="er" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 8px"></div><div style="display:flex;gap:10px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Next</button></div>';const i=$('nm'),er=$('er');i.focus();$('ac').onclick=()=>{md.style.display='none'};$('ax').onclick=()=>{const v=i.value.trim();if(!v){er.textContent='Enter an album title';return}photoQ(v)}}
function photoQ(name){cd.innerHTML='<div style="font-size:18px;font-weight:500">Add a photo?</div><div style="font-size:14px;color:#8a93a5;margin:12px 0 16px">Every song in this album will use it.</div><div style="display:flex;gap:10px"><button class="bsv" id="py">Choose from Gallery</button><button class="bt" id="ps">Skip</button></div><button class="bc" id="pc" style="width:100%;margin-top:12px;flex:none">Cancel</button>';$('pc').onclick=()=>{md.style.display='none'};$('ps').onclick=()=>afterPhoto(name,'');$('py').onclick=()=>pickPhoto(c=>afterPhoto(name,c))}
function afterPhoto(name,c){md.style.display='none';if(msOn){const s=[...msel];exitMs();openNew(name,c,s)}else go(np({k:'pk',mode:'alb',name,photo:c}))}
const mk=(i,num)=>({k:++kid,i,t:D[i].t,num,typed:0});
function tagsOf(L){const f=x=>L.map(i=>D[i][x]).find(Boolean)||'';return{a:f('a'),g:f('g'),y:f('y')}}
function openNew(name,photo,ids){go({k:'ed',isNew:1,name,photo,tags:{a:'',g:'',y:''},t0:{a:'',g:'',y:''},rows:ids.map((i,p)=>mk(i,String(p+1)))})}
function openEd(n){const L=D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===n).sort((x,y)=>(+D[x].tr||99)-(+D[y].tr||99)),t=tagsOf(L);go({k:'ed',isNew:0,name:n,photo:'',tags:{...t},t0:{...t},rows:L.map(i=>mk(i,D[i].tr&&D[i].tr!=='0'?D[i].tr:''))})}
async function saveEd(){const p=page,L=[];let art=p.tags.a||p.t0.a;if(!art&&p.rows.length)art=D[p.rows[0].i].a||'';p.rows.forEach(r=>{const d=D[r.i];d.al=p.name;d.tr=/^\d+$/.test(r.num||'')?r.num:'';d.t=r.t;['g','y'].forEach(x=>{if(p.tags[x]!==p.t0[x])d[x]=p.tags[x]});if(art){if(d.a!==art||!/ - /.test(d.t))setArtist(d,art)}else d.a='';L.push(d)});if(!await persist(L))return;if(p.photo){for(const d of L)await setCover(d.p,p.photo);artV=Date.now()}toast('Album saved');if(p.isNew){page=null;renderPage();setTab(2);render();go({k:'al',n:p.name})}else{page=p.prev;page.n=p.name;renderPage();render()}}
function commit(d,v){const p=page;if(d=='name')p.name=v;else if(d in p.tags)p.tags[d]=v;else{const r=p.rows.find(x=>x.k==d.slice(1));if(!r)return;if(d[0]=='t'){r.t=v;r.edited=1}else if(v!==r.num){r.num=v;r.typed=1;if(p.k=='ped'){p.rows.sort((a,b)=>(parseFloat(a.num)||1e9)-(parseFloat(b.num)||1e9)||(b.typed?1:0)-(a.typed?1:0));plRenum(p)}else p.rows.sort((a,b)=>(parseFloat(a.num)||1e9)-(parseFloat(b.num)||1e9));rp()}}}
let noC=0,plong=0,plt=null,pp=[0,0];
pg.onclick=e=>{if(plong){plong=0;return}if(noC)return;if(e.target.closest('#rmv')){page.k=='pl'?removeFromPl():removeFromAlbum();return}
if(page&&page.k=='ped'&&plEdClick(e))return;if(e.target.closest('#bk')&&page&&page.k=='pk'&&page.open){page.open=null;renderPage();return}
if(e.target.closest('#bk')){asel.clear();if(!msOn)mb.style.display='none';page=page.prev||null;renderPage();return}
const ed=e.target.closest('[data-ed]');if(ed){if(!ed.isContentEditable){ed.contentEditable='true';ed.focus();const r=document.createRange();r.selectNodeContents(ed);r.collapse(false);const s=getSelection();s.removeAllRanges();s.addRange(r)}return}
if(e.target.closest('#cvr')){pickPhoto(c=>{page.photo=c;rp()});return}
if(e.target.closest('#addS')){go(np({k:'pk',mode:'add'}));return}
if(e.target.closest('#psb')){page.m=(page.m+1)%3;$('psl').textContent=NM[page.m];fillPk();return}
const s=e.target.closest('[data-sub]');if(s){page.sub=+s.dataset.sub;renderPage();return}
const p=e.target.closest('[data-p]');if(p){const i=+p.dataset.p;if(page.mode=='simseed'&&!page.sel.has(i)){page.sel.clear();page.ord=[]}togSel(page.sel,i,'s:'+i);page.open?fillDetail():fillPk();return}
const a=e.target.closest('[data-a]');if(a){const n=decodeURIComponent(a.dataset.a);page.open={k:'al',n};renderPage();return}
const rtb=e.target.closest('[data-rt]');if(rtb){page.rt=+rtb.dataset.rt;renderPage();return}
if(e.target.closest('#rtry')){rnRetry();return}
const pall=e.target.closest('[data-pall]');if(pall){togAll(pall.dataset.pall.split(',').filter(Boolean).map(Number));page.open?fillDetail():fillPk();return}
const pkr=e.target.closest('[data-pkar]');if(pkr){const n=decodeURIComponent(pkr.dataset.pkar);page.open={k:'ar',n};renderPage();return}
const pkp=e.target.closest('[data-pkpl]');if(pkp){const n=decodeURIComponent(pkp.dataset.pkpl);togSel(page.selP,n,'p:'+n);fillPk();return}
const pll=e.target.closest('[data-pll]');if(pll){const n=decodeURIComponent(pll.dataset.pll);if(page.mode=='edit')openPlEd(n);else if(page.psel.size){page.psel.has(n)?page.psel.delete(n):page.psel.add(n);rp()}else plDownload([n]);return}
const al=e.target.closest('[data-al]');if(al){const n=decodeURIComponent(al.dataset.al);if(page.k=='el')openEd(n);else go({k:'al',n});return}
const r=e.target.closest('[data-ar]');if(r){const n=decodeURIComponent(r.dataset.ar),src=page.src||page.prev;pop('<div style="font-size:18px;font-weight:500">Save to '+esc(n)+'?</div><div style="font-size:14px;color:#8a93a5;margin:14px 0 16px">Do you confirm you want to save the songs to this artist?</div><div style="display:flex;gap:10px"><button class="bc" id="cc">Cancel</button><button class="bsv" id="cs">Save</button></div>',()=>{$('cc').onclick=()=>{md.style.display='none'};$('cs').onclick=()=>finish(src,n)});return}
const t=e.target.closest('[data-i]');if(t){const i=+t.dataset.i;if(page.k=='rn'&&ps.size){ps.has(i)?ps.delete(i):ps.add(i);rp()}else if((page.k=='al'||page.k=='pl')&&asel.size){asel.has(i)?asel.delete(i):asel.add(i);if(!asel.size)exitAs();else rp()}else pick(i)}};
pg.addEventListener('focusout',e=>{const d=e.target.dataset&&e.target.dataset.ed;if(!d)return;e.target.contentEditable='false';commit(d,e.target.textContent.trim())});
pg.addEventListener('keydown',e=>{if(e.key=='Enter'&&e.target.dataset&&e.target.dataset.ed){e.preventDefault();e.target.blur()}});
let lp=null,dr=null,ps2=[0,0];
pg.addEventListener('pointerdown',e=>{const r=e.target.closest('.er');if(r&&!e.target.isContentEditable){ps2=[e.clientX,e.clientY];lp=setTimeout(()=>{dmv=0;dr=r;r.style.outline='1.5px solid #9aa3b5';r.style.background='#1d2331'},450)}
const q2=e.target.closest('.r[data-i]');if(q2&&page&&page.k=='rn'){pp=[e.clientX,e.clientY];plt=setTimeout(()=>{plt=null;plong=1;if(open()){discard();pn.style.display='none'}ps.add(+q2.dataset.i);rp()},350)}});
pg.addEventListener('pointermove',e=>{if(dr){if(Math.hypot(e.clientX-ps2[0],e.clientY-ps2[1])>10)dmv=1;const rw=$('rows'),nx=[...rw.children].filter(x=>x!==dr).find(x=>{const b=x.getBoundingClientRect();return e.clientY<b.top+b.height/2});rw.insertBefore(dr,nx||null)}else{if(lp&&Math.hypot(e.clientX-ps2[0],e.clientY-ps2[1])>8){clearTimeout(lp);lp=null}if(plt&&Math.hypot(e.clientX-pp[0],e.clientY-pp[1])>8){clearTimeout(plt);plt=null}}});
const endD=()=>{clearTimeout(lp);lp=null;clearTimeout(plt);plt=null;if(dr){if(page&&page.k=='ped'&&!dmv){const kk=+dr.dataset.k;dr.style.outline='';dr.style.background='';dr=null;plTogD(kk);noC=1;setTimeout(()=>noC=0,300);rp();return}const o=[...$('rows').children].map(x=>+x.dataset.k);page.rows.sort((a,b)=>o.indexOf(a.k)-o.indexOf(b.k));page.rows.forEach((r,p)=>{if(!r.typed)r.num=String(p+1)});dr=null;noC=1;setTimeout(()=>noC=0,300);rp()}};
pg.addEventListener('pointerup',endD);pg.addEventListener('pointercancel',endD);
pg.addEventListener('touchmove',e=>{if(dr)e.preventDefault()},{passive:false});
let pqT=null;pg.oninput=e=>{if(e.target.id=='pq'){page.q=e.target.value;clearTimeout(pqT);pqT=setTimeout(fillPk,120)}};
let alt=null,ap0=[0,0];
pg.addEventListener('pointerdown',e=>{const t=e.target.closest('.tk[data-i]');if(!t||!page||(page.k!='al'&&page.k!='pl'))return;ap0=[e.clientX,e.clientY];alt=setTimeout(()=>{alt=null;plong=1;if(open()){discard();pn.style.display='none'}asel.add(+t.dataset.i);mb.style.display='flex';fabU();rp()},350)});
pg.addEventListener('pointermove',e=>{if(alt&&Math.hypot(e.clientX-ap0[0],e.clientY-ap0[1])>8){clearTimeout(alt);alt=null}});
['pointerup','pointercancel'].forEach(n=>pg.addEventListener(n,()=>{clearTimeout(alt);alt=null}));
let qT=null;$('q').oninput=e=>{q=e.target.value;clearTimeout(qT);qT=setTimeout(render,120)};
$('xc').onclick=()=>{const k=page.k,md2=page.mode;page=(k=='ed'&&!page.isNew)||(k=='ped'&&!page.isNew)||md2=='to'||md2=='add'||md2=='pladd'||md2=='simseed'||md2=='simpick'?page.prev:null;renderPage();toast('Canceled')};
$('xn').onclick=async()=>{if(page.k=='ed'){saveEd();return}if(page.k=='ped'){savePlEd();return}if(page.mode=='simseed'){simSearch();return}if(page.mode=='simpick'){simAdd();return}if(PLM()){plPicked();return}if(!page.sel.size&&!page.selA.size){toast('Select a song first');return}const mo=page.mode;
if(mo=='alb'){openNew(page.name,page.photo,[...page.sel]);return}
if(mo=='add'){const ed=page.prev,idx=new Set(page.sel);D.forEach((d,i)=>{if(page.selA.has(d.al))idx.add(i)});const ex=new Set(ed.rows.map(r=>r.i));const art=ed.tags.a||ed.t0.a||(ed.rows.length?D[ed.rows[0].i].a:'');[...idx].filter(i=>!ex.has(i)).forEach(i=>{const r=mk(i,String(ed.rows.length+1));if(art){const dd=D[i],pp=dd.t.lastIndexOf(' - '),tr=pp>0?dd.t.slice(pp+3).split(', '):[''];tr[0]=art;r.t=(pp>0?dd.t.slice(0,pp):dd.t)+' - '+tr.join(', ')}ed.rows.push(r)});page=ed;renderPage();return}
if(page.target===undefined){go({k:'pa'});return}
if(mo=='to'){const L=apply(page,page.target);await persist(L);const n=page.prev.n;page=page.prev;renderPage();render();toast(msg(L.length,n))}else finish(page,page.target)};
function fld(i,k,f){const d=D[i],v=f=='p'?(d.rn?ST.dest+'/'+d.new:d.p):f=='sz'?d.sz:f=='aa'?(get(i,'al')?get(i,'a'):''):get(i,f);return'<div class="k">'+k+'</div><div class="v" data-f="'+f+'"'+(RO[f]?' style="color:'+(f=='p'?'inherit':'#8a93a5')+'"':' data-e="1"')+'>'+esc(v)+'</div>'}
function prevSec(d){return'<div style="height:22px"></div><div style="border-top:.5px solid #3a4357"></div><div class="k">Previous title</div><div class="v" id="prv" style="cursor:pointer;margin-top:4px">'+esc(d.old)+'</div><button class="bsv" id="prs" style="display:none;width:100%;margin-top:14px;flex:none">Save</button>'}
function openP(i){cur=i;const d=D[i];pn.innerHTML='<div style="position:sticky;top:0;height:0;z-index:7"><div id="cx" role="button" aria-label="Close" style="position:absolute;right:-4px;top:10px;color:#fff;padding:6px;cursor:pointer;filter:drop-shadow(0 0 3px rgba(0,0,0,.6))">'+ic('x',24)+'</div></div><div id="pimg" class="pa">'+ic('music',48)+img(d.p||d.ap)+'</div><div class="v tl" data-f="t" data-e="1">'+esc(get(i,'t'))+'</div>'+F.map(x=>fld(i,x[0],x[1])).join('')+'<div style="height:26px"></div><div style="border-top:.5px solid #3a4357"></div>'+fld(i,'Format','f')+fld(i,'Size','sz')+fld(i,'Location','p')+(d.rn?prevSec(d):'')+'<div style="height:110px"></div>';pn.style.display='block';render();if(page)rp();$('cx').onclick=closeP}
let lng=0,lt=null,lp0=[0,0];
ls.addEventListener('pointerdown',e=>{const r=e.target.closest('.r[data-i]');if(!r||tab!=0)return;lp0=[e.clientX,e.clientY];lt=setTimeout(()=>{lt=null;lng=1;enterMs(+r.dataset.i)},350)});
ls.addEventListener('pointermove',e=>{if(lt&&Math.hypot(e.clientX-lp0[0],e.clientY-lp0[1])>8){clearTimeout(lt);lt=null}});
['pointerup','pointercancel'].forEach(n=>ls.addEventListener(n,()=>{clearTimeout(lt);lt=null}));
ls.onclick=e=>{mn.style.display='none';if(tab==3){const c=e.target.closest('.ck'),w=e.target.closest('.sw'),rm=e.target.closest('[data-rm]'),fp=e.target.closest('[data-fp]'),ad=e.target.closest('[data-add]');
if(c){const k=c.dataset.k;ST.types=ST.types.includes(k)?ST.types.filter(x=>x!=k):[...ST.types,k];api('/api/settings',{types:ST.types}).then(()=>load())}
else if(rm){const p=rm.dataset.rm;ST.folders=ST.folders.filter(x=>x!==p);ST.active=ST.active.filter(x=>x!==p);if(!ST.active.length&&ST.folders.length)ST.active=[ST.folders[0]];api('/api/settings',{folders:ST.folders,active:ST.active}).then(()=>load())}
else if(fp){const p=fp.dataset.fp,on=ST.active.includes(p);if(on&&ST.active.length==1){toast('Keep at least one folder selected');return}ST.active=on?ST.active.filter(x=>x!==p):[...ST.active,p];api('/api/settings',{active:ST.active}).then(()=>load())}
else if(ad)chooseFolder('scan');else if(w)chooseFolder(w.dataset.w);return}if(lng){lng=0;return}const r=e.target.closest('.r');if(!r)return;if(r.dataset.i!==undefined){const i=+r.dataset.i;if(msOn){msel.has(i)?msel.delete(i):msel.add(i);if(!msel.size)exitMs();else{msRow(r,i);cntMs()}}else pick(i)}else go({k:tab==1?'ar':tab==4?'pl':'al',n:decodeURIComponent(r.dataset.n)})};
$('mc').onclick=()=>{if(asel.size)exitAs();else exitMs()};
pn.onclick=e=>{if(e.target.closest('#pimg')){const d=D[cur];if(d.rn){toast('You can change the photo after the songs are renamed');return}pickPhoto(async c=>{const r=await setCover(d.p,c);if(r.error){pop('<div>'+esc(r.error)+'</div>'+okb());return}artV=Date.now();const i=cur;cur=-1;openP(i);toast('Photo updated')});return}
if(e.target.closest('#prv')){const p=$('prv'),on=p.classList.toggle('hl');$('prs').style.display=on?'block':'none';return}
if(e.target.closest('#prs')){const i=cur;D[i].t=D[i].old;D[i].a='';D[i].rv=1;cur=-1;openP(i);toast('This song will keep its original name');return}
const v=e.target.closest('.v[data-e]');if(!v||v.isContentEditable)return;v.contentEditable='true';v.focus();const r=document.createRange();r.selectNodeContents(v);r.collapse(false);const s=getSelection();s.removeAllRanges();s.addRange(r)};
pn.addEventListener('focusout',e=>{if(e.target.dataset&&e.target.dataset.e)e.target.contentEditable='false'});
function setF(f,v){if(v===D[cur][f])delete pend[f];else pend[f]=v;const el=pn.querySelector('[data-f="'+f+'"]');if(el&&el!==document.activeElement)el.textContent=v;const aa=pn.querySelector('[data-f="aa"]');if(aa)aa.textContent=get(cur,'al')?get(cur,'a'):''}
pn.oninput=e=>{const f=e.target.dataset.f;if(!f)return;let v=e.target.textContent;if(f=='tr'||f=='y'){const nv=v.replace(/\D/g,'').slice(0,4);if(nv!==v){e.target.textContent=nv;v=nv}}setF(f,v);const d=D[cur];
if(f=='a'&&v.trim()){const t=pend.t!==undefined?pend.t:d.t,i=t.lastIndexOf(' - '),tr=i>0?t.slice(i+3).split(', '):[''];tr[0]=v.trim();setF('t',(i>0?t.slice(0,i):t)+' - '+tr.join(', '))}
else if(f=='t'){const i=v.lastIndexOf(' - ');if(i>0){const first=v.slice(i+3).split(', ')[0].trim();if(first)setF('a',first)}}
sync()};
document.addEventListener('click',e=>{if(!open())return;const t=e.target;if(pn.contains(t)||bar.contains(t)||md.contains(t)||$('fp').contains(t)||(t.closest&&t.closest('.tt2,.r[data-i],.tk[data-i]')))return;e.stopPropagation();e.preventDefault();closeP()},true);
pn.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();e.target.blur()}};
$('bsv').onclick=async()=>{const d=D[cur],oldAl=d.al,L=[d],chg={...pend};Object.assign(d,pend);if(d.rn){d.ed={...(d.ed||{}),...pend}}else{if(pend.al!==undefined){if(oldAl)D.forEach(x=>{if(!x.rn&&x!==d&&x.al===oldAl){x.al=pend.al;L.push(x)}});else if(pend.al&&pend.a===undefined){const mate=D.find(x=>!x.rn&&x!==d&&x.al===pend.al&&x.a);if(mate&&mate.a!==d.a)setArtist(d,mate.a)}}if(!await persist(L))return;if(page&&page.k=='rn'&&page.rt==1&&Object.keys(chg).length){await toRenamed(d,chg);return}}pend={};sync();plSyncRows();const i=cur;cur=-1;openP(i);toast('Saved')};
async function toRenamed(d,chg){const base=d.p.split('/').pop(),ex0=(base.match(/\.[^.]+$/)||[''])[0],nm=String(d.t||'').replace(/[\\\/:*?"<>|]/g,'').trim(),nw=(nm||stem(base))+ex0;
 const r=await api('/api/mark',{path:d.p,state:'1'});if(r&&r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}
 d.ma='1';page.rev=(page.rev||[]).filter(x=>x.path!==d.p);
 const it={t:d.t,a:d.a,al:d.al,g:d.g,y:d.y,tr:d.tr,len:d.len,f:d.f,sz:d.sz,p:'',ap:d.p,old:stem(base),of:base,new:nw,rc:1,rn:1,ed:{...chg}},ex=D.findIndex(x=>x.rn&&x.ap===d.p);
 if(ex>=0)D[ex]=Object.assign(D[ex],it);else D.push(it);
 pend={};sync();cur=-1;pn.style.display='none';render();rp();toast('Saved. Moved to Renamed songs')}
$('bc').onclick=()=>{discard();const i=cur;cur=-1;openP(i)};
function goTab(t,hist){discard();if(msOn)exitMs();if(hist&&t!==tab){tabHist=tabHist.filter(x=>x!==t&&x!==tab);tabHist.push(tab)}setTab(t);pn.style.display='none';mn.style.display='none';page=null;renderPage();render()}
$('tb').onclick=e=>{const s=e.target.closest('span');if(!s)return;goTab(+s.dataset.t,1)};
$('sb').onclick=()=>{m=(m+1)%3;render()};
$('fc').onclick=async()=>{vf=0;await load();toast('Showing the scan folder')};
fab.onclick=()=>{const k0=page&&page.k;if(k0=='al'){openEd(page.n);return}if(k0=='pl'){openPlEd(page.n);return}if(mn.style.display=='block'){mn.style.display='none';return}const k=k0=='pa'?3:k0=='ar'?4:msOn?5:tab==4?6:tab;mn.style.bottom=(msOn&&!page?144:84)+'px';mn.innerHTML=SHOW[k].map(i=>'<div class="mi" data-i="'+i+'">'+ic(OPT[i][1],20)+OPT[i][0]+'</div>').join('');mn.style.display='block'};
mn.onclick=e=>{const o=e.target.closest('.mi');if(!o)return;mn.style.display='none';const i=+o.dataset.i;if(i==0)quick();else if(i==1)addArtist();else if(i==2){if(msOn)go({k:'pa',src:{sel:new Set(msel),selA:new Set()}});else go(np({k:'pk',mode:'songs'}))}else if(i==3)go(np({k:'pk',mode:'albums',sub:1}));else if(i==4)newAlbum();else if(i==5)go({k:'el'});else if(i==6)go(np({k:'pk',mode:'to',target:page.n}));else if(i==7)exportNames();else if(i==8){if(msOn)plAsk(n=>{const sl=[...msel];exitMs();openNewPl(n,sl)});else createPl()}else if(i==9)editPlPick();else if(i==10)importPl();else if(i==11)exportPlPick()};
function addArtist(){const inPa=page&&page.k=='pa';pop('<div style="font-size:18px;font-weight:500">Add new artist</div><div style="font-size:13px;color:#8a93a5;margin-top:14px">Artist name</div><input class="in" id="nm" autocomplete="off"><div id="er" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 8px"></div><div style="display:flex;gap:10px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">'+(inPa?'Save':'Next')+'</button></div>',()=>{const i=$('nm'),er=$('er');i.focus();i.oninput=()=>er.textContent='';$('ac').onclick=()=>{md.style.display='none'};$('ax').onclick=()=>{const v=i.value.trim();if(!v){er.textContent='Enter an artist name';return}if(D.some(d=>(d.a||'').toLowerCase()==v.toLowerCase())){er.textContent='That artist already exists';return}md.style.display='none';if(inPa)finish(page.src||page.prev,v);else go(np({k:'pk',mode:'new',target:v}))}})}
function smoothBar(){const t0=performance.now();let v=0,fin=0,stop=0,res=null,last=-1,done=0;
 const end=()=>{done=1;if(res)res()};
 const upd=()=>{const pc=$('pc'),pb=$('pb');if(!pc||!pb)return false;const n=Math.round(v);if(n!==last){last=n;pc.textContent=n+'%'}pb.style.width=v.toFixed(2)+'%';return true};
 const step=now=>{if(stop){done=1;return}const tg=fin?100:90*(1-Math.exp(-(now-t0)/9000));v+=(tg-v)*(fin?.16:.05);if(v>99.6)v=100;if(!upd()){end();return}if(fin&&v>=100){end();return}requestAnimationFrame(step)};
 requestAnimationFrame(step);
 return{stop:()=>{stop=1},finish:()=>new Promise(r=>{if(done){r();return}res=r;fin=1})}}
async function quick(){SK=[];ps.clear();let p=0;pop('<div style="font-size:18px;font-weight:500">Renaming songs</div><div style="margin-top:22px;font-size:13px;color:#8a93a5;text-align:right" id="pc">0%</div><div style="height:8px;background:#2c3446;border-radius:4px;margin-top:6px"><div id="pb" style="height:8px;width:0;background:#38a0ff;border-radius:4px;will-change:width"></div></div><div style="color:#8a93a5;margin-top:12px;font-size:13px">Checking your songs…</div>');
const SB=smoothBar();
const r=await api('/api/rename_plan',{});if(r.error)SB.stop();
if(r.error){pop('<div style="word-break:break-word;white-space:pre-wrap">'+esc(r.error)+'</div>'+okb());return}
await SB.finish();await new Promise(s=>setTimeout(s,250));
D=D.filter(d=>!d.rn);D=r.items.map(it=>({t:it.title,a:it.artist,al:it.album||'',g:it.genre||'',y:it.year||'',tr:it.track||'',len:it.len||'',f:FM[it.format]||it.format,sz:it.size||'',p:'',ap:it.src||'',old:stem(it.old),of:it.old,new:it.new,rc:it.recheck?1:0,rn:1})).concat(D);
md.style.display='none';discard();pn.style.display='none';cur=-1;page=null;go({k:'rn',rev:r.rev||[],rt:0});render()}
$('pkc').onclick=()=>{ps.clear();renderPage()};
$('pks').onclick=()=>{const n=ps.size,ix=[...ps].sort((a,b)=>b-a);ix.forEach(i=>{SK.push(D[i].of);D.splice(i,1)});ps.clear();cur=-1;renderPage();render();toast(n+(n==1?' song':' songs')+' left unchanged')};
function dropRn(){D=D.filter(d=>!d.rn)}
$('rs').onclick=async()=>{discard();pn.style.display='none';cur=-1;const R=D.filter(d=>d.rn),skips=[...SK,...R.filter(d=>d.rv&&!d.rc).map(d=>d.of)],K={t:'title',a:'artist',al:'album',g:'genre',y:'year',tr:'track'},tg=d=>{const t={};Object.keys(d.ed||{}).forEach(k=>t[K[k]]=d.ed[k]);return t},edits=R.filter(d=>d.ed&&!d.rv&&!d.rc).map(d=>({new:d.new,src:d.ap,tags:tg(d)})),rechecks=R.filter(d=>d.rc&&!d.rv).map(d=>({path:d.ap,new:d.new,title:d.t,artist:d.a,tags:tg(d)}));
pop('<div style="font-size:18px;font-weight:500">Renaming songs</div><div style="color:#8a93a5;margin-top:12px;font-size:14px">Moving files…</div>');
const moves=R.filter(d=>!d.rc&&!d.rv&&d.ap).map(d=>({src:d.ap,new:d.new})),r=await api('/api/rename_apply',{edits,skips,rechecks,moves});dropRn();page=null;renderPage();ps.clear();md.style.display='none';
if(r.error){pop('<div style="word-break:break-word;white-space:pre-wrap">'+esc(r.error)+'</div>'+okb());await load();return}
setTab(0);m=0;vf=1;await load();ls.scrollTop=0;const sg=n=>n+(n==1?' song':' songs'),msgs=[];if(r.ok||!r.updated)msgs.push(sg(r.ok)+' renamed');if(r.updated)msgs.push(sg(r.updated)+' updated');if(r.failed>0)msgs.push(sg(r.failed)+' failed');if(r.playlists&&r.playlists.length){plNeed=1;msgs.push(r.playlists.length+(r.playlists.length==1?' playlist':' playlists')+' updated')}await toasts(msgs);await review()};
$('rc').onclick=()=>{discard();pn.style.display='none';cur=-1;ps.clear();dropRn();page=null;renderPage();render();toast('Rename canceled')};
async function review(){const r=await api('/api/review_list',{});if(r.error){pop('<div>Review list failed:</div><div style="color:#8a93a5;font-size:13px;margin-top:8px;word-break:break-word;white-space:pre-wrap">'+esc(r.error)+'</div>'+okb());return}const REV=r.items||[];if(r.moved)toast(r.moved+(r.moved==1?' song':' songs')+' moved to To review');if(!REV.length){plAfterAsk();return}let ri=0;
const end=async()=>{await api('/api/review_done',{});md.style.display='none';await load();toast('Review finished');plNeed=1;plAfterAsk()};
const next=()=>{ri++;if(ri>=REV.length)end();else show()};
const ans=async a=>{const it=REV[ri],x=await api('/api/review_answer',{file:it.file,path:it.path,ans:a,dir:it.dir||'now'});if(x.error){toast(x.error);return}next()};
function show(){const it=REV[ri],no="(can't tell the artist this way)";pop('<div style="font-size:18px;font-weight:500">Songs to review ('+(ri+1)+'/'+REV.length+')</div><div style="display:flex;gap:12px;margin:12px 0"><div style="flex:1;font-size:13px;color:#aab2c3;word-break:break-word">'+esc(it.file)+'</div>'+tl(0,it.path)+'</div><div style="font-size:13px;margin-bottom:6px;word-break:break-word"><span style="color:#8a93a5">Yes:</span> '+esc(it.y||no)+'</div><div style="font-size:13px;word-break:break-word"><span style="color:#8a93a5">No:</span> '+esc(it.n||no)+'</div><div style="display:flex;gap:8px;margin-top:16px"><button class="bt" id="by">Yes</button><button class="bt" id="bn">No</button><button class="bt" id="bs">Skip</button></div><div class="sk" id="sk"><div class="mi" id="s1">Skip this one</div><div class="mi" id="s2">Skip all</div></div>',()=>{$('by').onclick=()=>ans('y');$('bn').onclick=()=>ans('n');$('bs').onclick=()=>{const s=$('sk');s.style.display=s.style.display=='block'?'none':'block'};$('s1').onclick=async()=>{await api('/api/review_skip',{files:[it.file]});next()};$('s2').onclick=async()=>{await api('/api/review_skip',{paths:REV.slice(ri).map(x=>x.path)});end()}})}
show()}
const ft=$('ft'),ix=$('ix'),bb=$('bb'),hw=$('hw'),ptr=$('ptr'),pti=$('ptri');let sT=0,lastS=0,hT,drag=false,y0=0,s0=0,lastT=0,busy=0,py0=null,pd=0,curL='',ixOn=false,ixT=null,raf=0,ixDom=null,ixKey='',lmap=null;
const LAT='ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split(''),GRK='ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ'.split('');
function baseL(c){return String(c||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toUpperCase()}
const pkScr=()=>page&&((page.k=='pk'&&!page.open)||page.k=='pa'||page.k=='el'||page.k=='pll')?$('pkl'):null,SC=()=>pkScr()||ls,SM=()=>pkScr()?page.m:m;
function alpha(){return SM()==2?GRK.concat(LAT):LAT.concat(GRK)}
function hasIx(){return SM()!=0&&(!!pkScr()||(!page&&(tab<3||tab==4)))}
function ftPos(){if(!hasIx()&&ixOn){ixOn=false;ix.style.display='none';bb.style.display='none'}const h=SC().clientHeight,sh=SC().scrollHeight;if(sh<=h+4){ft.style.opacity=0;return false}const th=Math.max(40,h*h/sh),top=SC().getBoundingClientRect().top;ft.style.height=th+'px';ft.style.top=(top+(SC().scrollTop/(sh-h))*(h-th))+'px';return true}
function hideLater(){clearTimeout(hT);hT=setTimeout(()=>{ft.style.opacity=0;sT=0},3000)}
function buildMap(){const L=alpha(),sc=SC(),lt=sc.getBoundingClientRect().top,seen={},ent=[];sc.querySelectorAll('.r,.ab2').forEach(r=>{if(r.closest('#dym'))return;const te=r.querySelector('.t')||r.querySelector('.an');if(!te)return;const c=baseL((te.textContent.trim()[0]||'')),i=L.indexOf(c);if(i<0||seen[c])return;seen[c]=1;ent.push({i,top:r.getBoundingClientRect().top-lt+sc.scrollTop})});ent.sort((x,y)=>x.i-y.i);lmap=ent}
function posNow(){const L=alpha();if(!lmap)buildMap();if(!lmap.length)return{pos:0,cur:L[0]};const s=SC().scrollTop+4;let k=0;for(let j=0;j<lmap.length;j++)if(lmap[j].top<=s)k=j;const e=lmap[k],n=lmap[k+1];let pos=e.i;if(n&&n.top>e.top)pos=e.i+Math.max(0,Math.min(1,(s-e.top)/(n.top-e.top)))*(n.i-e.i);pos=Math.max(0,Math.min(L.length-1,pos));return{pos,cur:L[Math.round(pos)]||L[e.i]}}
function buildIx(){const L=alpha(),key=L.join('');if(ixKey===key&&ixDom)return;ixKey=key;ix.innerHTML='';ixDom=L.map(c=>{const d=document.createElement('div');d.textContent=c;d.style.cssText='position:absolute;left:0;right:0;top:0;text-align:center;will-change:transform';ix.appendChild(d);return d})}
function drawIx(){if(!hasIx()||!ixOn){ix.style.display='none';return}buildIx();const L=alpha(),STEP=24,hh=SC().clientHeight,N=Math.max(5,Math.min(L.length,Math.floor((hh*.8)/STEP))),H=N*STEP,P=posNow(),pos=P.pos;curL=P.cur;
const c=Math.max(0,Math.floor(N/2)-3),off=Math.max(0,Math.min(L.length-N,pos-c)),lt=SC().getBoundingClientRect().top;
ix.style.height=H+'px';ix.style.top=(lt+(hh-H)/2)+'px';ix.style.display='block';
ixDom.forEach((d,i)=>{const s=i-off;if(s<-1||s>N){d.style.display='none';return}d.style.display='block';const tf=off>.01?Math.min(1,Math.max(0,s)/2):1,bf=off<L.length-N-.01?Math.min(1,Math.max(0,N-1-s)/2):1,f=Math.min(tf,bf),near=Math.max(0,1-Math.abs(i-pos));
d.style.height=STEP+'px';d.style.lineHeight=STEP+'px';d.style.fontSize='15px';d.style.transform='translateY('+(s*STEP)+'px) scale('+((.6+.4*f)*(1+.25*near))+')';d.style.opacity=(.3+.7*f);d.style.color=near>.5?'#38a0ff':'#9aa3b5';d.style.fontWeight=near>.5?600:400})}
function bubPos(){if(drag&&hasIx()&&ixOn){bb.textContent=curL;bb.style.display='flex';bb.style.top=Math.max(SC().getBoundingClientRect().top,parseFloat(ft.style.top)-8)+'px'}else bb.style.display='none'}
function ixShow(){ixOn=true;clearTimeout(ixT);cancelAnimationFrame(raf);const step=()=>{if(!ixOn)return;ftPos();drawIx();bubPos();raf=requestAnimationFrame(step)};step()}
function ixKeep(){clearTimeout(ixT);ixT=setTimeout(()=>{if(!drag){ixOn=false;ix.style.display='none';bb.style.display='none'}},700)}
ls.addEventListener('scroll',()=>{if(ixOn&&!drag)ixKeep();if(!ftPos()||drag)return;const n=Date.now();if(!sT||n-lastS>250)sT=n;lastS=n;if(n-sT>=700)ft.style.opacity=1;hideLater()});
ls.addEventListener('scroll',()=>{const t=ls.scrollTop,d=t-lastT,hid=hw.classList.contains('h');if(!busy&&Math.abs(d)>6&&((d>0&&t>60&&!hid)||(d<0&&hid))){hw.classList.toggle('h');busy=1;setTimeout(()=>{busy=0;lastT=ls.scrollTop},350)}else if(!busy)lastT=t},{passive:true});
ls.addEventListener('touchstart',e=>{py0=ls.scrollTop<=0&&(tab<3||tab==4)&&!msOn?e.touches[0].clientY:null;pd=0},{passive:true});
ls.addEventListener('touchmove',e=>{if(py0===null)return;pd=Math.max(0,e.touches[0].clientY-py0);if(pd>0){ptr.style.display='flex';ptr.style.transform='translateY('+(Math.min(pd*.5,70)-10)+'px)';pti.style.transform='rotate('+pd*3+'deg)'}},{passive:true});
ls.addEventListener('touchend',async()=>{if(py0===null)return;const g=pd>110;py0=null;if(g){ptr.style.transform='translateY(50px)';pti.style.animation='sp .8s linear infinite';await load();if(tab==4)plSync();ptr.style.display='none';ptr.style.transform='translateY(-50px)';pti.style.animation='';toast('Songs updated')}else{ptr.style.display='none';ptr.style.transform='translateY(-50px)'}});
ft.onpointerdown=e=>{drag=true;ft.setPointerCapture(e.pointerId);y0=e.clientY;s0=SC().scrollTop;ft.style.opacity=1;clearTimeout(hT);if(hasIx())ixShow();e.preventDefault()};
ft.onpointermove=e=>{if(!drag)return;const h=SC().clientHeight,sh=SC().scrollHeight,th=ft.offsetHeight;SC().scrollTop=s0+(e.clientY-y0)*(sh-h)/(h-th);ftPos()};
pg.addEventListener('scroll',e=>{if(!pkScr()||e.target!==pkScr())return;if(ixOn&&!drag)ixKeep();if(!ftPos()||drag)return;const n=Date.now();if(!sT||n-lastS>250)sT=n;lastS=n;if(n-sT>=700)ft.style.opacity=1;hideLater()},true);
ft.onpointerup=ft.onpointercancel=()=>{drag=false;hideLater();if(ixOn)ixKeep()};
async function load(){const r=await api('/api/songs'+(vf?'?f=dest':''));ST=Object.assign(ST,await api('/api/settings'));if(r.error||!Array.isArray(r)){D=[];render();pop('<div style="word-break:break-word">'+esc(r.error||'Could not read the songs')+'</div>'+okb());return}
D=r.map(s=>{const d={p:s.path,t:s.title,a:s.artist,al:s.album,g:s.genre,y:(String(s.year||'').match(/^\d{4}/)||[''])[0],tr:/^\d+$/.test(s.track||'')?s.track:'',len:s.len,f:FM[s.format]||s.format,sz:s.size,added:s.added,ma:s.ma||''};d._o=snap(d);return d}).sort((a,b)=>b.added-a.added);artV=Date.now();cur=-1;render();if(page)renderPage()}
/* ================= playlists ================= */
let PL=[],SYN=false,_pm=null,_pmD=null,plPoll=null,plNeed=0,dmv=0,elt=null,ep0=[0,0],_mi=null,_miD=null;
const SYNB='<div style="display:flex;align-items:center;gap:10px;padding:8px 8px 4px;color:#8a93a5;font-size:13px"><span class="spn"></span>Syncing playlists…</div>';
const PLEMPTY='<div style="padding:30px 12px;color:#8a93a5;font-size:14px;line-height:1.5">No playlists yet.<br><br>Tap + to create one, or import a .m3u file. Playlists you export from Samsung Music into the playlists folder show up here by themselves.</div>';
const PLM=()=>!!page&&(page.mode=='plnew'||page.mode=='pladd');
const pmap=()=>{if(_pmD!==D||!_pm){_pmD=D;_pm=new Map();D.forEach((d,i)=>{if(d.p)_pm.set(d.p,i)})}return _pm};
const plFind=n=>PL.find(x=>x.name===n);
const entIdx=e=>{if(!e||e[0]=='?')return -1;const i=pmap().get(e);return i===undefined?-1:i};
const entName=e=>stem(String(e||'').replace(/^\?/,'').split('/').pop());
const plIds=p=>p.songs.map(entIdx).filter(i=>i>=0);
const plCover=p=>{const i=plIds(p)[0];return i===undefined?'':(D[i].p||'')};
const lastArtist=t=>{const i=String(t).lastIndexOf(' - ');return i>0?String(t).slice(i+3).split(', ')[0].trim():''};
const simpleHd=(bk,t)=>'<div class="hd">'+bk+'<div class="pt">'+t+'</div></div>'+SR(page.q,'pq')+'<div class="srt"><button id="psb">'+ic('sort',16)+'<span id="psl">'+NM[page.m]+'</span></button><span style="margin-left:auto" id="pc2"></span></div><div class="pl" id="pkl" style="padding:0 10px"></div>';
function fillSimple(){const l=$('pkl'),st=l.scrollTop,k=page.k;let a,cnt;
 if(k=='pa'){a=artists();cnt=' artists'}else if(k=='el'){a=albs().map(o=>({t:o.n,s:o.s,p:o.p}));cnt=' albums'}else{a=plRows();cnt=' playlists'}
 a=ord(flt(a,page.q),page.m).filter(x=>!x.gap);
 l.innerHTML=(k=='pll'&&page.mode=='export'?'<div class="nt" style="margin:0 8px 10px">Tap a playlist to download it. Hold to select several.</div>':'')+(a.length?a.map(x=>{const on=k=='pll'&&page.mode=='export'&&page.psel.has(x.t),at=k=='pa'?'data-ar':k=='el'?'data-al':'data-pll';return'<div class="r'+(on?' sel':'')+'" '+at+'="'+encodeURIComponent(x.t)+'">'+tl(on,x.p)+'<div style="min-width:0"><div class="t'+(k=='pa'?'':' wrap')+'">'+esc(x.t)+'</div><div class="s">'+esc(x.s)+'</div></div></div>'}).join(''):'<div style="padding:24px 12px;color:#8a93a5;font-size:14px">'+(page.q?'No results':'Nothing here yet')+'</div>')+'<div style="height:100px"></div>';
 l.scrollTop=st;lmap=null;$('pc2').textContent=a.length+cnt}
function plRows(){return PL.map(p=>{const n=p.songs.length;return{t:p.name,p:plCover(p),s:n+(n==1?' song':' songs')+(p.file&&p.dirty?' | file outdated':'')}})}
const togSel=(set,key,tok)=>{if(set.has(key)){set.delete(key);page.ord=page.ord.filter(x=>x!==tok)}else{set.add(key);page.ord.push(tok)}};
const plRenum=p=>p.rows.forEach((r,i)=>{if(!r.typed)r.num=String(i+1)});
const plTogD=k=>{const s=page.dsel;s.has(k)?s.delete(k):s.add(k)};
const plCoverRows=p=>{const r=p.rows.find(x=>x.i>=0);return r?(D[r.i].p||''):''};
function plSyncRows(){if(page&&page.k=='ped')page.rows.forEach(r=>{if(r.i>=0&&!r.edited)r.t=D[r.i].t})}

/* ---- loading and syncing with the playlists folder ---- */
async function plLoad(){const r=await api('/api/playlists');if(r&&Array.isArray(r.lists)){PL=r.lists;SYN=!!r.running}
 if(page&&page.k=='pl'&&!plFind(page.n)){toast('This playlist no longer exists');page=null;renderPage()}else if(page&&(page.k=='pl'||page.k=='pll'))rp();
 if(tab==4&&!page)render()}
async function plSync(){SYN=true;if(tab==4&&!page)render();await api('/api/pl_sync',{});clearInterval(plPoll);
 plPoll=setInterval(async()=>{const s=await api('/api/pl_status');if(s&&s.running===false){clearInterval(plPoll);plPoll=null;SYN=false;await plLoad();plNotes(s.changes||{})}},1000)}
function plNotes(c){const t=(a,w)=>a&&a.length?a.length+(a.length==1?' playlist ':' playlists ')+w:'';const l=[t(c.added,'added'),t(c.renamed,'renamed'),t(c.updated,'updated'),t(c.removed,'deleted')].filter(Boolean);if(l.length)toasts(l)}

/* ---- pages: view, edit, choose ---- */
function ptrk(e,pos){const i=entIdx(e);
 if(i<0)return'<div class="tk" style="opacity:.45"><div class="nm">'+(pos+1)+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:17px">'+esc(entName(e))+'</div><div class="s" style="font-size:15px">'+(e[0]=='?'?'Not found on this phone':'Not in your library folders')+'</div></div></div>';
 return'<div class="tk'+((open()&&i===cur)||asel.has(i)?' sel':'')+'" data-i="'+i+'"><div class="nm">'+(pos+1)+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:17px">'+esc(get(i,'t'))+'</div><div class="s" style="font-size:15px">'+esc(D[i].a)+'</div></div><div class="du">'+esc(D[i].len)+'</div></div>'}
function plPage(k,bk){
 if(k=='pll')return simpleHd(bk,page.mode=='export'?'Export playlists':'Choose a playlist');
 if(k=='pl'){const p=plFind(page.n);if(!p)return'<div class="hd">'+bk+'</div>';const tot=plIds(p).reduce((s,i)=>s+sec(D[i].len),0),n=p.songs.length;
  return'<div class="hd ov">'+bk+(asel.size?'<div id="rmv" role="button" aria-label="Remove from playlist" style="margin-left:auto;width:40px;height:40px;border-radius:50%;background:rgba(255,92,92,.45);display:flex;align-items:center;justify-content:center;color:#151a23;cursor:pointer">'+ic('minus',22)+'</div>':'')+'</div><div class="pl ov"><div class="cv">'+ic('playlist',56)+img(plCover(p))+'</div><div class="an">'+esc(p.name)+'</div><div class="aa">'+n+(n==1?' song':' songs')+(tot?' | '+fmt(tot):'')+'</div>'+(p.file&&p.dirty?'<div class="aa" style="font-size:12px;color:#8a93a5">File outdated</div>':'')+'<div style="height:14px"></div>'+p.songs.map((e,pos)=>ptrk(e,pos)).join('')+'<div style="height:90px"></div></div>'}
 $('xn').textContent='Save';const T=page,ds=T.dsel;
 return'<div class="pl" style="padding:14px 18px 0;position:relative"><div id="pdots" role="button" aria-label="More" style="position:absolute;right:6px;top:8px;padding:12px;display:flex;flex-direction:column;gap:4px;cursor:pointer"><i style="width:5px;height:5px;border-radius:50%;background:#8a93a5;display:block"></i><i style="width:5px;height:5px;border-radius:50%;background:#8a93a5;display:block"></i><i style="width:5px;height:5px;border-radius:50%;background:#8a93a5;display:block"></i></div><div class="cv">'+ic('playlist',56)+img(plCoverRows(T))+'</div><div class="v tl" style="text-align:center;font-size:22px" data-ed="name" data-ph="Playlist name">'+esc(T.name)+'</div>'
 +(ds.size?'<div style="position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:10px;background:#151a23;padding:12px 0 8px;margin-top:14px"><span style="color:#8a93a5;font-size:14px">'+ds.size+' selected</span><span style="flex:1"></span><button class="bt" id="dcan" style="flex:none;padding:8px 14px">Cancel</button><button class="bsv" id="ddel" style="flex:none;padding:8px 14px;background:#ff5c5c">Delete</button></div>':'')
 +'<div class="k" style="margin-top:22px">Songs</div><div style="display:flex;padding:8px 0;font-size:12px;color:#8a93a5"><div class="nm" style="width:48px;font-size:12px">No</div><div>Title</div></div><div id="rows">'
 +T.rows.map(r=>'<div class="er'+(ds.has(r.k)?' sel':'')+'" data-k="'+r.k+'" style="display:flex;align-items:center;gap:6px;padding:8px 0;border-radius:10px"><div class="v nm" style="width:48px;font-size:15px" data-ed="n'+r.k+'">'+esc(r.num)+'</div><div class="v" style="flex:1;cursor:pointer;'+(r.i<0?'opacity:.5;':'')+'" data-open="'+r.i+'">'+esc(r.t)+'</div></div>').join('')
 +'</div><div style="display:flex;justify-content:center;padding:14px"><div id="addS" role="button" aria-label="Add songs" style="width:44px;height:44px;border-radius:50%;background:#2a3140;display:flex;align-items:center;justify-content:center;color:#cfd6e4;cursor:pointer">'+ic('plus',24)+'</div></div>'
 +(T.isNew?'':'<div style="display:flex;justify-content:center;padding:6px 0 10px"><button id="pdel" style="color:#ff8a8a;font-size:14px;padding:10px 16px">Delete playlist</button></div>')+'<div style="height:90px"></div></div>'}
function plEdClick(e){const p=page;
 if(e.target.closest('#pdots')){plMore();return true}
 if(e.target.closest('#dcan')){p.dsel.clear();rp();return true}
 if(e.target.closest('#ddel')){p.rows=p.rows.filter(r=>!p.dsel.has(r.k));p.dsel.clear();plRenum(p);rp();return true}
 if(e.target.closest('#addS')){go(np({k:'pk',mode:'pladd'}));return true}
 if(e.target.closest('#pdel')){plDeleteAsk(p);return true}
 const op=e.target.closest('[data-open]'),r=e.target.closest('.er');
 if(r&&p.dsel.size){plTogD(+r.dataset.k);rp();return true}
 if(op){if(+op.dataset.open>=0)openP(+op.dataset.open);return true}
 return false}
function plPicked(){const p=page;if(!p.sel.size&&!p.selA.size&&!p.selR.size&&!p.selP.size){toast('Select something first');return}
 const ids=plExpand(p.ord);if(!ids.length){toast('Nothing to add');return}
 if(p.mode=='pladd'){const ed=p.prev,ex=new Set(ed.rows.map(r=>r.i));ids.filter(i=>!ex.has(i)).forEach(i=>ed.rows.push(mk(i,String(ed.rows.length+1))));plRenum(ed);page=ed;renderPage();return}
 openNewPl(p.name,ids)}
function plExpand(ord){const out=[],seen=new Set(),add=i=>{if(i>=0&&!seen.has(i)){seen.add(i);out.push(i)}},byTr=(x,y)=>(+D[x].tr||99)-(+D[y].tr||99),all=D.map((d,i)=>i).filter(i=>!D[i].rn);
 ord.forEach(t=>{const k=t[0],v=t.slice(2);
  if(k=='s')add(+v);
  else if(k=='a')all.filter(i=>D[i].al===v).sort(byTr).forEach(add);
  else if(k=='r')all.filter(i=>(D[i].a||'Unknown')===v).sort((x,y)=>(D[x].al||'').localeCompare(D[y].al||'')||byTr(x,y)).forEach(add);
  else if(k=='p'){const p=plFind(v);if(p)plIds(p).forEach(add)}});return out}
function plRowsFor(p){return p.songs.map((e,pos)=>{const i=entIdx(e);return i>=0?Object.assign(mk(i,String(pos+1)),{ent:e}):{k:++kid,i:-1,ent:e,t:entName(e),num:String(pos+1),typed:0}})}
function openPlEd(n){const p=plFind(n);if(!p)return;go({k:'ped',isNew:0,orig:n,name:n,dsel:new Set(),tags:{},rows:plRowsFor(p)})}
function openNewPl(name,ids,x){go(Object.assign({k:'ped',isNew:1,orig:null,name,dsel:new Set(),tags:{},rows:ids.map((i,p)=>mk(i,String(p+1)))},x||{}))}
async function savePlEd(){const p=page,name=(p.name||'').trim();
 if(!name){toast('Give the playlist a name');return}
 if(PL.some(x=>x.name.toLowerCase()==name.toLowerCase()&&x.name!==p.orig)){toast('A playlist with that name already exists');return}
 const L=[];p.rows.forEach(r=>{if(r.i>=0&&r.edited&&r.t!==D[r.i].t){const d=D[r.i];d.t=r.t;const a=lastArtist(r.t);if(a)d.a=a;L.push(d)}});
 if(L.length&&!await persist(L))return;
 const songs=p.rows.map(r=>r.i>=0?D[r.i].p:r.ent),old=p.isNew?null:plFind(p.orig),changed=!old||old.name!==name||JSON.stringify(old.songs)!==JSON.stringify(songs);
 const r=await api('/api/pl_save',{orig:p.isNew?null:p.orig,name,songs});
 if(r.gone){await plLoad();pop('<div>This playlist was deleted in Samsung Music, so these changes can\'t be saved.</div>'+okb());page=null;renderPage();setTab(4);render();return}
 if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}
 await plLoad();toast(r.file_error?'Saved, but the playlist file could not be written':'Playlist saved');
 if(p.isNew){page=null;renderPage();setTab(4);render();go({k:'pl',n:name})}else{page=p.prev;if(page&&page.k=='pl')page.n=name;renderPage();render()}}
async function removeFromPl(){const p=plFind(page.n);if(!p)return;const rm=new Set([...asel].map(i=>D[i].p));asel.clear();mb.style.display='none';
 const songs=p.songs.filter(e=>!rm.has(e)),r=await api('/api/pl_save',{orig:p.name,name:p.name,songs});await plLoad();
 toast(rm.size+(rm.size==1?' song':' songs')+' removed from the playlist');fabU();if(page)rp();render();}
function plDeleteAsk(p){pop('<div style="font-size:18px;font-weight:500">Delete this playlist?</div><div style="font-size:14px;color:#8a93a5;margin:12px 0 16px;line-height:1.4">"'+esc(p.orig)+'" is removed from the app, together with its file in the playlists folder. The songs stay on your phone.</div><div style="display:flex;gap:10px"><button class="bc" id="dn">Cancel</button><button class="bsv" id="dy" style="background:#ff5c5c">Delete</button></div>',()=>{$('dn').onclick=()=>{md.style.display='none'};$('dy').onclick=async()=>{md.style.display='none';await api('/api/pl_delete',{name:p.orig});await plLoad();page=null;renderPage();setTab(4);render();toast('Playlist deleted')}})}

/* ---- the file in the playlists folder ---- */
function plAskFiles(names){if(!names.length)return;const one=names.length==1;
 pop('<div style="font-size:18px;font-weight:500">Update the playlist file'+(one?'':'s')+'?</div><div style="font-size:14px;color:#8a93a5;margin:12px 0 16px;line-height:1.4">'+(one?'"'+esc(names[0])+'" has changed':names.length+' playlists have changed')+'. Replace the old file'+(one?'':'s')+' in your playlists folder, then import '+(one?'it':'them')+' in Samsung Music.</div><div style="display:flex;flex-direction:column;gap:10px"><button class="bsv" id="w1" style="flex:none">Replace file'+(one?'':'s')+'</button><button class="bt" id="w2" style="flex:none">Download instead</button><button class="bc" id="w3" style="flex:none;border-color:transparent">Not now</button></div>',()=>{
  $('w3').onclick=()=>{md.style.display='none'};$('w2').onclick=()=>{md.style.display='none';plDownload(names)};
  $('w1').onclick=async()=>{md.style.display='none';for(const n of names)await api('/api/pl_write',{name:n});await plLoad();toast(one?'Playlist file updated':'Playlist files updated')}})}
async function plAfterAsk(){if(!plNeed)return;plNeed=0;await plLoad()}
function plDownload(names){const a=document.createElement('a');a.href=names.length==1?'/api/pl_file?name='+encodeURIComponent(names[0]):'/api/pl_zip?names='+encodeURIComponent(JSON.stringify(names));a.download='';document.body.appendChild(a);a.click();a.remove();setTimeout(plLoad,900);toast(names.length==1?'Downloading playlist':'Downloading '+names.length+' playlists')}
function editPlPick(){if(!PL.length){toast('No playlists yet');return}go({k:'pll',mode:'edit',psel:new Set()})}
function exportPlPick(){if(!PL.length){toast('No playlists yet');return}go({k:'pll',mode:'export',psel:new Set()})}
async function plImportRun(files){const r=await api('/api/pl_import',{files,commit:0});if(r.error||!r.items){pop('<div style="word-break:break-word">'+esc(r.error||'Could not read the file')+'</div>'+okb());return}
 pop('<div style="font-size:18px;font-weight:500">Import playlist'+(r.items.length==1?'':'s')+'</div>'+r.items.map(it=>'<div style="margin-top:14px"><div style="font-size:15px;word-break:break-word">'+esc(it.name)+'</div><div class="s">'+it.found+' of '+it.total+' songs found on this phone</div>'+(it.missing.length?'<div class="s" style="margin-top:4px;word-break:break-word;line-height:1.4">Not found: '+it.missing.slice(0,5).map(esc).join(', ')+(it.total-it.found>5?' and '+(it.total-it.found-5)+' more':'')+'</div>':'')+'</div>').join('')+'<div style="display:flex;gap:10px;margin-top:18px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Import</button></div>',()=>{
  $('ac').onclick=()=>{md.style.display='none'};$('ax').onclick=async()=>{md.style.display='none';const x=await api('/api/pl_import',{files,commit:1});if(x.error){pop('<div>'+esc(x.error)+'</div>'+okb());return}await plLoad();page=null;renderPage();setTab(4);render();toast(files.length==1?'Playlist imported':files.length+' playlists imported')}})}
function plImportBrowser(){const f=$('fm3');f.onchange=async e=>{const fl=[...e.target.files];e.target.value='';if(!fl.length)return;const files=[];for(const x of fl)files.push({name:x.name,text:await x.text()});plImportRun(files)};f.click()}
function plPickFiles(r){const sel=new Set(r.files),draw=()=>{$('cd').innerHTML='<div style="font-size:18px;font-weight:500;margin-bottom:8px">Choose playlists</div><div style="max-height:52dvh;overflow-y:auto">'+r.files.map((f,i)=>{const on=sel.has(f);return'<div class="r'+(on?' sel':'')+'" data-pf="'+i+'" style="padding:10px 8px"><div class="art'+(on?' on':'')+'" style="width:30px;height:30px;border-radius:8px">'+(on?'<span class="tk2">'+ic('check',18)+'</span>':'')+'</div><div class="t wrap">'+esc(f)+'</div></div>'}).join('')+'</div><div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Import</button></div>';
  $('ac').onclick=()=>{md.style.display='none'};$('ax').onclick=()=>{if(!sel.size){toast('Select a playlist first');return}md.style.display='none';plImportRun([...sel].map(f=>({path:r.path+'/'+f})))};
  $('cd').querySelectorAll('[data-pf]').forEach(el=>el.onclick=()=>{const f=r.files[+el.dataset.pf];sel.has(f)?sel.delete(f):sel.add(f);draw()})};draw()}
function importPl(){pop('<div style="font-size:18px;font-weight:500;margin-bottom:6px">Import playlist</div><button class="bsv" style="width:100%;margin-top:10px;flex:none" id="i1">Choose a folder</button><button class="bc" style="width:100%;margin-top:10px;flex:none" id="i2">Choose a file in the browser</button><button class="bc" style="width:100%;margin-top:10px;flex:none;border-color:transparent" id="i3">Cancel</button>',()=>{
 $('i3').onclick=()=>{md.style.display='none'};$('i2').onclick=()=>{md.style.display='none';plImportBrowser()};
 $('i1').onclick=async()=>{pop('<div style="font-size:18px">Opening the folder picker…</div><div style="color:#8a93a5;margin-top:10px;font-size:14px">Choose the folder with your exported playlists, then tap Use this folder.</div>');const r=await api('/api/pl_pick',{});
  if(r.error||!r.files){pop('<div style="word-break:break-word">'+esc(r.error||'No folder chosen')+'</div><button class="bsv" style="width:100%;margin-top:14px;flex:none" id="i4">Choose a file in the browser</button><button class="bc" style="width:100%;margin-top:10px;flex:none;border-color:transparent" id="i5">Cancel</button>',()=>{$('i4').onclick=()=>{md.style.display='none';plImportBrowser()};$('i5').onclick=()=>{md.style.display='none'}});return}
  if(!r.files.length){pop('<div>No playlist files (.m3u) found in that folder.</div>'+okb());return}
  plPickFiles(r)}})}
async function exportNames(){const L=ord(D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn),m).filter(x=>!x.gap&&x.t).map(x=>x.t),txt=L.join('\n');if(!L.length){toast('No songs to export');return}
 let ok=false;try{if(window.Android&&Android.copyText)ok=!!Android.copyText(txt)}catch(e){}if(!ok)try{await navigator.clipboard.writeText(txt);ok=true}catch(e){try{const ta=document.createElement('textarea');ta.value=txt;ta.style.cssText='position:fixed;left:-999px;top:0';document.body.appendChild(ta);ta.select();ok=document.execCommand('copy');ta.remove()}catch(e2){}}
 if(ok){toast(L.length+(L.length==1?' song name copied':' song names copied'));return}
 if(window.Android&&Android.saveText){Android.saveText('Song names.txt',txt);toast('Saved to your Downloads folder');return}const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([txt],{type:'text/plain'}));a.download='Song names.txt';document.body.appendChild(a);a.click();a.remove();toast('Could not copy, so it was downloaded as a file')}

/* ---- creating: pick, find similar, paste ---- */
function plAsk(cb,title,val){pop('<div style="font-size:18px;font-weight:500">'+(title||'Create new playlist')+'</div><div style="font-size:13px;color:#8a93a5;margin-top:14px">Playlist name</div><input class="in" id="nm" autocomplete="off" value="'+esc(val||'')+'"><div id="er" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 8px"></div><div style="display:flex;gap:10px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Next</button></div>',()=>{
 const i=$('nm'),er=$('er');i.focus();i.oninput=()=>er.textContent='';$('ac').onclick=()=>{md.style.display='none'};
 $('ax').onclick=()=>{const v=i.value.trim();if(!v){er.textContent='Enter a playlist name';return}if(PL.some(x=>x.name.toLowerCase()==v.toLowerCase())){er.textContent='That playlist already exists';return}md.style.display='none';cb(v)}})}
function createPl(){pop('<div style="font-size:18px;font-weight:500">Create new playlist</div><div style="display:flex;flex-direction:column;gap:10px;margin-top:16px"><button class="bsv" id="c1" style="flex:none">Pick songs</button><button class="bt" id="c2" style="flex:none">Find similar songs</button><button class="bt" id="c3" style="flex:none">Paste an AI list</button><button class="bc" id="c4" style="flex:none;border-color:transparent">Cancel</button></div>',()=>{
 $('c4').onclick=()=>{md.style.display='none'};$('c1').onclick=()=>{md.style.display='none';plAsk(n=>go(np({k:'pk',mode:'plnew',name:n})))};$('c2').onclick=()=>similarPl(false);$('c3').onclick=()=>{exportNames();pasteAi()}})}
const wset=s=>[...new Set(nz(s).split(/[^\p{L}\p{N}]+/u).filter(Boolean).map(skel).filter(Boolean))],wkey=a=>[...a].sort().join(' ');
function mIdx(){if(_miD===D&&_mi)return _mi;_miD=D;_mi=[];D.forEach((d,i)=>{if(d.rn)return;const all=wset(d.t+' '+(d.a||'')),p=String(d.t).lastIndexOf(' - ');_mi.push({i,as:new Set(all),k:wkey(all),tk:wkey(wset(p>0?d.t.slice(0,p):d.t))})});return _mi}
function matchSong(t,a){const X=mIdx(),q=wset(a?t+' '+a:t),qs=new Set(q),qk=wkey(q),tt=wkey(wset(t)),as=a?wset(a):[];let best=-1,bs=0;if(!qs.size)return -1;
 for(const e of X){if(e.k==qk)return e.i;if(a&&as.length&&e.tk==tt&&as.some(w=>e.as.has(w)))return e.i;if(!a&&e.tk==qk)return e.i;
  let n=0;qs.forEach(w=>{if(e.as.has(w))n++});const sc=n/Math.min(qs.size,e.as.size||1);if(n>=2&&sc>=.85&&sc>bs){bs=sc;best=e.i}}
 return best}
function similarPl(addTo){md.style.display='none';go(np({k:'pk',mode:'simseed',addTo:!!addTo}))}
async function simSearch(){const p=page;if(!p.sel.size){toast('Pick a song first');return}
 const i=[...p.sel][0],d=D[i],t=String(d.t),k=t.lastIndexOf(' - '),title=k>0?t.slice(0,k):t,artist=d.a||(k>0?t.slice(k+3).split(', ')[0]:'');
 pop('<div style="font-size:18px;font-weight:500">Searching…</div><div style="display:flex;align-items:center;gap:10px;margin-top:16px;color:#8a93a5;font-size:14px"><span class="spn"></span>Asking music websites for similar songs</div>');
 const r=await api('/api/pl_similar',{title,artist});
 if(r.error||!r.items){pop('<div style="word-break:break-word">'+esc(r.error||'Nothing found')+'</div>'+okb());return}
 const have=new Set(p.addTo&&p.prev?p.prev.rows.map(x=>x.i):[]),ids=[],seen=new Set([i]),miss=[];
 r.items.forEach(x=>{const j=matchSong(x.t,x.a);if(j>=0){if(!seen.has(j)&&!have.has(j)){seen.add(j);ids.push(j)}}else miss.push(x.a?x.t+' - '+x.a:x.t)});
 const src=(r.sources||[]).join(', ');
 try{if(!r.key&&!localStorage.getItem('lfHint')){localStorage.setItem('lfHint','1');toast('Tip: a free Last.fm key in Advanced settings gives better results')}}catch(e){}
 if(!ids.length){plInfo('No songs found',r.items.length+' similar songs were found online'+(src?' ('+src+')':'')+', but none of them are on your phone'+(p.addTo?' or are already in this playlist':'')+'.',miss,'Found online, not on your phone');return}
 const q=np({k:'pk',mode:'simpick',addTo:p.addTo,seed:i,only:new Set(ids),title:'Similar to '+(r.found.t||title)});q.prev=p.prev;q.sel=new Set(ids);q.ord=ids.map(x=>'s:'+x);md.style.display='none';page=q;renderPage();
 if(miss.length)setTimeout(()=>plInfo(ids.length+(ids.length==1?' song':' songs')+' found on your phone',r.items.length+' similar songs were found online'+(src?' ('+src+')':'')+'. '+miss.length+' of them are not on your phone.',miss,'Found online, not on your phone'),150)}
function simAdd(){const p=page,ids=[p.seed].concat(plExpand(p.ord)).filter((x,j,a)=>a.indexOf(x)==j);
 if(p.addTo&&p.prev){const ed=p.prev,ex=new Set(ed.rows.map(r=>r.i)),add=ids.filter(i=>!ex.has(i));add.forEach(i=>ed.rows.push(mk(i,String(ed.rows.length+1))));plRenum(ed);page=ed;renderPage();toast(add.length?add.length+(add.length==1?' song added':' songs added'):'Those songs are already in the playlist')}
 else openNewPl(plUniq(p.title),ids)}
function plMore(){pop('<div style="font-size:18px;font-weight:500;margin-bottom:12px">Playlist options</div><button class="bt" id="m1" style="width:100%;flex:none">Add more similar songs</button><button class="bc" id="m2" style="width:100%;margin-top:10px;flex:none;border-color:transparent">Cancel</button>',()=>{$('m2').onclick=()=>{md.style.display='none'};$('m1').onclick=()=>similarPl(true)})}
const cleanLine=s=>s.replace(/\*\*|__|`/g,'').replace(/^\s*(?:\d+\s*[.)\-:]|[-*•·])\s*/,'').replace(/\s*[–—]\s*/g,' - ').replace(/^["“”']+|["“”']+$/g,'').trim();
const plUniq=n=>{let r=n,k=2;while(PL.some(x=>x.name.toLowerCase()==r.toLowerCase()))r=n+' ('+k+++')';return r};
function plReadMore(names,title){$('md2').style.display='flex';$('cd2').innerHTML='<div style="font-size:18px;font-weight:500;margin-bottom:10px">'+esc(title)+'</div><div style="font-size:14px;line-height:1.6;word-break:break-word;max-height:50dvh;overflow-y:auto">'+names.map(esc).join('<br>')+'</div><div style="display:flex;justify-content:center;margin-top:16px"><button class="bsv" id="cl2" style="flex:none;padding:10px 36px">Close</button></div>';$('cl2').onclick=()=>{$('md2').style.display='none';md.style.display='none'}}
function plInfo(title,text,names,rmTitle){pop('<div style="font-size:18px;font-weight:500">'+esc(title)+'</div><div style="font-size:14px;color:#8a93a5;margin:10px 0 14px;line-height:1.45">'+esc(text)+'</div>'+(names.length?'<div id="rm1" role="button" style="color:#38a0ff;font-size:15px;cursor:pointer;display:inline-block;margin-bottom:16px">Read more</div>':'')+'<div style="display:flex;justify-content:flex-end"><button class="bsv" id="ok1" style="flex:none;padding:10px 28px">OK</button></div>',()=>{$('ok1').onclick=()=>{md.style.display='none'};if($('rm1'))$('rm1').onclick=()=>plReadMore(names,rmTitle)})}
function plNotFound(miss,n){plInfo(n?miss.length+(miss.length==1?' song was':' songs were')+' not found':'None of the songs were found',n?'The other '+n+(n==1?' song is':' songs are')+' in your playlist. Put them in the order you want, then save.':'None of the names you pasted match a song on this phone.',miss,'Not found')}
function pasteAi(){pop('<div style="font-size:18px;font-weight:500">Paste an AI list</div><div class="nt">Your song names are copied. Paste them into your AI and ask for a playlist, then paste its answer here, one song per line.</div><textarea class="in" id="pt" rows="9" style="resize:none"></textarea><div style="display:flex;gap:10px;margin-top:12px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Next</button></div>',()=>{
 $('ac').onclick=()=>{md.style.display='none'};
 $('ax').onclick=()=>{const L=$('pt').value.split(/\r?\n/).map(cleanLine).filter(Boolean);if(!L.length){toast('Paste a list first');return}
  const ids=[],seen=new Set(),miss=[];L.forEach(x=>{const i=matchSong(x);if(i<0)miss.push(x);else if(!seen.has(i)){seen.add(i);ids.push(i)}});
  md.style.display='none';
  if(ids.length)openNewPl(plUniq('AI playlist'),ids,{dl:1});
  if(miss.length)setTimeout(()=>plNotFound(miss,ids.length),150)}})}

/* ---- long press to select in the export list; hold-to-select reset ---- */
pg.addEventListener('pointerdown',e=>{const r=e.target.closest('[data-pll]');if(!r||!page||page.k!='pll'||page.mode!='export')return;ep0=[e.clientX,e.clientY];elt=setTimeout(()=>{elt=null;plong=1;page.psel.add(decodeURIComponent(r.dataset.pll));rp()},350)});
pg.addEventListener('pointermove',e=>{if(elt&&Math.hypot(e.clientX-ep0[0],e.clientY-ep0[1])>8){clearTimeout(elt);elt=null}});
['pointerup','pointercancel'].forEach(n=>pg.addEventListener(n,()=>{clearTimeout(elt);elt=null;setTimeout(()=>{plong=0},150)}));
$('ebc').onclick=()=>{page.psel.clear();rp()};
$('ebs').onclick=()=>{const n=[...page.psel];page.psel.clear();rp();plDownload(n)};
ls.addEventListener('change',e=>{if(e.target.id=='lfk'){ST.lastfm=e.target.value.trim();api('/api/settings',{lastfm:ST.lastfm}).then(()=>toast('Saved'))}});

/* ================= v3 additions ================= */
const alIds=n=>D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===n).sort((x,y)=>(+D[x].tr||99)-(+D[y].tr||99));
const arIds=n=>D.map((d,i)=>i).filter(i=>!D[i].rn&&(D[i].a||'Unknown')===n);
const allSel=L=>L.length>0&&L.every(i=>page.sel.has(i));
function togAll(L){const all=allSel(L);L.filter(i=>all||!page.sel.has(i)).forEach(i=>togSel(page.sel,i,'s:'+i))}
const pkSong=i=>{const on=page.sel.has(i);return'<div class="tk'+(on?' sel':'')+'" data-p="'+i+'"><div class="nm" style="width:34px">-</div><div style="flex:1;min-width:0"><div class="t" style="font-size:16px">'+esc(D[i].t)+'</div></div>'+(on?'<span style="color:#38a0ff;display:flex;padding-right:6px">'+ic('check',20)+'</span>':'')+'</div>'};
function albBlock(n,L){const on=allSel(L),art=[...new Set(L.map(i=>D[i].a))].join(', ');
 return'<div class="ab2"><div class="r'+(on?' sel':'')+'" data-pall="'+L.join(',')+'" style="flex-direction:column;align-items:center;justify-content:center;gap:0;padding:12px 10px"><div class="art xl'+(on?' on':'')+'">'+ic('music',36)+img(firstP(L))+(on?'<span class="tk2">'+ic('check',32)+'</span>':'')+'</div><div class="an" style="padding:8px 0 0;font-size:18px;text-align:center">'+esc(n||'Unknown album')+'</div><div class="aa" style="margin:2px 0 0;font-size:12px;text-align:center">'+esc(art)+'</div></div>'+L.map(pkSong).join('')+'</div>'}
function pkDetail(){const o=page.open;let h='';
 if(o.k=='al')h=albBlock(o.n,alIds(o.n));
 else{const L=arIds(o.n),by=(x,y)=>(+D[x].tr||99)-(+D[y].tr||99),als=[...new Set(L.map(i=>D[i].al).filter(Boolean))],single=L.filter(i=>!D[i].al);
  h='<div class="pt" style="text-align:center;padding:0 16px 8px">'+esc(o.n)+'</div>'+als.map(a=>albBlock(a,L.filter(i=>D[i].al===a).sort(by))).join('<div style="height:18px"></div>')+(single.length?'<div class="aa" style="margin:'+(als.length?'22px':'4px')+' 0 6px">Songs</div>'+single.map(pkSong).join(''):'')}
 return h+'<div style="height:110px"></div>'}
function fillDetail(){const l=$('pkl');if(!l)return;const st=l.scrollTop;l.innerHTML=pkDetail();l.scrollTop=st}
pg.addEventListener('contextmenu',e=>{if(e.target.closest('.er')&&!e.target.isContentEditable)e.preventDefault()});

/* ---- advanced settings: the folders every stage of the app uses ---- */
const ADV=[['dest','Music folder (all your songs)'],['playlists','Playlists folder']];
async function advSet(){const s=await api('/api/settings');if(s&&s.eff)ST=Object.assign(ST,s);
 pop('<div style="font-size:18px;font-weight:500">Advanced settings</div><div class="sh" style="margin-top:14px">Folders the app uses</div>'+ADV.map(x=>'<div class="r" data-adv="'+x[0]+'" style="margin-top:8px;padding:10px 12px;background:#151a23"><div style="min-width:0"><div class="t">'+x[1]+'</div><div class="s" style="word-break:break-all;white-space:normal">'+esc((ST.eff||{})[x[0]]||'')+'</div></div></div>').join('')+'<div class="nt">App folder (the app and its settings live here): '+esc((ST.eff||{}).app||'')+'</div><div class="sh" style="margin-top:18px">File types that count as songs</div><div style="display:flex;flex-wrap:wrap;gap:8px">'+ST.all.map(k=>{const on=ST.types.includes(k);return'<div class="ck'+(on?' on':'')+'" data-ty="'+k+'"><div class="bx">'+(on?'✓':'')+'</div>'+k.toUpperCase()+'</div>'}).join('')+'</div><div class="sh" style="margin-top:18px">Last.fm key (optional)</div><input class="in" id="lfk2" autocomplete="off" placeholder="Helps Find similar songs" value="'+esc(ST.lastfm||'')+'"><div class="nt">A free key gives better similar-song results. <a href="https://www.last.fm/api/account/create" target="_blank" style="color:#38a0ff">Get one at last.fm</a>: sign in, give the app any name, and paste the API key here.</div><div style="display:flex;justify-content:center;margin-top:16px"><button class="bsv" id="advc" style="flex:none;padding:10px 36px">Close</button></div>',()=>{
  $('advc').onclick=()=>{md.style.display='none'};cd.querySelectorAll('[data-adv]').forEach(r=>r.onclick=()=>advEdit(r.dataset.adv));
  cd.querySelectorAll('[data-ty]').forEach(c=>c.onclick=()=>{const k=c.dataset.ty;if(ST.types.includes(k)&&ST.types.length==1){toast('Keep at least one file type');return}ST.types=ST.types.includes(k)?ST.types.filter(x=>x!=k):[...ST.types,k];api('/api/settings',{types:ST.types}).then(()=>load());advSet()});
  $('lfk2').onchange=e=>{ST.lastfm=e.target.value.trim();api('/api/settings',{lastfm:ST.lastfm}).then(()=>toast('Saved'))}})}
function advEdit(k){const lab=ADV.find(x=>x[0]==k)[1],cur=(ST.eff||{})[k]||'';
 pop('<div style="font-size:18px;font-weight:500">'+lab+' folder</div><div class="k">Full path. Change the last part to rename the folder.</div><input class="in" id="ap" autocomplete="off" value="'+esc(cur)+'"><div id="aer" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 6px"></div><button class="bt" id="ab" style="width:100%;flex:none">Choose another folder</button>'+(k=='dest'?'':'<button class="bt" id="ad" style="width:100%;margin-top:8px;flex:none">Use the default</button>')+'<div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="ax1">Back</button><button class="bsv" id="ax2">Save</button></div>',()=>{
  $('ax1').onclick=advSet;$('ab').onclick=()=>chooseFolder(k);
  if($('ad'))$('ad').onclick=async()=>{const r=await api('/api/setdir',{which:k,path:''});if(r.error){$('aer').textContent=r.error;return}await advSet()};
  $('ax2').onclick=async()=>{const v=$('ap').value.trim();if(!v){$('aer').textContent='Enter a folder path';return}const r=await api('/api/setdir',{which:k,path:v,move:1});if(r.error){$('aer').textContent=r.error;return}toast('Saved');await load();await advSet()}})}
ls.addEventListener('click',e=>{if(e.target.closest('#adv'))advSet();if(e.target.closest('#rnset'))setupAsk(1)});
(function(){function show(m){try{if(window.Android&&Android.logError)Android.logError(m)}catch(e){}try{fetch('/api/log',{method:'POST',body:JSON.stringify({msg:m})})}catch(e){}let b=document.getElementById('crashbox');if(!b){b=document.createElement('div');b.id='crashbox';b.style.cssText='position:fixed;left:8px;right:8px;top:8px;z-index:99999;background:#5a1620;color:#fff;border-radius:12px;padding:12px;font:12px/1.35 monospace;max-height:50vh;overflow:auto;white-space:pre-wrap;word-break:break-word';document.body.appendChild(b)}b.textContent='Something went wrong (saved to the log file). Tap to close.\n\n'+m;b.onclick=()=>b.remove()}window.__crash=show;window.addEventListener('error',e=>show((e.message||'error')+' at line '+(e.lineno||'?')));window.addEventListener('unhandledrejection',e=>show('Promise error: '+((e.reason&&e.reason.message)||e.reason)));window.androidBack=function(){try{if(md.style.display=='flex'){md.style.display='none';return true}if(page&&page.prev){page=page.prev;mn.style.display='none';renderPage();return true}}catch(e){}return false}})();
function rnReview(){const by=pmap(),seen=new Set(),rows=[];(page.rev||[]).forEach(x=>{const i=by.get(x.path);if(i!==undefined&&!seen.has(i)){seen.add(i);rows.push({i,why:x.why,tag:0})}});
 D.forEach((d,i)=>{if(!d.rn&&d.ma=='review'&&!seen.has(i)){seen.add(i);rows.push({i,why:'',tag:1})}});
 if(!rows.length)return'<div style="padding:24px 12px;color:#8a93a5;font-size:14px;line-height:1.5">No songs to review.</div>';
 return(rows.some(x=>x.tag)?'<div style="display:flex;justify-content:flex-end;padding:0 8px 8px"><button class="bt" id="rtry" style="flex:none;padding:8px 14px">Rename these again</button></div>':'')+rows.map(x=>'<div class="r'+((open()&&x.i===cur)?' sel':'')+'" data-i="'+x.i+'">'+tl(0,D[x.i].p)+'<div style="min-width:0"><div class="t">'+esc(get(x.i,'t'))+'</div><div class="s">'+esc(x.tag?'Marked to review':'Will be marked to review'+(x.why?': '+x.why:''))+'</div></div></div>').join('')}
async function rnRetry(){const ps_=D.filter(d=>!d.rn&&d.ma=='review').map(d=>d.p);if(!ps_.length)return;await api('/api/review_retry',{paths:ps_});dropRn();page=null;await load();quick()}
let sdSel=null;
function setupAsk(fromSet){
 sdSel=null;let on=!!(fromSet&&ST.move);if(on&&ST.dest)sdSel={path:ST.dest};
 const shortP=p=>String(p||'').replace('/storage/emulated/0','Internal storage');
 pop('<div style="font-size:18px;font-weight:500">After renaming</div><div style="font-size:14px;color:#8a93a5;margin:10px 0 14px;line-height:1.45">By default, renamed songs stay where they are.</div><div class="ck'+(on?' on':'')+'" id="smv" style="align-items:flex-start"><div class="bx" style="margin-top:2px;flex:none">'+(on?'✓':'')+'</div><div>Move songs to a dedicated folder after renaming them</div></div><div id="sfl" style="display:'+(on?'block':'none')+';margin-top:14px"><div class="nt" id="sfp" style="margin:0 0 10px;word-break:break-all">'+(sdSel?esc(shortP(sdSel.path)):'No folder chosen yet')+'</div><div style="display:flex;gap:10px"><button class="bt" id="sfn">Create a new folder</button><button class="bt" id="sfc">Choose a folder</button></div><div id="sfm" style="display:none;margin-top:12px"><div style="font-size:13px;color:#8a93a5">Folder name (it is created inside Music)</div><input class="in" id="sfi" autocomplete="off" value="Renamed songs"><button class="bsv" id="sfk" style="width:100%;margin-top:10px;flex:none">Use this name</button></div></div><div id="sfe" style="font-size:13px;color:#ff9a9a;min-height:18px;margin-top:10px"></div><div style="display:flex;gap:10px;margin-top:6px">'+(fromSet?'<button class="bc" id="sfx">Cancel</button>':'')+'<button class="bsv" id="sgo">Continue</button></div>',()=>{
  const er=t=>{$('sfe').textContent=t||''};
  $('smv').onclick=()=>{on=!on;$('smv').classList.toggle('on',on);$('smv').querySelector('.bx').textContent=on?'✓':'';$('sfl').style.display=on?'block':'none';er('')};
  $('sfn').onclick=()=>{$('sfm').style.display='block';$('sfi').focus();er('')};
  $('sfk').onclick=()=>{const nm=$('sfi').value.replace(/[\\\/:*?"<>|]/g,'').trim();if(!nm){er('Enter a folder name');return}sdSel={name:nm};$('sfp').textContent='New folder: Music/'+nm;$('sfm').style.display='none';er('')};
  $('sfc').onclick=async()=>{er('');const r=await api('/api/pick_path',{});if(r&&r.path){sdSel={path:r.path};$('sfp').textContent=shortP(r.path);$('sfm').style.display='none'}else er((r&&r.error)||'No folder chosen')};
  if($('sfx'))$('sfx').onclick=()=>{md.style.display='none'};
  $('sgo').onclick=async()=>{if(on&&!sdSel){er('Choose or create a folder first');return}const r=await api('/api/setup',{move:on?1:0,path:(sdSel&&sdSel.path)||'',name:(sdSel&&sdSel.name)||''});if(!r||r.error){er((r&&r.error)||'Could not save');return}md.style.display='none';await load();toast(on?'Renamed songs will be moved to '+String(r.path||'').split('/').pop():'Renamed songs will stay where they are')};
 })}
window.androidBack=function(){try{
 if($('fp').style.display=='flex'){$('fp').style.display='none';return true}
 const dlg=x=>{if(x.style.display!='flex')return false;const bs=[...x.querySelectorAll('button')],c=bs.find(b=>/^cancel$/i.test(b.textContent.trim()))||bs.find(b=>/^(ok|close)$/i.test(b.textContent.trim()));if(c)c.click();return true};
 if(dlg($('md2'))||dlg(md))return true;
 if(mn.style.display=='block'){mn.style.display='none';return true}
 const ae=document.activeElement;if(ae&&ae.isContentEditable){ae.blur();return true}
 if(open()){closeP();return true}
 if(page){
  if(page.k=='pll'&&page.psel&&page.psel.size){page.psel.clear();rp();return true}
  if(asel.size){exitAs();return true}
  if(page.k=='rn'&&ps.size){ps.clear();renderPage();return true}
  if(page.k=='rn'){$('rc').click();return true}
  if(page.k=='pk'&&page.open){page.open=null;renderPage();return true}
  if(page.k=='pk'||page.k=='ed'||page.k=='ped'){$('xc').click();return true}
  asel.clear();if(!msOn)mb.style.display='none';page=page.prev||null;renderPage();return true}
 if(msOn){exitMs();return true}
 if(tabHist.length){goTab(tabHist.pop(),0);return true}
 if(tab!=0){goTab(0,0);return true}
 return true}catch(e){return true}};
fabU();load().then(async()=>{await plLoad();plSync()});
api('/api/settings').then(s=>{if(s&&!s.error&&!s.setup)setupAsk(0)});
</script></body></html>
"""

CLEANER_B64 = """
IiIiCk11c2ljIGNsZWFuZXIgdjYgZm9yIFRlcm11eCAoQW5kcm9pZCkuCgpGaW5hbCBuYW1lIGFu
ZCB0YWdzOiAgIFRpdGxlIC0gQXJ0aXN0MSwgQXJ0aXN0MgoKICBweXRob24gbXVzaWNfY2xlYW5l
ci5weSAgICAgICAgICBEUlkgUlVOOiBzaG93cyB0aGUgcGxhbiwgY2hhbmdlcyBub3RoaW5nCiAg
cHl0aG9uIG11c2ljX2NsZWFuZXIucHkgLS1nbyAgICAgcmVhbCBydW4sIHRoZW4gYXNrcyBhYm91
dCBzb25ncyBpbiAiUmV2aWV3IE5vdyIKICBweXRob24gbXVzaWNfY2xlYW5lci5weSAtLWFzayAg
ICBvbmx5IGFzayBhYm91dCB0aGUgc29uZ3MgYWxyZWFkeSBpbiAiUmV2aWV3IE5vdyIKICBweXRo
b24gbXVzaWNfY2xlYW5lci5weSAtLWNoZWNrICBsb29rIGZvciBicm9rZW4gZmlsZXMgaW4gRG9u
ZSAvIFJldmlldyBOb3cgLyBUbyByZXZpZXcKICBweXRob24gbXVzaWNfY2xlYW5lci5weSAtLXJl
ZG8gICBydW4gdGhlIGJhdGNoIGFnYWluIG9uIHRoZSBzb25ncyBpbiAiVG8gcmV2aWV3IiAoYWRk
IC0tZ28gZm9yIHJlYWwpCgpOZXZlciBkZWxldGVzIGFueXRoaW5nLgogIERvbmUgICAgICAgICAg
ZmluaXNoZWQgc29uZ3MKICBSZXZpZXcgTm93ICAgIG5hbWVzIHdpdGggKGJyYWNrZXRzKSBvciAi
cXVvdGVzIjogeW91IGFuc3dlciBZIC8gTiAvIFMgZm9yIGVhY2gKICBUbyByZXZpZXcgICAgIGNh
bid0IHRlbGwgd2hlcmUgdGhlIGFydGlzdCBlbmRzCiIiIgppbXBvcnQgaHRtbAppbXBvcnQganNv
bgppbXBvcnQgb3MKaW1wb3J0IGRpZmZsaWIsIHVuaWNvZGVkYXRhCmltcG9ydCByZQppbXBvcnQg
c2h1dGlsCmltcG9ydCBzdWJwcm9jZXNzCmltcG9ydCBzeXMKaW1wb3J0IHVuaWNvZGVkYXRhCmZy
b20gY29sbGVjdGlvbnMgaW1wb3J0IENvdW50ZXIKZnJvbSBkaWZmbGliIGltcG9ydCBTZXF1ZW5j
ZU1hdGNoZXIKCmltcG9ydCBtdXRhZ2VuCmltcG9ydCBtdXRhZ2VuLm1wMwpmcm9tIG11dGFnZW4u
aWQzIGltcG9ydCBJRDMsIElEM05vSGVhZGVyRXJyb3IsIFRJVDIsIFRQRTEsIFRQRTIKCkJBU0Ug
PSAiL3N0b3JhZ2UvZW11bGF0ZWQvMCIKRE9XTkxPQURTID0gQkFTRSArICIvRG93bmxvYWQvVGVz
dCIKTVVTSUMgPSBCQVNFICsgIi9Eb3dubG9hZC9Eb25lIgpSRVZJRVcgPSBCQVNFICsgIi9Eb3du
bG9hZC9UbyByZXZpZXciClJFVklFV19OT1cgPSBCQVNFICsgIi9Eb3dubG9hZC9SZXZpZXcgTm93
IgojIEZvbGRlcnMgc2Nhbm5lZCB0byBsZWFybiBob3cgeW91ciBhcnRpc3RzIGFyZSBzcGVsbGVk
CkxJQl9ESVJTID0gW0JBU0UgKyAiL011c2ljIiwgQkFTRSArICIvRG93bmxvYWQiXQoKU09VUkNF
ID0gUkVWSUVXIGlmICItLXJlZG8iIGluIHN5cy5hcmd2IGVsc2UgRE9XTkxPQURTICAjIHdoaWNo
IGZvbGRlciB0aGUgYmF0Y2ggcmVhZHMKQVJUSVNUU19GSUxFID0gb3MucGF0aC5leHBhbmR1c2Vy
KCJ+L2FydGlzdHMudHh0IikKQ0FDSEVfRklMRSA9IG9zLnBhdGguZXhwYW5kdXNlcigifi8ubXVz
aWNfY2xlYW5lcl9jYWNoZS5qc29uIikKR08gPSAiLS1nbyIgaW4gc3lzLmFyZ3YKQVNLX09OTFkg
PSAiLS1hc2siIGluIHN5cy5hcmd2CkNIRUNLX09OTFkgPSAiLS1jaGVjayIgaW4gc3lzLmFyZ3YK
UkVETyA9ICItLXJlZG8iIGluIHN5cy5hcmd2CkVYVFMgPSAoIi5tcDMiLCAiLm00YSIsICIuZmxh
YyIsICIub2dnIikKCklOUExBQ0UgPSBUcnVlICAjIHNvbmdzIGFyZSByZW5hbWVkIHdoZXJlIHRo
ZXkgYXJlOyBhIGhpZGRlbiB0YWcgc2F5cyB3aGF0IGhhcHBlbmVkIHRvIGVhY2ggb25lCgoKZGVm
IHNvbmdfc3RhdGUocGF0aCk6CiAgICAiIiJUaGUgaGlkZGVuIHRhZyBvbmx5IHRoaXMgYXBwIHJl
YWRzOiAnMScgcmVuYW1lZCwgJ3JldmlldycgdG8gcmV2aWV3LCAnbm93JyByZXZpZXcgbm93LCAn
JyB1bnRvdWNoZWQuIiIiCiAgICB0cnk6CiAgICAgICAgZXh0ID0gb3MucGF0aC5zcGxpdGV4dChw
YXRoKVsxXS5sb3dlcigpCiAgICAgICAgaWYgZXh0ID09ICIubXAzIjoKICAgICAgICAgICAgZiA9
IElEMyhwYXRoKS5nZXQoIlRYWFg6TVVTSUNBUFAiKQogICAgICAgICAgICByZXR1cm4gc3RyKGYu
dGV4dFswXSkgaWYgZiBpcyBub3QgTm9uZSBhbmQgZi50ZXh0IGVsc2UgIiIKICAgICAgICBpZiBl
eHQgaW4gKCIubTRhIiwgIi5tcDQiKToKICAgICAgICAgICAgZnJvbSBtdXRhZ2VuLm1wNCBpbXBv
cnQgTVA0CiAgICAgICAgICAgIHYgPSBNUDQocGF0aCkuZ2V0KCItLS0tOmNvbS5hcHBsZS5pVHVu
ZXM6TVVTSUNBUFAiKQogICAgICAgICAgICByZXR1cm4gYnl0ZXModlswXSkuZGVjb2RlKCJ1dGYt
OCIsICJpZ25vcmUiKSBpZiB2IGVsc2UgIiIKICAgICAgICBpZiBleHQgaW4gKCIuZmxhYyIsICIu
b2dnIik6CiAgICAgICAgICAgIGlmIGV4dCA9PSAiLmZsYWMiOgogICAgICAgICAgICAgICAgZnJv
bSBtdXRhZ2VuLmZsYWMgaW1wb3J0IEZMQUMgYXMgVkYKICAgICAgICAgICAgZWxzZToKICAgICAg
ICAgICAgICAgIGZyb20gbXV0YWdlbi5vZ2d2b3JiaXMgaW1wb3J0IE9nZ1ZvcmJpcyBhcyBWRgog
ICAgICAgICAgICB2ID0gVkYocGF0aCkuZ2V0KCJtdXNpY2FwcCIpCiAgICAgICAgICAgIHJldHVy
biBzdHIodlswXSkgaWYgdiBlbHNlICIiCiAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgIHBh
c3MKICAgIHJldHVybiAiIgoKCmRlZiBtYXJrX3N0YXRlKHBhdGgsIHN0YXRlKToKICAgICIiIldy
aXRlIChvciwgd2l0aCBhbiBlbXB0eSBzdGF0ZSwgcmVtb3ZlKSB0aGUgaGlkZGVuIHRhZy4iIiIK
ICAgIHRyeToKICAgICAgICBleHQgPSBvcy5wYXRoLnNwbGl0ZXh0KHBhdGgpWzFdLmxvd2VyKCkK
ICAgICAgICBpZiBleHQgPT0gIi5tcDMiOgogICAgICAgICAgICBmcm9tIG11dGFnZW4uaWQzIGlt
cG9ydCBUWFhYCiAgICAgICAgICAgIHRyeToKICAgICAgICAgICAgICAgIHQgPSBJRDMocGF0aCkK
ICAgICAgICAgICAgZXhjZXB0IElEM05vSGVhZGVyRXJyb3I6CiAgICAgICAgICAgICAgICB0ID0g
SUQzKCkKICAgICAgICAgICAgdC5kZWxhbGwoIlRYWFg6TVVTSUNBUFAiKQogICAgICAgICAgICBp
ZiBzdGF0ZToKICAgICAgICAgICAgICAgIHQuYWRkKFRYWFgoZW5jb2Rpbmc9MywgZGVzYz0iTVVT
SUNBUFAiLCB0ZXh0PVtzdGF0ZV0pKQogICAgICAgICAgICB0LnNhdmUocGF0aCwgdjJfdmVyc2lv
bj0zKQogICAgICAgIGVsaWYgZXh0IGluICgiLm00YSIsICIubXA0Iik6CiAgICAgICAgICAgIGZy
b20gbXV0YWdlbi5tcDQgaW1wb3J0IE1QNAogICAgICAgICAgICBmID0gTVA0KHBhdGgpCiAgICAg
ICAgICAgIGlmIHN0YXRlOgogICAgICAgICAgICAgICAgZlsiLS0tLTpjb20uYXBwbGUuaVR1bmVz
Ok1VU0lDQVBQIl0gPSBbc3RhdGUuZW5jb2RlKCldCiAgICAgICAgICAgIGVsc2U6CiAgICAgICAg
ICAgICAgICBmLnBvcCgiLS0tLTpjb20uYXBwbGUuaVR1bmVzOk1VU0lDQVBQIiwgTm9uZSkKICAg
ICAgICAgICAgZi5zYXZlKCkKICAgICAgICBlbGlmIGV4dCBpbiAoIi5mbGFjIiwgIi5vZ2ciKToK
ICAgICAgICAgICAgaWYgZXh0ID09ICIuZmxhYyI6CiAgICAgICAgICAgICAgICBmcm9tIG11dGFn
ZW4uZmxhYyBpbXBvcnQgRkxBQyBhcyBWRgogICAgICAgICAgICBlbHNlOgogICAgICAgICAgICAg
ICAgZnJvbSBtdXRhZ2VuLm9nZ3ZvcmJpcyBpbXBvcnQgT2dnVm9yYmlzIGFzIFZGCiAgICAgICAg
ICAgIGYgPSBWRihwYXRoKQogICAgICAgICAgICBpZiBzdGF0ZToKICAgICAgICAgICAgICAgIGZb
Ik1VU0lDQVBQIl0gPSBbc3RhdGVdCiAgICAgICAgICAgIGVsc2U6CiAgICAgICAgICAgICAgICBm
LnBvcCgiTVVTSUNBUFAiLCBOb25lKQogICAgICAgICAgICBmLnNhdmUoKQogICAgZXhjZXB0IEV4
Y2VwdGlvbjoKICAgICAgICBwYXNzCgojIFNhbXN1bmcgTXVzaWMgY2FuIG5vdCB0eXBlIHRoZXNl
IGNhcGl0YWwgR3JlZWsgbGV0dGVycywgc28gc3VjaCBzb25ncyBnbyB0byByZXZpZXcKTk9fVFlQ
RV9MRVRURVJTID0gIlx1MDM5YVx1MDM5YiIKSUdOT1JFX0FSVElTVFMgPSB7InVua25vd24iLCAi
PHVua25vd24+IiwgInVua25vd24gYXJ0aXN0IiwgInZhcmlvdXMgYXJ0aXN0cyJ9CiMgQXJ0aXN0
IHRhZ3MgdGhhdCBtZWFuIG5vdGhpbmcsIHNvIHRoZXkgYXJlIG5ldmVyIGNvcGllZCBpbnRvIHRo
ZSBuYW1lCkJBRF9UQUdfQVJUSVNUUyA9IHsibXVzaWMiLCAiZG93bmxvYWQiLCAiZG93bmxvYWRz
IiwgInVua25vd24iLCAiPHVua25vd24+IiwgInVua25vd24gYXJ0aXN0IiwgInZhcmlvdXMgYXJ0
aXN0cyIsICJhcnRpc3QifQoKIyAtLS0tIEVkaXQgdGhlc2Ugd2hlbmV2ZXIgeW91IHNwb3QgbmV3
IGp1bmsgLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0KSlVOS19XT1JEUyA9IHIib2Zm
aWNpYWx8bHlyaWNzP3xhdWRpb3x2aWRlb3x2aXN1YWxpW3N6XWVyfGxpdmV8aGR8aHF8NGt8Y2xp
cHx0ZWFzZXJ8Y29sb3IgY29kZWR8z4PPhM6vz4fOv865fFxkK1xzKmticHN8bXAzIgpKVU5LX1BI
UkFTRVMgPSAoCiAgICByIm9mZmljaWFsXHMrKD86bXVzaWNccyspPyg/OnZpZGVvfGF1ZGlvfGx5
cmljXHMrdmlkZW98dmlzdWFsaVtzel1lcikoPzpccytjbGlwKT8iCiAgICByInxtdXNpY1xzK3Zp
ZGVvfGx5cmljXHMrdmlkZW98dmlkZW9ccytjbGlwfGZ1bGxccysoPzpzb25nfHZpZGVvKXxmcmVl
XHMrZG93bmxvYWQiCiAgICByInx3aXRoXHMrbHlyaWNzP3xseXJpY3M/fHZpc3VhbGlbc3pdZXJ8
XGQrXHMqa2Jwc3wxMDgwcHw3MjBwfDRrfGhkfGhxfG9mZmljaWFsfM+Dz4TOr8+Hzr/OuSIKKQpT
SVRFUyA9ICgKICAgIHIiXGIoPzp3d3dcLik/W1x3LV0rXC4oPzpjb218bmV0fG9yZ3xpb3xpbmZv
fGNvfG1lfHJ1fHZpbnxjY3x0b3x0dnxwd3x4eXp8dG9wfGNsdWJ8c2l0ZXxvbmxpbmV8YXBwfGZt
fGxvbHxwcm98bGlua3xjbGlja3xidXp6fHdzfHZpcClcYiIKICAgIHIifFxiW1x3LV0qbXAzW1x3
LV0qXC5bYS16XXsyLDZ9XGIiCikKIyBCYW5kcyB3aG9zZSBuYW1lcyBjb250YWluICYgb3IgLCBv
ciAiYW5kIjoga2VlcCB0aGVtIGFzIE9ORSBhcnRpc3QKS0VFUF9UT0dFVEhFUiA9IHsKICAgICJl
YXJ0aCwgd2luZCAmIGZpcmUiLAogICAgInNpbW9uICYgZ2FyZnVua2VsIiwKICAgICJmbG9yZW5j
ZSBhbmQgdGhlIG1hY2hpbmUiLAogICAgImhhbGwgJiBvYXRlcyIsCiAgICAidHlsZXIsIHRoZSBj
cmVhdG9yIiwKfQojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLQoKIyAibGl2ZSIgaXMgb25seSByZW1vdmVk
IGF0IHRoZSBFTkQgb2YgYSBuYW1lIG9yIGFzICJsaXZlIGF0L2luL2Zyb20uLi4iCiMgc28gc29u
Z3MgbGlrZSAiTGl2ZSBGb3JldmVyIiBrZWVwIHRoZWlyIHdvcmQuCkxJVkVfVEFJTCA9IHJlLmNv
bXBpbGUoCiAgICByIlxibGl2ZVxzKyg/OmF0fGlufGZyb218b258c2Vzc2lvbnxwZXJmb3JtYW5j
ZXx2ZXJzaW9ufGFjb3VzdGljfHN0cmVhbSlcYi4qJHxbXHMtXStsaXZlJCIsCiAgICByZS5JLAop
CkJSQUNLRVQgPSByZS5jb21waWxlKHIiW1woXFtce11bXlwpXF1cfV0qW1wpXF1cfV0iKQpRVU9U
RV9DSEFSUyA9ICci4oCc4oCd4oCewqvCuycKR0FSQkxFRCA9IHJlLmNvbXBpbGUociJbw4PDgsOO
w49dW19ceDgwLVx4YmZdIikKUVVPVEVfU0VHID0gcmUuY29tcGlsZShyJ1si4oCc4oCewqtdW14i
4oCc4oCd4oCewqvCu10qWyLigJ3Cu10nKQpGRUFUX0JSQUNLRVQgPSByZS5jb21waWxlKHIiW1wo
XFtdXHMqKD86ZmVhdFwuP3xmdFwuP3xmZWF0dXJpbmd8d2l0aHx3XC4pXHMrKFteXClcXV0rKVtc
KVxdXSIsIHJlLkkpCkZFQVRfUExBSU4gPSByZS5jb21waWxlKHIiXHMrKD86ZmVhdFwuP3xmdFwu
P3xmZWF0dXJpbmd8d1wuKVxzKyguKykkIiwgcmUuSSkKQVJUSVNUX1NQTElUID0gcmUuY29tcGls
ZSgKICAgIHIiXHMrKD86ZmVhdFwuP3xmdFwuP3xmZWF0dXJpbmd8d1wuKVxzK3xccyomXHMqfFxz
K3hccyt8XHMqLFxzKnxccyo7XHMqIiwgcmUuSQopCgojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLQojIEFy
dGlzdCBzcGVsbGluZzogbWF0Y2ggRW5nbGlzaCBzcGVsbGluZ3MgdG8gdGhlIG5hbWVzIGFscmVh
ZHkgaW4geW91ciBsaWJyYXJ5CiMgLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tCkdSRUVLX1JFID0gcmUuY29t
cGlsZShyIltcdTAzNzAtXHUwM0ZGXHUxRjAwLVx1MUZGRl0iKQpHUl9ESUdSQVBIUyA9IFsKICAg
ICgizrHOuSIsICJlIiksICgizrXOuSIsICJpIiksICgizr/OuSIsICJpIiksICgiz4XOuSIsICJp
IiksICgizr/PhSIsICJ1IiksCiAgICAoIs6zzroiLCAiZyIpLCAoIs6zzrMiLCAiZyIpLCAoIs+E
z4MiLCAidHMiKSwKICAgICgiz4TOtiIsICJ0eiIpLCAoIs6xz4UiLCAiYWYiKSwgKCLOtc+FIiwg
ImVmIiksCl0KR1JfTEVUVEVSUyA9IGRpY3QoemlwKAogICAgIs6xzrLOs860zrXOts63zrjOuc66
zrvOvM69zr7Ov8+Az4HPg8+Cz4TPhc+Gz4fPiM+JIiwKICAgIFsiYSIsICJ2IiwgImciLCAiZCIs
ICJlIiwgInoiLCAiaSIsICJ0IiwgImkiLCAiayIsICJsIiwgIm0iLCAibiIsICJrcyIsICJvIiwK
ICAgICAicCIsICJyIiwgInMiLCAicyIsICJ0IiwgImkiLCAiZiIsICJoIiwgInBzIiwgIm8iXSwK
KSkKCgpkZWYgaXNfZ3JlZWsocyk6CiAgICByZXR1cm4gYm9vbChHUkVFS19SRS5zZWFyY2gocykp
CgoKZGVmIHN0cmlwX2FjY2VudHMocyk6CiAgICByZXR1cm4gIiIuam9pbihjIGZvciBjIGluIHVu
aWNvZGVkYXRhLm5vcm1hbGl6ZSgiTkZEIiwgcykgaWYgdW5pY29kZWRhdGEuY2F0ZWdvcnkoYykg
IT0gIk1uIikKCgpkZWYgcGxhaW5fZm9ybShuYW1lKToKICAgIHJldHVybiBzdHJpcF9hY2NlbnRz
KG5hbWUuY2FzZWZvbGQoKSkuc3RyaXAoKQoKCmRlZiBzb3VuZF9rZXkobmFtZSk6CiAgICAiIiJI
b3cgYSBuYW1lIFNPVU5EUywgc28gJ0hlbGVuYSBQYXBhcml6b3UnIGFuZCAnzojOu861zr3OsSDO
oM6xz4DOsc+Bzq/Ots6/z4UnIG1hdGNoLiIiIgogICAgcyA9IHBsYWluX2Zvcm0obmFtZSkKICAg
IHdvcmRzID0gW10KICAgIGZvciB3IGluIHMuc3BsaXQoKToKICAgICAgICAjIHdvcmQgc3RhcnQ6
IEdyZWVrIM68z4Avzr3PhCBhbmQgTGF0aW4gIm1wIiBzb3VuZCBsaWtlIGIgLyBkCiAgICAgICAg
dyA9IHJlLnN1YihyIl4oPzrOvM+AfG1wKSIsICJiIiwgdykKICAgICAgICB3ID0gcmUuc3ViKHIi
Xs69z4QiLCAiZCIsIHcpCiAgICAgICAgdyA9IHcucmVwbGFjZSgizrzPgCIsICJtcCIpLnJlcGxh
Y2UoIs69z4QiLCAibnQiKQogICAgICAgIHdvcmRzLmFwcGVuZCh3KQogICAgcyA9ICIgIi5qb2lu
KHdvcmRzKQogICAgZm9yIGcsIGwgaW4gR1JfRElHUkFQSFM6CiAgICAgICAgcyA9IHMucmVwbGFj
ZShnLCBsKQogICAgcyA9ICIiLmpvaW4oR1JfTEVUVEVSUy5nZXQoYywgYykgZm9yIGMgaW4gcykK
ICAgIGZvciBhLCBiIGluICgoInBoIiwgImYiKSwgKCJ0aCIsICJ0IiksICgiY2giLCAiaCIpLCAo
ImtoIiwgImgiKSwgKCJvdSIsICJ1IiksCiAgICAgICAgICAgICAgICAgKCJlaSIsICJpIiksICgi
b2kiLCAiaSIpLCAoImFpIiwgImUiKSwgKCJlZSIsICJpIiksICgieSIsICJpIiksCiAgICAgICAg
ICAgICAgICAgKCJjIiwgImsiKSwgKCJ3IiwgInYiKSwgKCJ4IiwgImtzIiksICgiaiIsICJpIikp
OgogICAgICAgIHMgPSBzLnJlcGxhY2UoYSwgYikKICAgIHMgPSBzLnJlcGxhY2UoImgiLCAiIikK
ICAgIHMgPSByZS5zdWIociJbXmEteiBdIiwgIiIsIHMpCiAgICBzID0gcmUuc3ViKHIiKC4pXDEr
IiwgciJcMSIsIHMpCiAgICByZXR1cm4gcmUuc3ViKHIiXHMrIiwgIiAiLCBzKS5zdHJpcCgpCgoK
Y2xhc3MgQXJ0aXN0SW5kZXg6CiAgICBkZWYgX19pbml0X18oc2VsZiwgY291bnRzKToKICAgICAg
ICBzZWxmLmNvdW50cyA9IGNvdW50cwogICAgICAgIHNlbGYucGxhaW4gPSB7fQogICAgICAgIHNl
bGYuZ3JlZWsgPSBbXQogICAgICAgIHNlbGYubWF0Y2hlcyA9IHt9CiAgICAgICAgZm9yIG5hbWUs
IGMgaW4gY291bnRzLml0ZW1zKCk6CiAgICAgICAgICAgIHAgPSBwbGFpbl9mb3JtKG5hbWUpCiAg
ICAgICAgICAgIGlmIHAgbm90IGluIHNlbGYucGxhaW4gb3IgYyA+IGNvdW50c1tzZWxmLnBsYWlu
W3BdXToKICAgICAgICAgICAgICAgIHNlbGYucGxhaW5bcF0gPSBuYW1lCiAgICAgICAgICAgIGlm
IGlzX2dyZWVrKG5hbWUpOgogICAgICAgICAgICAgICAgc2VsZi5ncmVlay5hcHBlbmQoKHNvdW5k
X2tleShuYW1lKSwgbmFtZSkpCgogICAgZGVmIGZ1enp5X2dyZWVrKHNlbGYsIG5hbWUpOgogICAg
ICAgIGsgPSBzb3VuZF9rZXkobmFtZSkKICAgICAgICBpZiBub3QgazoKICAgICAgICAgICAgcmV0
dXJuIE5vbmUKICAgICAgICBiZXN0LCBiZXN0X3Njb3JlID0gTm9uZSwgMC4wCiAgICAgICAgZm9y
IGdrLCBnbmFtZSBpbiBzZWxmLmdyZWVrOgogICAgICAgICAgICBpZiBhYnMobGVuKGdrKSAtIGxl
bihrKSkgPiA0OgogICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgc2MgPSBTZXF1
ZW5jZU1hdGNoZXIoTm9uZSwgaywgZ2spLnJhdGlvKCkKICAgICAgICAgICAgaWYgc2MgPiBiZXN0
X3Njb3JlIG9yIChzYyA9PSBiZXN0X3Njb3JlIGFuZCBiZXN0IGFuZCBzZWxmLmNvdW50c1tnbmFt
ZV0gPiBzZWxmLmNvdW50c1tiZXN0XSk6CiAgICAgICAgICAgICAgICBiZXN0LCBiZXN0X3Njb3Jl
ID0gZ25hbWUsIHNjCiAgICAgICAgcmV0dXJuIGJlc3QgaWYgYmVzdF9zY29yZSA+PSAwLjg4IGVs
c2UgTm9uZQoKICAgIGRlZiBmdXp6eV90cmFuc2xpdChzZWxmLCBuYW1lKToKICAgICAgICAiIiJF
bmdsaXNoIHNwZWxsaW5nIG9mIGEgR3JlZWsgYXJ0aXN0IGFscmVhZHkgaW4gdGhlIGxpYnJhcnkg
KEVsZW5pIEZvdXJlaXJhIC0+IM6VzrvOrc69zrcgzqbOv8+Fz4HOrc65z4HOsSkuIiIiCiAgICAg
ICAgayA9IHRyYW5zbGl0KG5hbWUpCiAgICAgICAgaWYgbGVuKGspIDwgNToKICAgICAgICAgICAg
cmV0dXJuIE5vbmUKICAgICAgICBiZXN0LCBicyA9IE5vbmUsIDAuMAogICAgICAgIGZvciBnbmFt
ZSBpbiBzZWxmLmNvdW50czoKICAgICAgICAgICAgaWYgbm90IGlzX2dyZWVrKGduYW1lKToKICAg
ICAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgICAgIGdrID0gdHJhbnNsaXQoZ25hbWUpCiAg
ICAgICAgICAgIGlmIGFicyhsZW4oZ2spIC0gbGVuKGspKSA+IDM6CiAgICAgICAgICAgICAgICBj
b250aW51ZQogICAgICAgICAgICBzYyA9IFNlcXVlbmNlTWF0Y2hlcihOb25lLCBrLCBnaykucmF0
aW8oKQogICAgICAgICAgICBpZiBzYyA+IGJzIG9yIChzYyA9PSBicyBhbmQgYmVzdCBhbmQgc2Vs
Zi5jb3VudHNbZ25hbWVdID4gc2VsZi5jb3VudHNbYmVzdF0pOgogICAgICAgICAgICAgICAgYmVz
dCwgYnMgPSBnbmFtZSwgc2MKICAgICAgICByZXR1cm4gYmVzdCBpZiBicyA+PSAwLjgyIGVsc2Ug
Tm9uZQoKICAgIGRlZiBsb29rdXAoc2VsZiwgbmFtZSwgcmVjb3JkPVRydWUpOgogICAgICAgIHBs
YWluID0gcGxhaW5fZm9ybShuYW1lKQogICAgICAgIGlmIGlzX2dyZWVrKG5hbWUpOgogICAgICAg
ICAgICBmb3VuZCA9IHNlbGYucGxhaW4uZ2V0KHBsYWluKSBvciBzZWxmLmZ1enp5X2dyZWVrKG5h
bWUpCiAgICAgICAgZWxzZToKICAgICAgICAgICAgIyBhIEdyZWVrLXNwZWxsZWQgYXJ0aXN0IGlu
IHlvdXIgbGlicmFyeSB3aW5zIG92ZXIgYW4gRW5nbGlzaCBzcGVsbGluZwogICAgICAgICAgICBm
b3VuZCA9IHNlbGYuZnV6enlfZ3JlZWsobmFtZSkgb3Igc2VsZi5mdXp6eV90cmFuc2xpdChuYW1l
KSBvciBzZWxmLnBsYWluLmdldChwbGFpbikKICAgICAgICBpZiBmb3VuZCBhbmQgZm91bmQgIT0g
bmFtZSBhbmQgcmVjb3JkOgogICAgICAgICAgICBzZWxmLm1hdGNoZXNbbmFtZV0gPSBmb3VuZAog
ICAgICAgIHJldHVybiBmb3VuZCBvciBuYW1lCgoKZGVmIHNwbGl0X2FydGlzdHModGV4dCk6CiAg
ICBpZiB0ZXh0Lmxvd2VyKCkuc3RyaXAoKSBpbiBLRUVQX1RPR0VUSEVSOgogICAgICAgIHJldHVy
biBbdGV4dC5zdHJpcCgpXQogICAgcmV0dXJuIFtwLnN0cmlwKCkgZm9yIHAgaW4gQVJUSVNUX1NQ
TElULnNwbGl0KHRleHQpIGlmIHAgYW5kIHAuc3RyaXAoKV0KCgpkZWYgc2Nhbl9saWJyYXJ5KCk6
CiAgICAiIiJSZWFkIHRoZSBhcnRpc3QgdGFncyBvZiB0aGUgc29uZ3Mgb24gdGhlIHBob25lIChj
YWNoZWQsIHNvIGl0J3MgZmFzdCBsYXRlcikuIiIiCiAgICB0cnk6CiAgICAgICAgd2l0aCBvcGVu
KENBQ0hFX0ZJTEUsIGVuY29kaW5nPSJ1dGYtOCIpIGFzIGY6CiAgICAgICAgICAgIGNhY2hlID0g
anNvbi5sb2FkKGYpCiAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgIGNhY2hlID0ge30KICAg
IG5ld19jYWNoZSwgY291bnRzID0ge30sIENvdW50ZXIoKQogICAgc2tpcCA9IHtvcy5wYXRoLmFi
c3BhdGgocCkgZm9yIHAgaW4gKFJFVklFVywgUkVWSUVXX05PVyl9CiAgICBzcmNfZGlyID0gb3Mu
cGF0aC5hYnNwYXRoKERPV05MT0FEUykKICAgIGZvciBiYXNlIGluIExJQl9ESVJTOgogICAgICAg
IGZvciByb290LCBkaXJzLCBmaWxlcyBpbiBvcy53YWxrKGJhc2UpOgogICAgICAgICAgICBkaXJz
WzpdID0gW2QgZm9yIGQgaW4gZGlycwogICAgICAgICAgICAgICAgICAgICAgIGlmIG5vdCBkLnN0
YXJ0c3dpdGgoIi4iKSBhbmQgb3MucGF0aC5hYnNwYXRoKG9zLnBhdGguam9pbihyb290LCBkKSkg
bm90IGluIHNraXBdCiAgICAgICAgICAgIGZvciBmbiBpbiBmaWxlczoKICAgICAgICAgICAgICAg
IGlmIG5vdCBmbi5sb3dlcigpLmVuZHN3aXRoKEVYVFMpOgogICAgICAgICAgICAgICAgICAgIGNv
bnRpbnVlCiAgICAgICAgICAgICAgICBwID0gb3MucGF0aC5qb2luKHJvb3QsIGZuKQogICAgICAg
ICAgICAgICAgdHJ5OgogICAgICAgICAgICAgICAgICAgIG10ID0gb3MucGF0aC5nZXRtdGltZShw
KQogICAgICAgICAgICAgICAgZXhjZXB0IE9TRXJyb3I6CiAgICAgICAgICAgICAgICAgICAgY29u
dGludWUKICAgICAgICAgICAgICAgIGhpdCA9IGNhY2hlLmdldChwKQogICAgICAgICAgICAgICAg
aWYgaGl0IGFuZCBoaXRbMF0gPT0gbXQgYW5kIGxlbihoaXQpID4gMjoKICAgICAgICAgICAgICAg
ICAgICBuYW1lcywgc3RhdGUgPSBoaXRbMV0sIGhpdFsyXQogICAgICAgICAgICAgICAgZWxzZToK
ICAgICAgICAgICAgICAgICAgICBuYW1lcywgc3RhdGUgPSBbXSwgKHNvbmdfc3RhdGUocCkgaWYg
SU5QTEFDRSBlbHNlICIiKQogICAgICAgICAgICAgICAgICAgIHRyeToKICAgICAgICAgICAgICAg
ICAgICAgICAgYSA9IG11dGFnZW4uRmlsZShwLCBlYXN5PVRydWUpCiAgICAgICAgICAgICAgICAg
ICAgICAgIGlmIGEgYW5kIGEuZ2V0KCJhcnRpc3QiKToKICAgICAgICAgICAgICAgICAgICAgICAg
ICAgIG5hbWVzID0gW3N0cih4KSBmb3IgeCBpbiBhWyJhcnRpc3QiXV0KICAgICAgICAgICAgICAg
ICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICAgICAgICAgICAgICBwYXNzCiAgICAg
ICAgICAgICAgICBuZXdfY2FjaGVbcF0gPSBbbXQsIG5hbWVzLCBzdGF0ZV0KICAgICAgICAgICAg
ICAgIGlmIElOUExBQ0UgYW5kIG9zLnBhdGguYWJzcGF0aChyb290KSA9PSBzcmNfZGlyIGFuZCBz
dGF0ZSAhPSAiMSI6CiAgICAgICAgICAgICAgICAgICAgY29udGludWUgICMgc3RpbGwgd2FpdGlu
ZyB0byBiZSByZW5hbWVkOiBub3QgcGFydCBvZiB0aGUgbGlicmFyeSB5ZXQKICAgICAgICAgICAg
ICAgIGZvciByYXcgaW4gbmFtZXM6CiAgICAgICAgICAgICAgICAgICAgZm9yIG4gaW4gc3BsaXRf
YXJ0aXN0cyhyYXcpOgogICAgICAgICAgICAgICAgICAgICAgICBpZiBuLmxvd2VyKCkgbm90IGlu
IElHTk9SRV9BUlRJU1RTOgogICAgICAgICAgICAgICAgICAgICAgICAgICAgY291bnRzW25dICs9
IDEKICAgIHRyeToKICAgICAgICB3aXRoIG9wZW4oQ0FDSEVfRklMRSwgInciLCBlbmNvZGluZz0i
dXRmLTgiKSBhcyBmOgogICAgICAgICAgICBqc29uLmR1bXAobmV3X2NhY2hlLCBmLCBlbnN1cmVf
YXNjaWk9RmFsc2UpCiAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgIHBhc3MKICAgIHJldHVy
biBjb3VudHMKCgpkZWYgdGFnX2FydGlzdHMocGF0aCk6CiAgICAiIiJUaGUgYXJ0aXN0IGFscmVh
ZHkgd3JpdHRlbiBpbiB0aGUgZmlsZSdzIHRhZyAoaWdub3JpbmcgTXVzaWMgLyBEb3dubG9hZCAv
IFVua25vd24pLiIiIgogICAgdHJ5OgogICAgICAgIGEgPSBtdXRhZ2VuLkZpbGUocGF0aCwgZWFz
eT1UcnVlKQogICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICByZXR1cm4gW10KICAgIGlmIG5v
dCBhOgogICAgICAgIHJldHVybiBbXQogICAgZm9yIGtleSBpbiAoImFydGlzdCIsICJhbGJ1bWFy
dGlzdCIpOgogICAgICAgIG91dCA9IFtdCiAgICAgICAgZm9yIHYgaW4gYS5nZXQoa2V5KSBvciBb
XToKICAgICAgICAgICAgZm9yIG4gaW4gc3BsaXRfYXJ0aXN0cyhzdHIodikpOgogICAgICAgICAg
ICAgICAgaWYgbi5sb3dlcigpIG5vdCBpbiBCQURfVEFHX0FSVElTVFMgYW5kIG4gbm90IGluIG91
dDoKICAgICAgICAgICAgICAgICAgICBvdXQuYXBwZW5kKG4pCiAgICAgICAgaWYgb3V0OgogICAg
ICAgICAgICByZXR1cm4gb3V0CiAgICByZXR1cm4gW10KCgpkZWYgbG9hZF9rbm93bihjb3VudHMp
OgogICAgbmFtZXMgPSB7bi5sb3dlcigpIGZvciBuIGluIGNvdW50c30KICAgIGlmIG9zLnBhdGgu
ZXhpc3RzKEFSVElTVFNfRklMRSk6CiAgICAgICAgd2l0aCBvcGVuKEFSVElTVFNfRklMRSwgZW5j
b2Rpbmc9InV0Zi04IikgYXMgZjoKICAgICAgICAgICAgbmFtZXMgfD0ge2xpbmUuc3RyaXAoKS5s
b3dlcigpIGZvciBsaW5lIGluIGYgaWYgbGluZS5zdHJpcCgpfQogICAgcmV0dXJuIG5hbWVzCgoK
ZGVmIHJlbWVtYmVyKGFydGlzdHMsIGtub3duKToKICAgIG5ldyA9IFthIGZvciBhIGluIGFydGlz
dHMgaWYgYS5sb3dlcigpIG5vdCBpbiBrbm93bl0KICAgIGlmIG5ldzoKICAgICAgICB3aXRoIG9w
ZW4oQVJUSVNUU19GSUxFLCAiYSIsIGVuY29kaW5nPSJ1dGYtOCIpIGFzIGY6CiAgICAgICAgICAg
IGZvciBhIGluIG5ldzoKICAgICAgICAgICAgICAgIGYud3JpdGUoYSArICJcbiIpCiAgICAgICAg
a25vd24udXBkYXRlKGEubG93ZXIoKSBmb3IgYSBpbiBuZXcpCgoKIyAtLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0KIyBOYW1lIGNsZWFuaW5nCiMgLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tCmRlZiBmaXhfbW9qaWJha2Uo
cyk6CiAgICAiIiJSZXBhaXJzIG5hbWVzIGxpa2UgJ0ZvdGnDg8KhJyAoVVRGLTggdGV4dCB0aGF0
IHdhcyByZWFkIGFzIExhdGluLTEpLiIiIgogICAgaWYgcmUuc2VhcmNoKHIiW8ODw4LDjsOPXVtc
eDgwLVx4YmZdIiwgcyk6CiAgICAgICAgdHJ5OgogICAgICAgICAgICByZXR1cm4gcy5lbmNvZGUo
ImxhdGluLTEiKS5kZWNvZGUoInV0Zi04IikKICAgICAgICBleGNlcHQgVW5pY29kZUVycm9yOgog
ICAgICAgICAgICBwYXNzCiAgICByZXR1cm4gcwoKCmRlZiBjbGVhbihzdGVtLCBtb2RlPSJhdXRv
Iik6CiAgICAiIiIKICAgIG1vZGUgImF1dG8iOiBkZXRlY3QgKGJyYWNrZXRzKSBhbmQgInF1b3Rl
cyIgLT4gcmV0dXJuZWQgaW4gZXh0cmFzCiAgICBtb2RlICJrZWVwIjoga2VlcCBicmFja2V0cyBh
bmQgdGhlaXIgdGV4dAogICAgbW9kZSAiZHJvcCI6IHJlbW92ZSBicmFja2V0cyBBTkQgcXVvdGVk
IHRleHQgY29tcGxldGVseQogICAgUmV0dXJucyAodGV4dCwgZmVhdHVyZWRfYXJ0aXN0cywgZXh0
cmFzKS4KICAgICIiIgogICAgcyA9IGZpeF9tb2ppYmFrZShodG1sLnVuZXNjYXBlKHN0ZW0pKS5y
ZXBsYWNlKCJfIiwgIiAiKQogICAgcyA9IHJlLnN1YihTSVRFUywgIiIsIHMsIGZsYWdzPXJlLkkp
CgogICAgZmVhdHVyZWQgPSBbXQogICAgZm9yIG0gaW4gRkVBVF9CUkFDS0VULmZpbmRpdGVyKHMp
OgogICAgICAgIGZlYXR1cmVkICs9IHNwbGl0X2FydGlzdHMobS5ncm91cCgxKSkKICAgIHMgPSBG
RUFUX0JSQUNLRVQuc3ViKCIiLCBzKQoKICAgIGRlZiBqdW5rX2JyYWNrZXQobSk6CiAgICAgICAg
cmV0dXJuICIiIGlmIHJlLnNlYXJjaChyIlxiKD86JXMpXGIiICUgSlVOS19XT1JEUywgbS5ncm91
cCgwKSwgcmUuSSkgZWxzZSBtLmdyb3VwKDApCgogICAgcyA9IEJSQUNLRVQuc3ViKGp1bmtfYnJh
Y2tldCwgcykKICAgIHMgPSBMSVZFX1RBSUwuc3ViKCIiLCBzKQogICAgcyA9IHJlLnN1YihyIlxi
KD86JXMpXGIiICUgSlVOS19QSFJBU0VTLCAiIiwgcywgZmxhZ3M9cmUuSSkKICAgIHMgPSByZS5z
dWIociJbXChcW1x7XVxzKltcKVxdXH1dIiwgIiIsIHMpICAjIGVtcHR5IGJyYWNrZXRzIGxlZnQg
YmVoaW5kCiAgICBzID0gcmUuc3ViKHIiXlxkezEsM31ccypbLS5dXHMqIiwgIiIsIHMpICAjIGxl
YWRpbmcgdHJhY2sgbnVtYmVyIGxpa2UgIjAxIC0gIgogICAgcyA9IHJlLnN1YihyIlxzKyIsICIg
Iiwgcykuc3RyaXAoIiAtIikKCiAgICBleHRyYXMgPSBCUkFDS0VULmZpbmRhbGwocykgKyBRVU9U
RV9TRUcuZmluZGFsbChzKQogICAgaWYgbm90IGV4dHJhcyBhbmQgYW55KGMgaW4gcyBmb3IgYyBp
biAiKClbXXt9IiArIFFVT1RFX0NIQVJTKToKICAgICAgICBleHRyYXMgPSBbInN0cmF5IGJyYWNr
ZXQgb3IgcXVvdGUiXQoKICAgIGlmIG1vZGUgPT0gImRyb3AiOgogICAgICAgIHMgPSBRVU9URV9T
RUcuc3ViKCIiLCBzKSAgIyB0aGUgcXVvdGVkIHRleHQgZ29lcyBhd2F5IGNvbXBsZXRlbHkKICAg
ICAgICBzID0gQlJBQ0tFVC5zdWIoIiIsIHMpCiAgICAgICAgcyA9IHJlLnN1YihyIltcKFwpXFtc
XVx7XH1dIiwgIiIsIHMpCiAgICAgICAgZm9yIGMgaW4gUVVPVEVfQ0hBUlM6CiAgICAgICAgICAg
IHMgPSBzLnJlcGxhY2UoYywgIiIpCiAgICAgICAgcyA9IHJlLnN1YihyIlxzKyIsICIgIiwgcyku
c3RyaXAoIiAtIikKICAgIHJldHVybiBzLCBmZWF0dXJlZCwgZXh0cmFzCgoKZGVmIGxhYmVsKHRp
dGxlLCBhcnRpc3RzKToKICAgIHJldHVybiBmInt0aXRsZX0gLSB7JywgJy5qb2luKGFydGlzdHMp
fSIKCgpkZWYgc2FmZShuYW1lKToKICAgIHJldHVybiByZS5zdWIocidbXFwvOio/Ijw+fOKAnOKA
neKAnsKrwrtdJywgIiIsIG5hbWUpCgoKR1IyTEFUID0gZGljdCh6aXAoIs6xzrLOs860zrXOts63
zrjOuc66zrvOvM69zr7Ov8+Az4HPg8+Cz4TPhc+Gz4fPiM+JIiwgWyJhIiwidiIsImciLCJkIiwi
ZSIsInoiLCJpIiwidGgiLCJpIiwiayIsImwiLCJtIiwibiIsIngiLCJvIiwicCIsInIiLCJzIiwi
cyIsInQiLCJpIiwiZiIsImNoIiwicHMiLCJvIl0pKQoKCmRlZiB0cmFuc2xpdCh4KToKICAgIHgg
PSB1bmljb2RlZGF0YS5ub3JtYWxpemUoIk5GRCIsIHgubG93ZXIoKSkKICAgIHggPSAiIi5qb2lu
KGMgZm9yIGMgaW4geCBpZiBub3QgdW5pY29kZWRhdGEuY29tYmluaW5nKGMpKS5yZXBsYWNlKCLO
v8+FIiwgIm91IikKICAgIHJldHVybiByZS5zdWIociJbXmEtejAtOV0iLCAiIiwgIiIuam9pbihH
UjJMQVQuZ2V0KGMsIGMpIGZvciBjIGluIHgpKQoKCmRlZiBzdHJpcF90cmFpbGluZ19hcnRpc3Qo
cywgbmFtZXMsIGlkeCk6CiAgICAiIiInU29uZy1BcnRpc3QnIChubyBzcGFjZXMpIHdoZXJlIHRo
ZSBhcnRpc3QgaXMgd3JpdHRlbiBpbiBFbmdsaXNoIGJ1dCB0aGUgdGFnIGlzIEdyZWVrLiIiIgog
ICAgbSA9IHJlLnNlYXJjaChyIlxzKlst4oCT4oCUXVxzKihbXi3igJPigJRdKykkIiwgcykKICAg
IGlmIG5vdCBtOgogICAgICAgIHJldHVybiBzCiAgICBjYW5kID0gbS5ncm91cCgxKS5zdHJpcCgp
CiAgICBmb3IgbiBpbiBuYW1lczoKICAgICAgICBzYW1lID0gaWR4Lmxvb2t1cChjYW5kLCByZWNv
cmQ9RmFsc2UpLmxvd2VyKCkgPT0gbi5sb3dlcigpCiAgICAgICAgaWYgc2FtZSBvciBkaWZmbGli
LlNlcXVlbmNlTWF0Y2hlcihOb25lLCB0cmFuc2xpdChjYW5kKSwgdHJhbnNsaXQobikpLnJhdGlv
KCkgPj0gMC44OgogICAgICAgICAgICB0ID0gc1s6IG0uc3RhcnQoKV0uc3RyaXAoIiAtIikKICAg
ICAgICAgICAgaWYgdDoKICAgICAgICAgICAgICAgIHJldHVybiB0CiAgICByZXR1cm4gcwoKCmRl
ZiBwcmVmZXJfdGFnX3NwZWxsaW5nKGFydGlzdHMsIHBhdGgsIGlkeD1Ob25lKToKICAgICIiIklm
IHRoZSBmaWxlJ3MgYXJ0aXN0IHRhZyBzcGVsbHMgYW4gYXJ0aXN0IGRpZmZlcmVudGx5IChlLmcu
IEdyZWVrIHZzIEVuZ2xpc2gpLCB1c2UgdGhlIHRhZydzIHNwZWxsaW5nLiIiIgogICAgaWYgbm90
IHBhdGg6CiAgICAgICAgcmV0dXJuIGFydGlzdHMKICAgIHRyeToKICAgICAgICB0YWdzID0gdGFn
X2FydGlzdHMocGF0aCkKICAgIGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgcmV0dXJuIGFydGlz
dHMKICAgIG91dCA9IFtdCiAgICBmb3IgYSBpbiBhcnRpc3RzOgogICAgICAgIGlmIGlkeCBpcyBu
b3QgTm9uZSBhbmQgYSBpbiBpZHguY291bnRzOiAgIyB0aGUgbGlicmFyeSBhbHJlYWR5IHNwZWxs
cyB0aGlzIGFydGlzdDoga2VlcCBpdAogICAgICAgICAgICBvdXQuYXBwZW5kKGEpCiAgICAgICAg
ICAgIGNvbnRpbnVlCiAgICAgICAgZm9yIG4gaW4gdGFnczoKICAgICAgICAgICAgaWYgbiBhbmQg
biAhPSBhIGFuZCBkaWZmbGliLlNlcXVlbmNlTWF0Y2hlcihOb25lLCB0cmFuc2xpdChhKSwgdHJh
bnNsaXQobikpLnJhdGlvKCkgPj0gMC44OgogICAgICAgICAgICAgICAgYSA9IG4KICAgICAgICAg
ICAgICAgIGJyZWFrCiAgICAgICAgb3V0LmFwcGVuZChhKQogICAgcmV0dXJuIG91dAoKCmRlZiBm
aW5kX2xpYnJhcnlfYXJ0aXN0KHMsIGlkeCk6CiAgICAiIiJBbiBhcnRpc3QgZnJvbSB0aGUgbGli
cmFyeSB3cml0dGVuIHNvbWV3aGVyZSBpbiB0aGUgbmFtZSAoY2FwaXRhbHMsIEdyZWVrIG9yIEVu
Z2xpc2gpOiByZXR1cm5zIChhcnRpc3QsIHJlc3Qgb2YgdGl0bGUpLiIiIgogICAgdG9rcyA9IHMu
c3BsaXQoKQogICAgbmFtZXMgPSBbbiBmb3IgbiBpbiBpZHguY291bnRzIGlmIGxlbih0cmFuc2xp
dChuKSkgPj0gNF0KICAgIGZvciBzaXplIGluICg0LCAzLCAyLCAxKToKICAgICAgICBmb3IgaSBp
biByYW5nZSgwLCBsZW4odG9rcykgLSBzaXplICsgMSk6CiAgICAgICAgICAgIGNodW5rID0gIiAi
LmpvaW4odG9rc1tpOmkgKyBzaXplXSkuc3RyaXAoIiAtLCgpW10iKQogICAgICAgICAgICBrID0g
dHJhbnNsaXQoY2h1bmspCiAgICAgICAgICAgIGlmIGxlbihrKSA8IDQ6CiAgICAgICAgICAgICAg
ICBjb250aW51ZQogICAgICAgICAgICBmb3IgbiBpbiBuYW1lczoKICAgICAgICAgICAgICAgIGtu
ID0gdHJhbnNsaXQobikKICAgICAgICAgICAgICAgIGlmIGsgPT0ga24gb3IgKGFicyhsZW4oaykg
LSBsZW4oa24pKSA8PSAyIGFuZCBkaWZmbGliLlNlcXVlbmNlTWF0Y2hlcihOb25lLCBrLCBrbiku
cmF0aW8oKSA+PSAwLjg4KToKICAgICAgICAgICAgICAgICAgICByZXN0ID0gIiAiLmpvaW4odG9r
c1s6aV0gKyB0b2tzW2kgKyBzaXplOl0pLnN0cmlwKCIgLSwiKQogICAgICAgICAgICAgICAgICAg
IGlmIHJlc3Q6CiAgICAgICAgICAgICAgICAgICAgICAgIHJldHVybiBuLCByZXN0CiAgICByZXR1
cm4gTm9uZQoKCmRlZiBkZWNpZGUoc3RlbSwga25vd24sIGlkeCwgbW9kZT0iYXV0byIsIHBhdGg9
Tm9uZSk6CiAgICAiIiJSZXR1cm5zIChraW5kLCBkYXRhLCB3aHkpLiBraW5kIGlzICdvaycsICdl
eHRyYScgb3IgJ3JldmlldycuIiIiCiAgICBpZiBHQVJCTEVELnNlYXJjaChmaXhfbW9qaWJha2Uo
aHRtbC51bmVzY2FwZShzdGVtKSkpOgogICAgICAgIHJldHVybiAicmV2aWV3IiwgTm9uZSwgImdh
cmJsZWQgbGV0dGVycyBpbiB0aGUgZmlsZSBuYW1lIgogICAgcywgZmVhdHVyZWQsIGV4dHJhcyA9
IGNsZWFuKHN0ZW0sIG1vZGUpCiAgICBpZiBtb2RlID09ICJhdXRvIiBhbmQgZXh0cmFzOgogICAg
ICAgIHJldHVybiAiZXh0cmEiLCBOb25lLCAiICIuam9pbihleHRyYXMpCgogICAgcGFydHMgPSBb
cC5zdHJpcCgiIC0iKSBmb3IgcCBpbiByZS5zcGxpdChyIlxzKy1ccysiLCBzKV0KICAgIGlmIGxl
bihwYXJ0cykgPT0gMiBhbmQgYWxsKHBhcnRzKToKICAgICAgICBhLCB0ID0gcGFydHMKCiAgICAg
ICAgZGVmIGtub3duX2FydGlzdCh4KToKICAgICAgICAgICAgcmV0dXJuIHgubG93ZXIoKSBpbiBr
bm93biBvciBpZHgubG9va3VwKHgsIHJlY29yZD1GYWxzZSkubG93ZXIoKSBpbiBrbm93bgoKICAg
ICAgICB0YWdzID0gdGFnX2FydGlzdHMocGF0aCkgaWYgcGF0aCBlbHNlIFtdCgogICAgICAgIGRl
ZiB0YWdfbWF0Y2goeCk6CiAgICAgICAgICAgIHJldHVybiBhbnkodHJhbnNsaXQoeSkgPT0gdHJh
bnNsaXQobikgb3IgZGlmZmxpYi5TZXF1ZW5jZU1hdGNoZXIoTm9uZSwgdHJhbnNsaXQoeSksIHRy
YW5zbGl0KG4pKS5yYXRpbygpID49IDAuOAogICAgICAgICAgICAgICAgICAgICAgIGZvciB5IGlu
IHNwbGl0X2FydGlzdHMoeCkgZm9yIG4gaW4gdGFncykKCiAgICAgICAgYV90YWcsIHRfdGFnID0g
KHRhZ19tYXRjaChhKSwgdGFnX21hdGNoKHQpKSBpZiB0YWdzIGVsc2UgKEZhbHNlLCBGYWxzZSkK
ICAgICAgICBpZiBhX3RhZyAhPSB0X3RhZzogICMgdGhlIGZpbGUncyBvd24gYXJ0aXN0IHRhZyB0
ZWxscyB1cyB3aGljaCBzaWRlIGlzIHRoZSBhcnRpc3QKICAgICAgICAgICAgaWYgdF90YWc6CiAg
ICAgICAgICAgICAgICBhLCB0ID0gdCwgYQogICAgICAgIGVsc2U6CiAgICAgICAgICAgIGFfa25v
d24gPSBhbnkoa25vd25fYXJ0aXN0KHgpIGZvciB4IGluIHNwbGl0X2FydGlzdHMoYSkpCiAgICAg
ICAgICAgIHRfa25vd24gPSBhbnkoa25vd25fYXJ0aXN0KHgpIGZvciB4IGluIHNwbGl0X2FydGlz
dHModCkpCiAgICAgICAgICAgIGlmIG5vdCBhX2tub3duIGFuZCB0X2tub3duOiAgIyBsb29rcyBy
ZXZlcnNlZCwgc3dhcAogICAgICAgICAgICAgICAgYSwgdCA9IHQsIGEKICAgICAgICBuYW1lcyA9
IHNwbGl0X2FydGlzdHMoYSkKICAgIGVsc2U6CiAgICAgICAgbmFtZXMsIHQgPSBOb25lLCBOb25l
CiAgICAgICAgIyBObyAiIC0gIiBpbiB0aGUgbmFtZTogbG9vayBmb3IgYSBLTk9XTiBhcnRpc3Qg
YXQgdGhlIHN0YXJ0CiAgICAgICAgZm9yIG5hbWUgaW4gc29ydGVkKGtub3duLCBrZXk9bGVuLCBy
ZXZlcnNlPVRydWUpOgogICAgICAgICAgICBpZiBsZW4obmFtZSkgPj0gMiBhbmQgcy5sb3dlcigp
LnN0YXJ0c3dpdGgobmFtZSArICIgIik6CiAgICAgICAgICAgICAgICBuYW1lcywgdCA9IHNwbGl0
X2FydGlzdHMoc1s6IGxlbihuYW1lKV0pLCBzW2xlbihuYW1lKTpdLnN0cmlwKCIgLSIpCiAgICAg
ICAgICAgICAgICBicmVhawogICAgICAgIGlmIG5vdCBuYW1lcyBvciBub3QgdDoKICAgICAgICAg
ICAgZm91bmQgPSBmaW5kX2xpYnJhcnlfYXJ0aXN0KHMsIGlkeCkgICMgYW4gYXJ0aXN0IGZyb20g
eW91ciBsaWJyYXJ5IGlzIGhpZGluZyBpbiB0aGUgbmFtZQogICAgICAgICAgICBpZiBmb3VuZDoK
ICAgICAgICAgICAgICAgIG5hbWVzLCB0ID0gW2ZvdW5kWzBdXSwgZm91bmRbMV0KICAgICAgICBp
ZiBub3QgbmFtZXMgb3Igbm90IHQ6CiAgICAgICAgICAgICMgU3RpbGwgbm90aGluZzogdXNlIHRo
ZSBhcnRpc3QgYWxyZWFkeSB3cml0dGVuIGluIHRoZSBmaWxlJ3MgdGFnCiAgICAgICAgICAgIHRh
Z3MgPSB0YWdfYXJ0aXN0cyhwYXRoKSBpZiBwYXRoIGVsc2UgW10KICAgICAgICAgICAgaWYgbm90
IHRhZ3M6CiAgICAgICAgICAgICAgICByZXR1cm4gInJldmlldyIsIE5vbmUsICJubyBhcnRpc3Qg
aW4gdGhlIG5hbWUgb3IgaW4gdGhlIHRhZ3MgKGFkZCBpdCB0byBhcnRpc3RzLnR4dCkiCiAgICAg
ICAgICAgIG5hbWVzLCB0ID0gdGFncywgcwogICAgICAgICAgICBpZiBzLmxvd2VyKCkuc3RhcnRz
d2l0aCh0YWdzWzBdLmxvd2VyKCkgKyAiICIpOgogICAgICAgICAgICAgICAgdCA9IHNbbGVuKHRh
Z3NbMF0pOl0uc3RyaXAoIiAtIikKICAgICAgICAgICAgZWxzZToKICAgICAgICAgICAgICAgIHQg
PSBzdHJpcF90cmFpbGluZ19hcnRpc3QocywgbmFtZXMsIGlkeCkKCiAgICBpZiByZS5tYXRjaChy
Iig/OmZlYXRcLj98ZnRcLj98ZmVhdHVyaW5nKVxzIiwgdCwgcmUuSSk6CiAgICAgICAgcmV0dXJu
ICJyZXZpZXciLCBOb25lLCAiZmVhdHVyZWQgYXJ0aXN0IGF0IHRoZSBTVEFSVCBvZiB0aGUgdGl0
bGUsIGNhbid0IHRlbGwgd2hlcmUgdGhlIHRpdGxlIGJlZ2lucyIKCiAgICBtID0gRkVBVF9QTEFJ
Ti5zZWFyY2godCkgICMgZS5nLiAiTW92ZSBmZWF0LiBTb21lb25lIiBvciAidy4gU29tZW9uZSIK
ICAgIGlmIG06CiAgICAgICAgZmVhdHVyZWQgKz0gc3BsaXRfYXJ0aXN0cyhtLmdyb3VwKDEpKQog
ICAgICAgIHQgPSB0WzogbS5zdGFydCgpXS5zdHJpcCgiIC0iKQoKICAgIGFydGlzdHMsIHNlZW4g
PSBbXSwgc2V0KCkKICAgIGZvciB4IGluIG5hbWVzICsgZmVhdHVyZWQ6CiAgICAgICAgeCA9IGlk
eC5sb29rdXAoeCkKICAgICAgICBpZiB4Lmxvd2VyKCkgbm90IGluIHNlZW46CiAgICAgICAgICAg
IHNlZW4uYWRkKHgubG93ZXIoKSkKICAgICAgICAgICAgYXJ0aXN0cy5hcHBlbmQoeCkKCiAgICBp
ZiBub3QgdCBvciBub3QgYXJ0aXN0czoKICAgICAgICByZXR1cm4gInJldmlldyIsIE5vbmUsICJt
aXNzaW5nIHRpdGxlIG9yIGFydGlzdCIKICAgIGlmIGFueShjIGluIGxhYmVsKHQsIGFydGlzdHMp
IGZvciBjIGluIE5PX1RZUEVfTEVUVEVSUyk6CiAgICAgICAgcmV0dXJuICJyZXZpZXciLCBOb25l
LCAiaGFzIGEgY2FwaXRhbCDOmiBvciDOmyAoU2Ftc3VuZyBNdXNpYyBjYW4ndCB0eXBlIHRoZW0p
IgogICAgYXJ0aXN0cyA9IHByZWZlcl90YWdfc3BlbGxpbmcoYXJ0aXN0cywgcGF0aCwgaWR4KQog
ICAgcmV0dXJuICJvayIsICh0LCBhcnRpc3RzKSwgIiIKCgojIC0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLQoj
IFRhZ3MgYW5kIG1vdmluZwojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLQpFWFBFQ1RFRCA9IHsiLm1wMyI6
ICJNUDMiLCAiLm00YSI6ICJNUDQiLCAiLmZsYWMiOiAiRkxBQyIsICIub2dnIjogIk9nZyJ9CgoK
ZGVmIHR5cGVfcHJvYmxlbShyYXcsIHBhdGgpOgogICAgIiIiQSBmaWxlIHJlbmFtZWQgdG8gLm1w
MyBidXQgcmVhbGx5IGFub3RoZXIgZm9ybWF0IGJyZWFrcyB3aGVuIHRhZ2dlZC4iIiIKICAgIGV4
dCA9IG9zLnBhdGguc3BsaXRleHQocGF0aClbMV0ubG93ZXIoKQogICAga2luZCA9IHR5cGUocmF3
KS5fX25hbWVfXwogICAgd2FudCA9IEVYUEVDVEVELmdldChleHQpCiAgICBpZiB3YW50IGFuZCBu
b3Qga2luZC5zdGFydHN3aXRoKHdhbnQpOgogICAgICAgIHJldHVybiBmInJlYWxseSBhIHtraW5k
fSBmaWxlIG5hbWVkIHtleHR9IgogICAgcmV0dXJuIE5vbmUKCgpkZWYgd3JpdGVfdGFncyhwYXRo
LCB0aXRsZSwgYXJ0aXN0cyk6CiAgICBmdWxsID0gbGFiZWwodGl0bGUsIGFydGlzdHMpICAjIHRp
dGxlIHRhZzogVGl0bGUgLSBNYWluLCBGZWF0dXJlZAogICAgbWFpbl9hcnRpc3QgPSBhcnRpc3Rz
WzBdICAgICAgIyBhcnRpc3QgdGFnOiBPTkxZIHRoZSBtYWluIGFydGlzdAogICAgcmF3ID0gbXV0
YWdlbi5GaWxlKHBhdGgpCiAgICBpZiByYXcgaXMgTm9uZSBvciByYXcuaW5mby5sZW5ndGggPCAx
OgogICAgICAgIHJhaXNlIFZhbHVlRXJyb3IoIm5vdCBhIHJlYWRhYmxlIGF1ZGlvIGZpbGUgKGRh
bWFnZWQgb3IgZW1wdHkpIikKICAgIHByb2JsZW0gPSB0eXBlX3Byb2JsZW0ocmF3LCBwYXRoKQog
ICAgaWYgcHJvYmxlbToKICAgICAgICByYWlzZSBWYWx1ZUVycm9yKHByb2JsZW0pCiAgICBpZiBp
c2luc3RhbmNlKHJhdywgbXV0YWdlbi5tcDMuTVAzKTogICMgYSBSRUFMIG1wMwogICAgICAgIHRy
eToKICAgICAgICAgICAgdGFncyA9IElEMyhwYXRoKQogICAgICAgIGV4Y2VwdCBJRDNOb0hlYWRl
ckVycm9yOgogICAgICAgICAgICB0YWdzID0gSUQzKCkKICAgICAgICAjIGVuY29kaW5nPTEgaXMg
VVRGLTE2LCB3aGljaCBoYW5kbGVzIEdyZWVrIGxldHRlcnMgaW4gSUQzdjIuMwogICAgICAgIHRh
Z3Muc2V0YWxsKCJUSVQyIiwgW1RJVDIoZW5jb2Rpbmc9MSwgdGV4dD1bZnVsbF0pXSkKICAgICAg
ICB0YWdzLnNldGFsbCgiVFBFMSIsIFtUUEUxKGVuY29kaW5nPTEsIHRleHQ9W21haW5fYXJ0aXN0
XSldKQogICAgICAgIHRhZ3Muc2V0YWxsKCJUUEUyIiwgW1RQRTIoZW5jb2Rpbmc9MSwgdGV4dD1b
YXJ0aXN0c1swXV0pXSkKICAgICAgICB0YWdzLnNhdmUocGF0aCwgdjJfdmVyc2lvbj0zKQogICAg
ICAgIHJldHVybgogICAgYXVkaW8gPSBtdXRhZ2VuLkZpbGUocGF0aCwgZWFzeT1UcnVlKQogICAg
aWYgYXVkaW8gaXMgTm9uZToKICAgICAgICByYWlzZSBWYWx1ZUVycm9yKCJ1bnJlYWRhYmxlIGF1
ZGlvIGZpbGUiKQogICAgaWYgYXVkaW8udGFncyBpcyBOb25lOgogICAgICAgIGF1ZGlvLmFkZF90
YWdzKCkKICAgIGF1ZGlvWyJ0aXRsZSJdID0gZnVsbAogICAgYXVkaW9bImFydGlzdCJdID0gbWFp
bl9hcnRpc3QKICAgIHRyeToKICAgICAgICBhdWRpb1siYWxidW1hcnRpc3QiXSA9IGFydGlzdHNb
MF0KICAgIGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgcGFzcwogICAgYXVkaW8uc2F2ZSgpCgoK
ZGVmIGZpbmlzaChzcmMsIHRpdGxlLCBhcnRpc3RzLCBleHQsIGtub3duLCBzY2FuLCBmYWxsYmFj
az1Ob25lKToKICAgIGZvbGRlciA9IG9zLnBhdGguZGlybmFtZShzcmMpIGlmIElOUExBQ0UgZWxz
ZSBNVVNJQwogICAgZGVzdCA9IG9zLnBhdGguam9pbihmb2xkZXIsIHNhZmUobGFiZWwodGl0bGUs
IGFydGlzdHMpKSArIGV4dCkKICAgIHNhbWUgPSBvcy5wYXRoLmFic3BhdGgoZGVzdCkgPT0gb3Mu
cGF0aC5hYnNwYXRoKHNyYykKICAgIGlmIG9zLnBhdGguZXhpc3RzKGRlc3QpIGFuZCBub3Qgc2Ft
ZToKICAgICAgICBwcmludCgiICAgICAgICBza2lwcGVkOiBhIHNvbmcgd2l0aCB0aGF0IG5hbWUg
YWxyZWFkeSBleGlzdHMiKQogICAgICAgIHJldHVybiBGYWxzZQogICAgdHJ5OgogICAgICAgIG9z
Lm1ha2VkaXJzKGZvbGRlciwgZXhpc3Rfb2s9VHJ1ZSkKICAgICAgICB3cml0ZV90YWdzKHNyYywg
dGl0bGUsIGFydGlzdHMpCiAgICAgICAgaWYgbm90IHNhbWU6CiAgICAgICAgICAgIHNodXRpbC5t
b3ZlKHNyYywgZGVzdCkKICAgICAgICBpZiBJTlBMQUNFOgogICAgICAgICAgICBtYXJrX3N0YXRl
KGRlc3QsICIxIikKICAgICAgICBzY2FuICs9IFtzcmMsIGRlc3RdCiAgICAgICAgcmVtZW1iZXIo
YXJ0aXN0cywga25vd24pCiAgICAgICAgY2hrID0gbXV0YWdlbi5GaWxlKGRlc3QsIGVhc3k9VHJ1
ZSkKICAgICAgICBwcmludCgiICAgICAgICBhcnRpc3QgdGFnIG5vdzoiLCBjaGsuZ2V0KCJhcnRp
c3QiKSBpZiBjaGsgZWxzZSAiPyIpCiAgICAgICAgcmV0dXJuIFRydWUKICAgIGV4Y2VwdCBFeGNl
cHRpb24gYXMgZToKICAgICAgICBwcmludChmIiAgICAgICAgRkFJTEVEOiB7ZX0iKQogICAgICAg
IGlmIGZhbGxiYWNrOgogICAgICAgICAgICBwcmludCgiICAgICAgICBtYXJraW5nIGl0IGFzIFRv
IHJldmlldyIpCiAgICAgICAgICAgIG1vdmVfcGxhaW4oc3JjLCBmYWxsYmFjaywgc2NhbikKICAg
ICAgICByZXR1cm4gRmFsc2UKCgpkZWYgbW92ZV9wbGFpbihzcmMsIGZvbGRlciwgc2Nhbik6CiAg
ICBpZiBJTlBMQUNFOiAgIyBub3RoaW5nIGlzIG1vdmVkOiB0aGUgc29uZyBpcyBvbmx5IG1hcmtl
ZAogICAgICAgIG1hcmtfc3RhdGUoc3JjLCAibm93IiBpZiBvcy5wYXRoLmFic3BhdGgoZm9sZGVy
KSA9PSBvcy5wYXRoLmFic3BhdGgoUkVWSUVXX05PVykgZWxzZSAicmV2aWV3IikKICAgICAgICBz
Y2FuLmFwcGVuZChzcmMpCiAgICAgICAgcmV0dXJuCiAgICBpZiBvcy5wYXRoLmFic3BhdGgob3Mu
cGF0aC5kaXJuYW1lKHNyYykpID09IG9zLnBhdGguYWJzcGF0aChmb2xkZXIpOgogICAgICAgIHJl
dHVybiAgIyBhbHJlYWR5IHdoZXJlIGl0IGJlbG9uZ3MKICAgIGRlc3QgPSBvcy5wYXRoLmpvaW4o
Zm9sZGVyLCBvcy5wYXRoLmJhc2VuYW1lKHNyYykpCiAgICBpZiBvcy5wYXRoLmV4aXN0cyhkZXN0
KToKICAgICAgICBwcmludCgiICAgICAgICBza2lwcGVkOiBhbHJlYWR5IGluIiwgb3MucGF0aC5i
YXNlbmFtZShmb2xkZXIpKQogICAgICAgIHJldHVybgogICAgdHJ5OgogICAgICAgIG9zLm1ha2Vk
aXJzKGZvbGRlciwgZXhpc3Rfb2s9VHJ1ZSkKICAgICAgICBzaHV0aWwubW92ZShzcmMsIGRlc3Qp
CiAgICAgICAgc2NhbiArPSBbc3JjLCBkZXN0XQogICAgZXhjZXB0IEV4Y2VwdGlvbiBhcyBlOgog
ICAgICAgIHByaW50KGYiICAgICAgICBGQUlMRUQ6IHtlfSAgKGZpbGUgbGVmdCB3aGVyZSBpdCB3
YXMpIikKCgpkZWYgcnVuX3NjYW4ocGF0aHMpOgogICAgdHJ5OgogICAgICAgIGZvciBpIGluIHJh
bmdlKDAsIGxlbihwYXRocyksIDQwKToKICAgICAgICAgICAgc3VicHJvY2Vzcy5ydW4oWyJ0ZXJt
dXgtbWVkaWEtc2NhbiJdICsgcGF0aHNbaTppICsgNDBdLCB0aW1lb3V0PTMwKQogICAgICAgIHBy
aW50KCJcblRvbGQgQW5kcm9pZCB0byByZWZyZXNoIHRoZSBtdXNpYyBsaWJyYXJ5LiIpCiAgICBl
eGNlcHQgRmlsZU5vdEZvdW5kRXJyb3I6CiAgICAgICAgcHJpbnQoIlxuQ291bGQgbm90IHJlZnJl
c2g6ICd0ZXJtdXgtYXBpJyBpcyBub3QgaW5zdGFsbGVkLiIpCiAgICBleGNlcHQgRXhjZXB0aW9u
IGFzIGU6CiAgICAgICAgcHJpbnQoIlxuUmVmcmVzaCBmYWlsZWQ6IiwgZSkKCgojIC0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLQojIFRoZSB0d28gc3RhZ2VzCiMgLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tCmRlZiBiYXRj
aChrbm93biwgaWR4LCBzY2FuKToKICAgIGlmIG5vdCBvcy5wYXRoLmlzZGlyKFNPVVJDRSk6CiAg
ICAgICAgcHJpbnQoIkNhbid0IHNlZSB0aGUgZm9sZGVyOiIsIFNPVVJDRSkKICAgICAgICBwcmlu
dCgiQ2hlY2sgdGhlIG5hbWUsIG9yIHJ1biAndGVybXV4LXNldHVwLXN0b3JhZ2UnIGFuZCB0YXAg
QWxsb3cuIikKICAgICAgICByZXR1cm4KICAgIG1vZGUgPSAiUkVBTCBSVU4iIGlmIEdPIGVsc2Ug
IkRSWSBSVU4gKG5vdGhpbmcgd2lsbCBjaGFuZ2UpIgogICAgcHJpbnQobW9kZSArICgiICAgW2No
ZWNraW5nIHRoZSBzb25ncyBpbiBUbyByZXZpZXddIiBpZiBSRURPIGVsc2UgIiIpICsgIlxuIikK
ICAgIGZvciBmIGluIHNvcnRlZChvcy5saXN0ZGlyKFNPVVJDRSkpOgogICAgICAgIGlmIG5vdCBm
Lmxvd2VyKCkuZW5kc3dpdGgoRVhUUyk6CiAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgc3Jj
ID0gb3MucGF0aC5qb2luKFNPVVJDRSwgZikKICAgICAgICBpZiBJTlBMQUNFIGFuZCBub3QgUkVE
TyBhbmQgc29uZ19zdGF0ZShzcmMpOgogICAgICAgICAgICBjb250aW51ZSAgIyBhbHJlYWR5IHJl
bmFtZWQsIG9yIGFscmVhZHkgd2FpdGluZyBpbiBUbyByZXZpZXcKICAgICAgICBzdGVtLCBleHQg
PSBvcy5wYXRoLnNwbGl0ZXh0KGYpCiAgICAgICAga2luZCwgZGF0YSwgd2h5ID0gZGVjaWRlKHN0
ZW0sIGtub3duLCBpZHgsIHBhdGg9c3JjKQoKICAgICAgICBpZiBraW5kID09ICJvayI6CiAgICAg
ICAgICAgIHRpdGxlLCBhcnRpc3RzID0gZGF0YQogICAgICAgICAgICBkZXN0ID0gb3MucGF0aC5q
b2luKG9zLnBhdGguZGlybmFtZShzcmMpIGlmIElOUExBQ0UgZWxzZSBNVVNJQywgc2FmZShsYWJl
bCh0aXRsZSwgYXJ0aXN0cykpICsgZXh0KQogICAgICAgICAgICBpZiBvcy5wYXRoLmV4aXN0cyhk
ZXN0KSBhbmQgb3MucGF0aC5hYnNwYXRoKGRlc3QpICE9IG9zLnBhdGguYWJzcGF0aChzcmMpOgog
ICAgICAgICAgICAgICAga2luZCwgd2h5ID0gInJldmlldyIsICJhIHNvbmcgd2l0aCB0aGF0IG5h
bWUgYWxyZWFkeSBleGlzdHMiCgogICAgICAgIGlmIGtpbmQgPT0gIm9rIjoKICAgICAgICAgICAg
cHJpbnQoZiJPSyAgICAgIHtmfSAgLT4gIHtvcy5wYXRoLmJhc2VuYW1lKGRlc3QpfSIpCiAgICAg
ICAgICAgIGlmIEdPOgogICAgICAgICAgICAgICAgZmluaXNoKHNyYywgdGl0bGUsIGFydGlzdHMs
IGV4dCwga25vd24sIHNjYW4sIFJFVklFVykKICAgICAgICBlbHNlOgogICAgICAgICAgICB0YWcg
PSAiUkVWSUVXIE5PVyIgaWYga2luZCA9PSAiZXh0cmEiIGVsc2UgIlJFVklFVyIKICAgICAgICAg
ICAgcHJpbnQoZiJ7dGFnfSAge2Z9ICAgKHt3aHl9KSIpCiAgICAgICAgICAgIGlmIEdPOgogICAg
ICAgICAgICAgICAgbW92ZV9wbGFpbihzcmMsIFJFVklFV19OT1cgaWYga2luZCA9PSAiZXh0cmEi
IGVsc2UgUkVWSUVXLCBzY2FuKQoKCmRlZiBhc2tfcmV2aWV3KGtub3duLCBpZHgsIHNjYW4pOgog
ICAgaWYgbm90IG9zLnBhdGguaXNkaXIoUkVWSUVXX05PVyk6CiAgICAgICAgcmV0dXJuCiAgICBm
aWxlcyA9IHNvcnRlZChmIGZvciBmIGluIG9zLmxpc3RkaXIoUkVWSUVXX05PVykgaWYgZi5sb3dl
cigpLmVuZHN3aXRoKEVYVFMpKQogICAgaWYgbm90IGZpbGVzOgogICAgICAgIHJldHVybgogICAg
aWYgbm90IHN5cy5zdGRpbi5pc2F0dHkoKToKICAgICAgICBwcmludCgiXG5Tb25ncyBhcmUgd2Fp
dGluZyBpbiBSZXZpZXcgTm93LiBSdW4gJ3J1bnNjcmlwdC1hc2snIHRvIGFuc3dlci4iKQogICAg
ICAgIHJldHVybgogICAgcHJpbnQoZiJcbntsZW4oZmlsZXMpfSBzb25nKHMpIGluIFJldmlldyBO
b3cuIikKICAgIHByaW50KCJGb3IgZWFjaCBvbmU6ICBZID0ga2VlcCB0aGUgZXh0cmEgaW5mbywg
ICBOID0gcmVtb3ZlIGl0LCIpCiAgICBwcmludCgiICAgICAgICAgICAgICAgVCA9IHR5cGUgdGhl
IG5hbWUgeW91cnNlbGYsICAgUyA9IHNraXAgdGhpcyBvbmUsICAgU1NTID0gc2tpcCBhbGwiKQog
ICAgZm9yIGksIGYgaW4gZW51bWVyYXRlKGZpbGVzLCAxKToKICAgICAgICBzdGVtLCBleHQgPSBv
cy5wYXRoLnNwbGl0ZXh0KGYpCiAgICAgICAgcGF0aCA9IG9zLnBhdGguam9pbihSRVZJRVdfTk9X
LCBmKQogICAgICAgIG9wdGlvbnMgPSB7fQogICAgICAgIGZvciBrZXksIG1vZGUgaW4gKCgieSIs
ICJrZWVwIiksICgibiIsICJkcm9wIikpOgogICAgICAgICAgICBraW5kLCBkYXRhLCBfID0gZGVj
aWRlKHN0ZW0sIGtub3duLCBpZHgsIG1vZGUsIHBhdGgpCiAgICAgICAgICAgIG9wdGlvbnNba2V5
XSA9IGRhdGEgaWYga2luZCA9PSAib2siIGVsc2UgTm9uZQogICAgICAgIHByaW50KGYiXG5be2l9
L3tsZW4oZmlsZXMpfV0ge2Z9IikKICAgICAgICBmb3Iga2V5IGluICgieSIsICJuIik6CiAgICAg
ICAgICAgIGQgPSBvcHRpb25zW2tleV0KICAgICAgICAgICAgcHJpbnQoZiIgICB7a2V5LnVwcGVy
KCl9IC0+ICIgKyAobGFiZWwoKmQpIGlmIGQgZWxzZSAiKGNhbid0IHRlbGwgdGhlIGFydGlzdCB0
aGlzIHdheSkiKSkKICAgICAgICB3aGlsZSBUcnVlOgogICAgICAgICAgICB0cnk6CiAgICAgICAg
ICAgICAgICBhbnMgPSBpbnB1dCgiICAgWSAvIE4gLyBUIC8gUyAvIFNTUyA/ICIpLnN0cmlwKCku
bG93ZXIoKQogICAgICAgICAgICBleGNlcHQgRU9GRXJyb3I6CiAgICAgICAgICAgICAgICByZXR1
cm4KICAgICAgICAgICAgaWYgYW5zIGluICgieSIsICJuIiwgInQiLCAicyIsICJzc3MiKToKICAg
ICAgICAgICAgICAgIGJyZWFrCiAgICAgICAgaWYgYW5zID09ICJzc3MiOgogICAgICAgICAgICBw
cmludCgiICAgU2tpcHBpbmcgdGhlIHJlc3QuIFRoZXkgc3RheSBpbiBSZXZpZXcgTm93LiIpCiAg
ICAgICAgICAgIHJldHVybgogICAgICAgIGlmIGFucyA9PSAicyI6CiAgICAgICAgICAgIGNvbnRp
bnVlCiAgICAgICAgaWYgYW5zID09ICJ0IjoKICAgICAgICAgICAgdHJ5OgogICAgICAgICAgICAg
ICAgdGl0bGUgPSBpbnB1dCgiICAgVGl0bGU6ICIpLnN0cmlwKCkKICAgICAgICAgICAgICAgIHJh
dyA9IGlucHV0KCIgICBBcnRpc3RzIChtYWluIG9uZSBmaXJzdCwgc2VwYXJhdGUgd2l0aCBjb21t
YXMpOiAiKS5zdHJpcCgpCiAgICAgICAgICAgIGV4Y2VwdCBFT0ZFcnJvcjoKICAgICAgICAgICAg
ICAgIHJldHVybgogICAgICAgICAgICBuYW1lcyA9IFt4LnN0cmlwKCkgZm9yIHggaW4gcmF3LnNw
bGl0KCIsIikgaWYgeC5zdHJpcCgpXQogICAgICAgICAgICBpZiBub3QgdGl0bGUgb3Igbm90IG5h
bWVzOgogICAgICAgICAgICAgICAgcHJpbnQoIiAgIG5lZWRzIGEgdGl0bGUgYW5kIGFuIGFydGlz
dCwgbGVmdCBpbiBSZXZpZXcgTm93IikKICAgICAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAg
ICAgIGFydGlzdHMsIHNlZW4gPSBbXSwgc2V0KCkKICAgICAgICAgICAgZm9yIHggaW4gbmFtZXM6
CiAgICAgICAgICAgICAgICB4ID0gaWR4Lmxvb2t1cCh4KQogICAgICAgICAgICAgICAgaWYgeC5s
b3dlcigpIG5vdCBpbiBzZWVuOgogICAgICAgICAgICAgICAgICAgIHNlZW4uYWRkKHgubG93ZXIo
KSkKICAgICAgICAgICAgICAgICAgICBhcnRpc3RzLmFwcGVuZCh4KQogICAgICAgICAgICBkYXRh
ID0gKHRpdGxlLCBhcnRpc3RzKQogICAgICAgIGVsc2U6CiAgICAgICAgICAgIGRhdGEgPSBvcHRp
b25zW2Fuc10KICAgICAgICBpZiBub3QgZGF0YToKICAgICAgICAgICAgcHJpbnQoIiAgIGNhbid0
IHVzZSB0aGF0IG9wdGlvbiwgbGVmdCBpbiBSZXZpZXcgTm93IikKICAgICAgICAgICAgY29udGlu
dWUKICAgICAgICBmaW5pc2gocGF0aCwgZGF0YVswXSwgZGF0YVsxXSwgZXh0LCBrbm93biwgc2Nh
bikKCgpkZWYgY2hlY2tfZmlsZXMoKToKICAgIHByb2JsZW1zID0gdG90YWwgPSAwCiAgICBmb3Ig
Zm9sZGVyIGluIChNVVNJQywgUkVWSUVXX05PVywgUkVWSUVXKToKICAgICAgICBpZiBub3Qgb3Mu
cGF0aC5pc2Rpcihmb2xkZXIpOgogICAgICAgICAgICBjb250aW51ZQogICAgICAgIGZvciBmIGlu
IHNvcnRlZChvcy5saXN0ZGlyKGZvbGRlcikpOgogICAgICAgICAgICBpZiBub3QgZi5sb3dlcigp
LmVuZHN3aXRoKEVYVFMpOgogICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgdG90
YWwgKz0gMQogICAgICAgICAgICBwID0gb3MucGF0aC5qb2luKGZvbGRlciwgZikKICAgICAgICAg
ICAgdHJ5OgogICAgICAgICAgICAgICAgcmF3ID0gbXV0YWdlbi5GaWxlKHApCiAgICAgICAgICAg
IGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgICAgICAgICByYXcgPSBOb25lCiAgICAgICAgICAg
IGlmIHJhdyBpcyBOb25lOgogICAgICAgICAgICAgICAgcHJpbnQoZiJCUk9LRU4gICAgICB7Zn0g
ICAoY2FuJ3QgYmUgcmVhZCBhcyBhdWRpbykiKQogICAgICAgICAgICAgICAgcHJvYmxlbXMgKz0g
MQogICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgd2h5ID0gdHlwZV9wcm9ibGVt
KHJhdywgcCkKICAgICAgICAgICAgaWYgd2h5OgogICAgICAgICAgICAgICAgcHJpbnQoZiJXUk9O
RyBUWVBFICB7Zn0gICAoe3doeX0pIikKICAgICAgICAgICAgICAgIHByb2JsZW1zICs9IDEKICAg
ICAgICAgICAgZWxpZiByYXcuaW5mby5sZW5ndGggPCAxOgogICAgICAgICAgICAgICAgcHJpbnQo
ZiJFTVBUWSAgICAgICB7Zn0gICAobm8gYXVkaW8gaW5zaWRlKSIpCiAgICAgICAgICAgICAgICBw
cm9ibGVtcyArPSAxCiAgICBwcmludChmIlxuQ2hlY2tlZCB7dG90YWx9IGZpbGUocyk6ICIgKyAo
ImFsbCBsb29rIGZpbmUuIiBpZiBub3QgcHJvYmxlbXMgZWxzZSBmIntwcm9ibGVtc30gd2l0aCBw
cm9ibGVtcy4iKSkKCgpkZWYgbWFpbigpOgogICAgaWYgQ0hFQ0tfT05MWToKICAgICAgICBjaGVj
a19maWxlcygpCiAgICAgICAgcmV0dXJuCiAgICBwcmludCgiUmVhZGluZyB5b3VyIG11c2ljIGxp
YnJhcnkgKHRoZSBmaXJzdCB0aW1lIGNhbiB0YWtlIGEgbWludXRlKS4uLiIpCiAgICBjb3VudHMg
PSBzY2FuX2xpYnJhcnkoKQogICAgaWR4ID0gQXJ0aXN0SW5kZXgoY291bnRzKQogICAga25vd24g
PSBsb2FkX2tub3duKGNvdW50cykKICAgIHNjYW4gPSBbXQoKICAgIGlmIG5vdCBBU0tfT05MWToK
ICAgICAgICBiYXRjaChrbm93biwgaWR4LCBzY2FuKQogICAgaWYgR08gb3IgQVNLX09OTFk6CiAg
ICAgICAgYXNrX3Jldmlldyhrbm93biwgaWR4LCBzY2FuKQoKICAgIGlmIGlkeC5tYXRjaGVzOgog
ICAgICAgIHByaW50KCJcbkFydGlzdCBzcGVsbGluZ3MgbWF0Y2hlZCB0byB5b3VyIGxpYnJhcnk6
IikKICAgICAgICBmb3IgYSwgYiBpbiBzb3J0ZWQoaWR4Lm1hdGNoZXMuaXRlbXMoKSk6CiAgICAg
ICAgICAgIHByaW50KGYiICAge2F9ICAtPiAge2J9IikKICAgIGlmIChHTyBvciBBU0tfT05MWSkg
YW5kIHNjYW46CiAgICAgICAgcnVuX3NjYW4oc2NhbikKCgppZiBfX25hbWVfXyA9PSAiX19tYWlu
X18iOgogICAgbWFpbigpCg==
"""

def _serve():
    while True:
        try: SERVER.serve_forever()
        except Exception: log_exc("server loop"); time.sleep(1)

def start(context, bridge, files_dir, preferred_port=47865):
    """Called by the Android app. Starts the local server (once) and returns 'port|secret'."""
    global CTX, BRIDGE, HOME, TOKEN, SERVER
    CTX, BRIDGE, HOME = context, bridge, str(files_dir)
    if SERVER is not None: return "%d|%s" % (SERVER.server_address[1], TOKEN)
    log("Starting the Music App engine")
    threading.excepthook = lambda a: log("ERROR in thread %s\n%s" % (a.thread.name if a.thread else "?", "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))))
    ensure_dirs()
    for fn in (load_cfg, ensure_layout, pl_load, tagc_load, ensure_dirs):
        try: fn()
        except Exception: log_exc("startup step " + fn.__name__)
    TOKEN = secrets.token_hex(16)
    try: SERVER = ThreadingHTTPServer(("127.0.0.1", preferred_port), H)
    except OSError: SERVER = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=_serve, daemon=True).start()
    log("Ready on port %d" % SERVER.server_address[1])
    return "%d|%s" % (SERVER.server_address[1], TOKEN)
