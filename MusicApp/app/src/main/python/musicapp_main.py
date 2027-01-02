#!/usr/bin/env python3
"""Re-tag (Android version) - the same app as version 5, running inside an Android WebView app (Chaquopy)."""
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
CFG = {"scan": MUSIC_DIR, "dest": MUSIC_DIR, "types": ["mp3"], "folders": [], "active": [], "lastfm": "", "sp_id": "", "sp_secret": "", "playlists": "", "setup": 0, "move": 0, "sg_off": [], "links": {}}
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

# ---------------------------------------------------------------- web lookup (MusicBrainz)
# Looks every artist up once on the web (correct spelling; Greek name for Greek artists whose songs are mostly Greek;
# Greek spelling of titles written in Greeklish). Answers are remembered in web_cache.json, so the rename you see in the
# list and the rename that is applied afterwards always agree, and nothing is asked twice.
TL = threading.local()      # TL.dl: the moment this thread must stop looking for one song
PER_SONG = 20               # seconds the app spends on ONE song online, then it gives up on it and goes on
def _late(): return bool(getattr(TL, "nonet", 0)) or (bool(getattr(TL, "dl", 0)) and time.time() > TL.dl)   # nonet: applying a rename never waits for the internet (what the list showed is already remembered)
WEB = {"fails": 0, "net": False, "until": 0.0, "down": False, "last": 0.0}
WEBC = {}
WEB_LOCK = threading.Lock()
_GR = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
_GL = {"α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "i", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o"}

def wkey(x):
    """Sound-alike key: Greek and Greeklish spellings of the same word give the same key."""
    x = unicodedata.normalize("NFD", str(x).lower()); x = "".join(c for c in x if not unicodedata.combining(c))
    x = x.replace("ου", "u").replace("ει", "i").replace("οι", "i").replace("αι", "e").replace("μπ", "b").replace("ντ", "d")
    x = "".join(_GL.get(c, c) for c in x)
    x = x.replace("ou", "u").replace("ei", "i").replace("oi", "i").replace("ai", "e").replace("y", "i").replace("ph", "f").replace("w", "v")
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^a-z0-9]", "", x))

def web_load():
    if WEBC: return
    try:
        with open(APP_DIR + "/web_cache.json", encoding="utf-8") as f: WEBC.update(json.load(f))
    except Exception: pass
    WEBC.setdefault("a", {})

def web_save():
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(APP_DIR + "/web_cache.json", "w", encoding="utf-8") as f: json.dump(WEBC, f, ensure_ascii=False)
    except Exception: pass

def _mb(path):
    """One MusicBrainz request (they allow about one per second). Retries when they are busy. Returns None if offline, out of time, or it failed."""
    if not WEB["net"] or time.time() > WEB["until"] or _late(): return None
    with WEB_LOCK:
        for attempt in range(3):
            if WEB["fails"] >= 3 or time.time() > WEB["until"] or _late(): return None
            wait = WEB["last"] + 1.1 - time.time()
            if wait > 0: time.sleep(wait)
            try:
                req = urllib.request.Request("https://musicbrainz.org/ws/2/" + path + ("&" if "?" in path else "?") + "fmt=json", headers={"User-Agent": "MusicApp/1.0 (personal music tagger)"})
                with urllib.request.urlopen(req, timeout=6) as r: d = json.loads(r.read().decode("utf-8"))
                WEB["fails"] = 0; return d
            except urllib.error.HTTPError as e:
                if e.code in (429, 503): time.sleep(1.5 * (attempt + 1)); continue   # busy: wait a little and ask again
                return None
            except Exception: WEB["fails"] += 1
            finally: WEB["last"] = time.time()
        return None

# ---- Deezer: fast, no key, knows Greek names, has covers. First choice for artist look-ups. ----
def dz_get(path, params=None, timeout=6):
    if WEB.get("off"): return None          # step 1 of renaming never waits for the internet
    url = "https://api.deezer.com/" + path + (("?" + urllib.parse.urlencode(params)) if params else "")
    last = None
    for attempt in range(3):
        if _late(): return None
        try:
            d = http_json(url, timeout)
            if isinstance(d, dict) and d.get("error"):
                if (d["error"] or {}).get("code") == 4: time.sleep(0.6 * (attempt + 1)); continue   # quota: wait, ask again
                return None
            return d
        except Exception as e: last = e; time.sleep(0.4 * (attempt + 1))
    return None

def dz_find(name):
    """The Deezer artist that is this name (spelling, Greek or Greeklish, "P!nk" for "Pink"), or None."""
    web_load(); key = wkey(name); cache = WEBC.setdefault("dz", {})
    if not key: return None
    if key in cache and cache[key] is not None: return cache[key] or None
    best = None; reached = False
    for q in (name, 'artist:"%s"' % name.replace('"', "")):
        d = dz_get("search/artist", {"q": q, "limit": 8})
        if d is None: continue
        reached = True
        cands = d.get("data") or []
        exact = [a for a in cands if wkey(a.get("name", "")) == key]
        if exact: best = max(exact, key=lambda a: a.get("nb_fan", 0)); break
        close = [a for a in cands if difflib.SequenceMatcher(None, wkey(a.get("name", "")), key).ratio() >= 0.84 and a.get("nb_fan", 0) > 0]
        if close and best is None: best = max(close, key=lambda a: a.get("nb_fan", 0))
    if best: cache[key] = {"id": best["id"], "name": best.get("name", "")}; return cache[key]
    if reached: cache[key] = {}
    return None

def web_artist(name):
    """{'name': correct spelling, 'gr': Greek name or '', 'titles': Greek song titles} or {} when nothing reliable was found."""
    web_load(); k = wkey(name)
    if not k: return {}
    if k in WEBC["a"]: return WEBC["a"][k]
    dz = dz_find(name); dz_titles = []
    if dz:
        greek_name = bool(_GR.search(dz["name"]))
        if greek_name: out = {"name": dz["name"], "gr": "", "titles": []}; WEBC["a"][k] = out; return out
        top = dz_get("artist/%d/top" % dz["id"], {"limit": 100}) or {}
        tt = [x.get("title", "") for x in (top.get("data") or [])]
        dz_titles = tt
        if not (tt and sum(1 for t in tt if _GR.search(t)) * 2 >= len(tt)):      # not a Greek artist: the correct spelling is all we need
            out = {"name": dz["name"], "gr": "", "titles": []}; WEBC["a"][k] = out; return out
    r = _mb("artist/?query=" + urllib.parse.quote('artist:"%s"' % name.replace('"', "")) + "&limit=5")
    if r is None: return {}
    out = {}
    for a in r.get("artists", []):
        if a.get("score", 0) < 90: continue
        names = [a.get("name", "")] + [x.get("name", "") for x in a.get("aliases", [])]
        if not any(wkey(n) == k for n in names): continue
        gr_alias = ""
        for x in sorted(a.get("aliases", []), key=lambda x: not x.get("primary")):
            if x.get("locale") == "el" and _GR.search(x.get("name", "")): gr_alias = x["name"]; break
        if not gr_alias and _GR.search(a.get("name", "")): gr_alias = a["name"]
        out = {"name": a.get("name") if not _GR.search(a.get("name", "")) or not gr_alias else gr_alias, "gr": "", "titles": []}
        if gr_alias and (dz_titles or a.get("country") == "GR"):
            out["gr"] = gr_alias; out["titles"] = sorted({t for t in dz_titles if _GR.search(t)})[:600]
        break
    if r is not None and (out or time.time() <= WEB["until"]): WEBC["a"][k] = out
    return out

def web_fix(title, artists, idx=None):
    """Better spelling for artists that are not already in the library, Greek name and Greek title for mostly-Greek artists."""
    if not CFG.get("web", 1) or WEB.get("off"): return title, artists
    res, greek = [], False
    for x in artists:
        if idx is not None and x in idx.counts: res.append(x); greek = greek or bool(_GR.search(x)); continue
        info = web_artist(x)
        if info and info.get("gr") and not _GR.search(x): res.append(info["gr"]); greek = True; info_t = info
        elif info and info.get("name") and not _GR.search(x): res.append(info["name"])
        else: res.append(x); greek = greek or bool(_GR.search(x))
    if not _GR.search(title):
        tk = wkey(title)
        for x in res:
            info = WEBC.get("a", {}).get(wkey(x), {}) or WEBC.get("a", {}).get(wkey(artists[res.index(x)]), {})
            if info.get("titles") and len(tk) >= 3:
                best = max(info["titles"], key=lambda g: difflib.SequenceMatcher(None, tk, wkey(g)).ratio())
                if difflib.SequenceMatcher(None, tk, wkey(best)).ratio() >= 0.86: title = best; break
    seen, out = set(), []
    for x in res:
        if x.lower() not in seen: seen.add(x.lower()); out.append(x)
    return title, out

def cleaner_ok(): return True


def discog_mb(artist, key, cache):
    """Albums, EPs and singles of an artist with release dates, cover ids and track lists in the online order (MusicBrainz).
    Remembered in web_cache.json, so asking again is instant."""
    WEB.update(fails=0, net=True, down=False, until=time.time() + 110, last=0.0)
    try:
        r = _mb("artist/?query=" + urllib.parse.quote('artist:"%s"' % artist.replace('"', "")) + "&limit=5")
        if r is None: return {"error": "Could not find \"%s\" online (or the music database did not answer). Check the spelling or the internet connection." % artist}
        aid = None
        for a in r.get("artists", []):
            if a.get("score", 0) >= 90 and any(wkey(n) == key for n in [a.get("name", "")] + [x.get("name", "") for x in a.get("aliases", [])]): aid = a["id"]; break
        if not aid: return {"error": "Could not find \"%s\" online." % artist}
        groups = []
        for off in (0, 100):
            g = _mb("release-group?artist=%s&type=album%%7Cep%%7Csingle&limit=100&offset=%d" % (aid, off))
            if not g: break
            groups += [x for x in g.get("release-groups", []) if not x.get("secondary-types")]
            if len(g.get("release-groups", [])) < 100: break
        albums_g = sorted([x for x in groups if x.get("primary-type") in ("Album", "EP")], key=lambda x: x.get("first-release-date") or "9999")
        singles_g = [x for x in groups if x.get("primary-type") == "Single"]
        albums, complete = [], True
        for x in albums_g[:24]:
            rr = _mb("release?release-group=%s&inc=recordings&status=official&limit=1" % x["id"])
            if rr is None: complete = False; break
            if not rr.get("releases"): continue
            tracks = []
            for med in rr["releases"][0].get("media", []):
                for t in med.get("tracks", []): tracks.append({"n": len(tracks) + 1, "title": t.get("title", "")})
            if tracks: albums.append({"title": x.get("title", ""), "year": (x.get("first-release-date") or "")[:4], "date": x.get("first-release-date") or "", "rgid": x["id"], "tracks": tracks})
        on_albums = {wkey(t["title"]) for a in albums for t in a["tracks"]}
        singles, seen = [], set()
        for x in singles_g[:120]:
            k = wkey(x.get("title", ""))
            if not k or k in on_albums or k in seen: continue
            seen.add(k); singles.append({"title": x.get("title", ""), "date": x.get("first-release-date") or ""})
        if not albums and not singles: return {"error": "Nothing was found online for \"%s\"." % artist}
        out = {"albums": albums, "singles": singles}
        if complete: cache[key] = out; web_save()
        return out
    finally: WEB["net"] = False

def it_get(path, params, timeout=7):
    for attempt in range(2):
        if _late(): return None
        try: return http_json("https://itunes.apple.com/" + path + "?" + urllib.parse.urlencode(params), timeout)
        except Exception: time.sleep(0.5)
    return None

def it_find(name):
    key = wkey(name)
    for country in ("GR", "US"):
        d = it_get("search", {"term": name, "entity": "musicArtist", "limit": 8, "country": country})
        cands = (d or {}).get("results") or []
        exact = [a for a in cands if wkey(a.get("artistName", "")) == key]
        if exact: return exact[0]
        close = [a for a in cands if difflib.SequenceMatcher(None, wkey(a.get("artistName", "")), key).ratio() >= 0.84]
        if close: return close[0]
    return None

def discog_it(artist):
    a = it_find(artist)
    if not a: return None
    d = it_get("lookup", {"id": a["artistId"], "entity": "album", "limit": 200, "country": "GR"}) or it_get("lookup", {"id": a["artistId"], "entity": "album", "limit": 200}) or {}
    raw = [x for x in d.get("results", []) if x.get("collectionType") == "Album" and x.get("collectionId")]
    albums_r, singles_r = [], []
    for x in raw:
        nm = x.get("collectionName", "")
        (singles_r if re.search(r"-\s*Single$", nm, re.I) else albums_r).append(x)
    def cover(x): return (x.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
    def tracks_of(x):
        dd = it_get("lookup", {"id": x["collectionId"], "entity": "song", "country": "GR"})
        if dd is None: return None
        tr = sorted([t for t in dd.get("results", []) if t.get("wrapperType") == "track"], key=lambda t: (t.get("discNumber", 1), t.get("trackNumber", 0)))
        return [{"n": i + 1, "title": t.get("trackName", "")} for i, t in enumerate(tr)]
    with cf.ThreadPoolExecutor(8) as ex: results = list(ex.map(tracks_of, albums_r[:70]))
    albums = []
    for x, tr in zip(albums_r[:70], results):
        if not tr: continue
        albums.append({"title": re.sub(r"\s*-\s*(EP)$", "", x.get("collectionName", ""), flags=re.I), "year": (x.get("releaseDate") or "")[:4], "date": (x.get("releaseDate") or "")[:10], "cover": cover(x), "tracks": tr})
    singles = [{"title": re.sub(r"\s*-\s*Single$", "", x.get("collectionName", ""), flags=re.I), "date": (x.get("releaseDate") or "")[:10], "cover": cover(x)} for x in singles_r]
    if not albums and not singles: return None
    return {"albums": albums, "singles": singles}

SP = {"tok": "", "exp": 0.0}
def sp_token():
    cid = (CFG.get("sp_id") or "").strip(); sec = (CFG.get("sp_secret") or "").strip()
    if not cid or not sec: return ""
    if SP["tok"] and time.time() < SP["exp"]: return SP["tok"]
    try:
        req = urllib.request.Request("https://accounts.spotify.com/api/token", data=b"grant_type=client_credentials", headers={"Authorization": "Basic " + base64.b64encode((cid + ":" + sec).encode()).decode(), "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=8) as r: d = json.loads(r.read().decode("utf-8"))
        SP["tok"] = d["access_token"]; SP["exp"] = time.time() + int(d.get("expires_in", 3600)) - 60
        return SP["tok"]
    except Exception: return ""

def sp_get(path, params=None):
    tok = sp_token()
    if not tok: return None
    url = "https://api.spotify.com/v1/" + path + (("?" + urllib.parse.urlencode(params)) if params else "")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": "Bearer " + tok}), timeout=8) as r: return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429: time.sleep(min(5.0, float(e.headers.get("Retry-After", "1") or 1) + 0.2)); continue
            return None
        except Exception: time.sleep(0.4)
    return None

def discog_sp(artist):
    if not sp_token(): return None
    key = wkey(artist)
    d = sp_get("search", {"q": artist, "type": "artist", "limit": 8})
    cands = ((d or {}).get("artists") or {}).get("items") or []
    exact = [a for a in cands if wkey(a.get("name", "")) == key]
    close = [a for a in cands if difflib.SequenceMatcher(None, wkey(a.get("name", "")), key).ratio() >= 0.84]
    pool = exact or close
    if not pool: return None
    ar = max(pool, key=lambda a: a.get("popularity", 0))
    raw, off = [], 0
    while off < 500:
        d = sp_get("artists/%s/albums" % ar["id"], {"include_groups": "album,single", "limit": 50, "offset": off})
        if not d: break
        raw += d.get("items") or []
        if not d.get("next"): break
        off += 50
    if not raw: return None
    ids = [x["id"] for x in raw[:200]]
    def fetch(chunk):
        dd = sp_get("albums", {"ids": ",".join(chunk)})
        return (dd or {}).get("albums") or []
    chunks = [ids[i:i + 20] for i in range(0, len(ids), 20)]
    with cf.ThreadPoolExecutor(4) as ex: full = [a for part in ex.map(fetch, chunks) for a in part if a]
    albums, singles = [], []
    for al in full:
        tr = [{"n": i + 1, "title": t.get("name", "")} for i, t in enumerate(sorted((al.get("tracks") or {}).get("items") or [], key=lambda t: (t.get("disc_number", 1), t.get("track_number", 0))))]
        cov = ((al.get("images") or [{}, {}])[1:2] or [{}])[0].get("url", "") if len(al.get("images") or []) > 1 else ((al.get("images") or [{}])[0].get("url", ""))
        date = al.get("release_date", "")
        if al.get("album_type") == "album" or len(tr) > 1: albums.append({"title": al.get("name", ""), "year": date[:4], "date": date if len(date) == 10 else (date + "-01-01" if len(date) == 4 else date), "cover": cov, "tracks": tr})
        else: singles.append({"title": al.get("name", ""), "date": date if len(date) == 10 else (date + "-01-01" if len(date) == 4 else date), "cover": cov})
    if not albums and not singles: return None
    return {"albums": albums, "singles": singles}

def _okdate(x):
    """A real release date: online services answer 1970-01-01 (the 'zero' date) when they do not know it."""
    x = str(x or "").strip(); m = re.match(r"(\d{4})", x)
    return bool(m) and not x.startswith("1970-01-01") and 1900 <= int(m.group(1)) <= time.localtime().tm_year + 1
def _y4(x): return str(x or "")[:4] if _okdate(x) else ""
def _clean_parts(p):
    for al in (p or {}).get("albums", []):
        if not _okdate(al.get("date") or al.get("year")): al["date"] = ""; al["year"] = ""
        elif not _okdate(al.get("year")): al["year"] = _y4(al.get("date"))
    for sg in (p or {}).get("singles", []):
        if not _okdate(sg.get("date")): sg["date"] = ""
def _bad_disc(r):
    return any(str(al.get("date") or "").startswith("1970-01-01") or (not al.get("date") and al.get("year") in ("1970", "0000")) for al in (r or {}).get("albums", []))

def merge_discogs(parts):
    """Combine several sources: every album and single from any of them, each once (deluxe editions stay separate)."""
    albums, singles = {}, {}
    for p in parts: _clean_parts(p)
    for p in parts:
        for al in (p or {}).get("albums", []):
            k = wkey(al["title"])
            if not k: continue
            if k not in albums: albums[k] = al
            else:
                old = albums[k]
                if len(al["tracks"]) > len(old["tracks"]): al = dict(al, cover=al.get("cover") or old.get("cover")); albums[k] = al
                elif not old.get("cover") and al.get("cover"): old["cover"] = al["cover"]
                cur = albums[k]
                if not cur.get("date") and (old.get("date") or al.get("date")):    # a source that did not know the date: take it from another one
                    cur["date"] = old.get("date") or al.get("date"); cur["year"] = _y4(cur["date"])
    on_albums = {wkey(_plain_title(t["title"])) for al in albums.values() for t in al["tracks"]}
    for p in parts:
        for sg in (p or {}).get("singles", []):
            k = wkey(_plain_title(sg["title"]))
            if not k or k in on_albums: continue
            if k not in singles: singles[k] = sg
            elif not singles[k].get("cover") and sg.get("cover"): singles[k]["cover"] = sg["cover"]
            if sg.get("date") and sg["date"] < (singles[k].get("date") or "9999"): singles[k]["date"] = sg["date"]
    return {"albums": sorted(albums.values(), key=lambda a: a.get("date") or "9999", reverse=True), "singles": sorted(singles.values(), key=lambda a: a.get("date") or "9999", reverse=True)}

def greek_titles(artist):
    """Greek spellings of an artist's songs (from MusicBrainz) so songs that are in Greeklish can be shown in Greek."""
    web_load(); c = WEBC.setdefault("gt", {}); k = wkey(artist)
    if k in c: return c[k]
    WEB.update(fails=0, net=True, down=False, until=time.time() + 25, last=0.0)
    titles, r = [], None
    try:
        r = _mb("artist/?query=" + urllib.parse.quote('artist:"%s"' % artist.replace('"', "")) + "&limit=5")
        for a in (r or {}).get("artists", []):
            if a.get("score", 0) < 90: continue
            names = [a.get("name", "")] + [x.get("name", "") for x in a.get("aliases", [])]
            if not any(wkey(n) == k for n in names): continue
            for off in (0, 100, 200):
                rr = _mb("recording?artist=%s&limit=100&offset=%d" % (a["id"], off))
                if not rr: break
                titles += [x.get("title", "") for x in rr.get("recordings", [])]
                if len(rr.get("recordings", [])) < 100: break
            break
    finally: WEB["net"] = False
    titles = sorted({t for t in titles if _GR.search(t)})
    if titles or r is not None: c[k] = titles; web_save()
    return titles

def _plain_title(t): return re.sub(r"\s+", " ", re.sub(r"\(.*?\)|\[.*?\]", "", str(t))).strip()

def discog_dz(artist):
    """Albums, EPs and singles from Deezer: all in a few quick requests, with covers."""
    a = dz_find(artist)
    if not a: return None
    raw = []; url = "artist/%d/albums" % a["id"]; idx = 0
    while idx < 600:
        d = dz_get(url, {"limit": 100, "index": idx})
        if d is None:
            if not raw: return None
            break
        raw += d.get("data") or []
        if len(d.get("data") or []) < 100 or not d.get("next"): break
        idx += 100
    if not raw: return None
    kinds = {"album": [], "ep": [], "single": []}
    for x in raw:
        rt = (x.get("record_type") or "album").lower()
        if rt in kinds: kinds[rt].append(x)
    def dedupe(L):
        best = {}
        for x in L:
            k = wkey(x.get("title", ""))
            if not k: continue
            if k not in best or (x.get("release_date") or "9999") < (best[k].get("release_date") or "9999"): best[k] = x
        return sorted(best.values(), key=lambda x: x.get("release_date") or "9999")
    albums_g = dedupe(kinds["album"] + kinds["ep"])[:70]
    singles_g = dedupe(kinds["single"])
    def tracks_of(x):
        d = dz_get("album/%d/tracks" % x["id"], {"limit": 200})
        if d is None: return None
        out = []
        for t in d.get("data") or []: out.append({"n": len(out) + 1, "title": t.get("title", "")})
        return out
    with cf.ThreadPoolExecutor(4) as ex: results = list(ex.map(tracks_of, albums_g))
    albums, complete = [], True
    for x, tr in zip(albums_g, results):
        if tr is None: complete = False; continue
        if tr: albums.append({"title": x.get("title", ""), "year": (x.get("release_date") or "")[:4], "date": x.get("release_date") or "", "cover": x.get("cover_medium") or x.get("cover") or "", "tracks": tr})
    on_albums = {wkey(_plain_title(t["title"])) for al in albums for t in al["tracks"]}
    singles, seen = [], set()
    for x in singles_g:
        k = wkey(_plain_title(x.get("title", "")))
        if not k or k in on_albums or k in seen: continue
        seen.add(k); singles.append({"title": x.get("title", ""), "date": x.get("release_date") or "", "cover": x.get("cover_medium") or ""})
    if not albums and not singles: return None
    return {"albums": albums, "singles": singles, "_complete": complete}

def discog(artist, cached_only=False, fast=False):
    """Albums, EPs and singles of an artist with release dates, covers and track lists in the online order.
    Remembered in web_cache.json, so asking again is instant."""
    web_load(); key = wkey(artist); cache = WEBC.setdefault("d5", {})
    if key in cache and _bad_disc(cache[key]): cache.pop(key, None); web_save()    # remembered with the 1970 dates: look it up again
    if key in cache: return cache[key]
    if cached_only: return {"error": "not remembered yet"}
    parts = [None, None, None]
    def run(i, fn):
        try: parts[i] = fn(artist)
        except Exception: log_exc("discography source %d" % i)
    ths = [threading.Thread(target=run, args=(0, discog_dz)), threading.Thread(target=run, args=(1, discog_it)), threading.Thread(target=run, args=(2, discog_sp))]
    for t in ths: t.start()
    end = time.time() + (9 if fast else 60)
    for t in ths: t.join(max(0, end - time.time()))
    complete = True
    if parts[0]: complete = parts[0].pop("_complete", True)
    if parts[0] or parts[1] or parts[2]:
        out = merge_discogs(parts)
        gr = bool(_GR.search(artist)) or any(_GR.search(t["title"]) for al in out["albums"][:3] for t in al["tracks"])
        if gr:
            try:
                gt = {wkey(g): g for g in greek_titles(artist)}
                def gk(t): return gt.get(wkey(_plain_title(t))) if not _GR.search(t) else None
                for al in out["albums"]:
                    for t in al["tracks"]: t["title"] = gk(t["title"]) or t["title"]
                for sg in out["singles"]: sg["title"] = gk(sg["title"]) or sg["title"]
            except Exception: log_exc("greek titles")
        if complete: cache[key] = out; web_save()
        return out
    WEB.update(fails=0, net=True, down=False, until=time.time() + 60, last=0.0)
    try: r = discog_mb(artist, key, WEBC.setdefault("d2", {}))
    finally: WEB["net"] = False
    _clean_parts(r)
    if r.get("albums") or r.get("singles"): cache[key] = r; web_save()
    return r

_DLJUNK = r"\b(official|music|video|audio|lyrics?|visuali[sz]er|remaster(ed)?|hd|hq|4k|mv|mp3|\d{2,3}\s?kbps|youtube)\b"
_DLFEAT = r"[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s+([^\)\]]+)[\)\]]"

def _bare(t):
    """A name without brackets, underscores and video words, ready to be compared."""
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", str(t).replace("_", " "))
    return re.sub(_DLJUNK, " ", t, flags=re.I)

def _dl_match(p, it):
    """Is this new file the song that was asked for? Looks at the file name and at the tags it came with."""
    stem = os.path.splitext(os.path.basename(p))[0]
    try: inf = read_song(p)
    except Exception: inf = {}
    hay = wkey(" ".join([stem.replace("_", " "), str(inf.get("title") or ""), str(inf.get("artist") or "")]))
    if it.get("loose"):    # typed in the Download tab: every word must be there, in any order
        words = [wkey(w) for w in re.split(r"\W+", it.get("title", "")) if wkey(w)]
        return bool(words) and all(w in hay for w in words)
    kt, ka = wkey(_bare(it.get("title", ""))), wkey(it.get("artist", ""))
    if not kt or kt not in hay: return False
    if wkey(_bare(stem)) == kt: return True
    return bool(ka) and ka in hay

def _visible_folder(home):
    """Where a downloaded song goes, so that the app really shows it."""
    srcs = sources()
    inside = lambda d: any(os.path.abspath(d) == r or os.path.abspath(d).startswith(r + os.sep) for r in srcs)
    dest = CFG.get("dest") or ""
    if dest and (CFG.get("move") or not inside(home)):
        return os.path.abspath(dest) if inside(dest) else srcs[0]
    return home if inside(home) else srcs[0]

def _take_download(p, it):
    """Name and tag a downloaded song from what was asked for. Returns its new path."""
    # a file with the wrong ending cannot take tags: give it the right one first
    if p.lower().endswith(".mp3"):
        with open(p, "rb") as h: head = h.read(12)
        for at, magic, ext in ((4, b"ftyp", ".m4a"), (0, b"fLaC", ".flac"), (0, b"OggS", ".ogg")):
            if head[at:at + len(magic)] == magic:
                q = os.path.splitext(p)[0] + ext
                if not os.path.exists(q): os.rename(p, q); p = q
                break
    raw = str(it.get("title", ""))
    feats = [n for x in re.findall(_DLFEAT, raw, flags=re.I) for n in _split_names(x)]
    name = title_fix(re.sub(_DLFEAT, "", raw, flags=re.I).strip())
    artist = str(it.get("artist", "")).strip()
    full = "%s - %s" % (name, ", ".join([artist] + [f for f in feats if f.lower() != artist.lower()]))
    folder = _visible_folder(os.path.dirname(p)); os.makedirs(folder, exist_ok=True)
    here = os.path.join(folder, os.path.basename(p))
    if os.path.abspath(here) != os.path.abspath(p):
        if os.path.exists(here):
            a, b = os.path.splitext(here); here = "%s %s%s" % (a, os.urandom(2).hex(), b)
        shutil.move(p, here)
    want = name_for(here, full)
    if want and not claim_name(here, want): MOVED[here] = want; here = want
    al = str(it.get("album") or "").strip()
    tags = {"title": full, "artist": artist, "album": al, "albumartist": artist if al else "",
            "track": str(it.get("track") or "") if al else ""}
    if it.get("year"): tags["year"] = str(it["year"])
    write_tags(here, tags)
    mark(here, "1")
    return here

def watch(items):
    """Look for songs you just downloaded. A match is named "Title - Artist", tagged (with its album when you got it
    from an album) and put where the app shows it. Returns what was found."""
    roots = [os.path.abspath(p) for p in sources()]
    for extra in ("/storage/emulated/0/Download", "/storage/emulated/0/Downloads", "/storage/emulated/0/Music", CFG.get("dest") or ""):
        if extra and os.path.isdir(extra) and os.path.abspath(extra) not in roots: roots.append(os.path.abspath(extra))
    oldest = min([it.get("t", 0) / 1000 for it in items] or [time.time()]) - 600
    cands = []
    def walk(d, depth):
        try: ents = list(os.scandir(d))
        except Exception: return
        for e in ents:
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < 3 and not e.name.startswith(".") and e.name != "Android": walk(e.path, depth + 1)
                elif e.is_file() and not e.name.startswith(".") and e.name.rsplit(".", 1)[-1].lower() in ("mp3", "m4a", "flac", "ogg"):
                    st = e.stat(); when = max(st.st_mtime, st.st_ctime)
                    if when >= oldest and time.time() - when > 4: cands.append((when, e.path))   # 4 s: still being written
            except Exception: pass
    for r_ in roots: walk(r_, 0)
    cands.sort(reverse=True)
    found, used = [], set()
    stage = os.path.join(APP_DIR, ".watch")
    for it in items:
        hit = None
        for when, p in cands:
            if p in used or when < it.get("t", 0) / 1000 - 600 or not os.path.exists(p): continue
            if not song_state(p) and _dl_match(p, it): hit = p; break
        if not hit: continue
        used.add(hit)
        try:
            if not it.get("loose"):
                new = _take_download(hit, it); used.add(new)
                found.append({"id": it.get("id"), "path": new}); media_scan([new, hit])
                continue
            shutil.rmtree(stage, ignore_errors=True); os.makedirs(stage, exist_ok=True)
            home = os.path.dirname(hit); shutil.move(hit, os.path.join(stage, os.path.basename(hit)))
            moved = []
            try: res = rename_one(stage)
            finally:
                target = _visible_folder(home)
                for f in os.listdir(stage):
                    try:
                        os.makedirs(target, exist_ok=True); t_ = os.path.join(target, f)
                        if os.path.exists(t_): t_ = os.path.join(home, f)
                        shutil.move(os.path.join(stage, f), t_); moved.append(t_)
                    except Exception: log_exc("watch: move back")
                if moved: media_scan(moved + [hit])
            if res.get("ok") and moved: found.append({"id": it.get("id"), "path": moved[0]})
        except Exception: log_exc("watch")
    shutil.rmtree(stage, ignore_errors=True)
    return {"found": found}


_SMALLW = {"and", "or", "but", "nor", "in", "of", "on", "at", "to", "a", "an", "the", "for"}
def title_case(t):
    """Title rule: more than 4 words -> only the first letter is a capital; 4 words or fewer -> every word starts with a capital, except small words (and, or, but, in ...)."""
    words = t.split()
    real = [w for w in words if any(c.isalpha() for c in w)]
    if not real: return t
    def cap(w):
        for i, c in enumerate(w):
            if c.isalpha(): return w[:i] + c.upper() + w[i + 1:].lower()
        return w
    first = next(i for i, w in enumerate(words) if any(c.isalpha() for c in w))
    out = []
    for i, w in enumerate(words):
        if len(real) > 4: out.append(cap(w) if i == first else w.lower())
        elif i == first or w.lower().strip(".,!?;:()[]\"'") not in _SMALLW: out.append(cap(w) if not (w.isupper() and 2 <= len(w) <= 3 and w.isalpha()) else w)
        else: out.append(w.lower())
    return " ".join(out)

def strip_release(t):
    """The word "Release" is almost never part of a real title (it comes from "Official Release", "(Release)" and so on): it is removed."""
    s0 = str(t or "")
    s1 = re.sub(r"\s*[\(\[]\s*(official\s+)?release\s*[\)\]]", "", s0, flags=re.I)
    s1 = re.sub(r"(?<![\w'\-])(official\s+)?release(?![\w'\-])", "", s1, flags=re.I)
    s1 = re.sub(r"\s{2,}", " ", s1).strip(" -–—,:;|")
    return s1 if s1 and any(c.isalnum() for c in s1) else s0

def title_fix(t): return title_case(strip_release(t))

def patched(srcdir=None):
    src = base64.b64decode("".join(CLEANER_B64.split())).decode("utf-8")
    for name, val in (("DOWNLOADS", srcdir or sources()[0]), ("MUSIC", CFG["dest"]), ("REVIEW", to_review_dir()), ("REVIEW_NOW", review_now_dir()),
                      ("ARTISTS_FILE", APP_DIR + "/artists.txt"), ("CACHE_FILE", APP_DIR + "/cleaner_cache.json"), ("LIB_DIRS", [CFG["dest"], BASE + "/Download"])):
        src = re.sub(r"(?m)^%s = .*$" % name, lambda _m, n=name, v=val: "%s = %r" % (n, v), src)
    src = src.replace("Check the name, or run 'termux-setup-storage' and tap Allow.", "Check the folder name, and that the app has file access.")
    # every title the cleaner writes (file name and tag) follows the title rule
    src = src.replace("def label(title, artists):\n    return f\"{title} - {', '.join(artists)}\"", "_TC = None\ndef label(title, artists):\n    return f\"{_TC(title) if _TC else title} - {', '.join(artists)}\"")
    # a song whose new name is already taken by another copy of the same song: not a failure, the two are merged (see dup_resolve)
    src = src.replace("""        chk = mutagen.File(dest, easy=True)
        print("        artist tag now:", chk.get("artist") if chk else "?")
""", "")      # it re-opened every song after saving it, only to print its artist
    src = src.replace("""    if os.path.exists(dest) and not same:
        print("        skipped: a song with that name already exists")
        return False""", """    _ex = None if same else (dest if os.path.exists(dest) else next((dest[:-len(ext)] + e for e in EXTS if e != ext.lower() and os.path.exists(dest[:-len(ext)] + e)), None))
    if _ex:
        _r = _DUP(src, _ex) if _DUP else False
        if _r is True: return True
        if _r != "go":
            print("        skipped: a song with that name already exists")
            return False""")
    src = src.replace('                kind, why = "review", "a song with that name already exists"', '                if not _DUP: kind, why = "review", "a song with that name already exists"')
    src = src.replace("    _ex = None if same else (dest if", "    _cs = (not same) and _sf(src, dest)\n    _ex = None if (same or _cs) else (dest if")
    src = src.replace("        if not same:\n            shutil.move(src, dest)\n        if INPLACE:\n            mark_state(dest", "        if not same:\n            _mv(src, dest)\n        if INPLACE:\n            mark_state(dest")
    src = src.replace("if INPLACE and not REDO and song_state(src):", "if src in _HOLD or (INPLACE and not REDO and song_state(src)):")
    src = ("_DUP = None\n_HOLD = ()\ndef _sf(a, b):\n    try: return os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b)\n    except OSError: return False\n"
           "def _mv(a, b):\n    if _sf(a, b) and a != b:\n        t = a + '.rn_tmp'; os.rename(a, t); os.rename(t, b); return\n    shutil.move(a, b)\n") + src
    return src

def _load_cleaner(argv, srcdir=None):
    mod = types.ModuleType("music_cleaner_run"); mod.__file__ = "cleaner.py"
    old = sys.argv; sys.argv = ["cleaner"] + list(argv)
    try: exec(compile(patched(srcdir), "cleaner.py", "exec"), mod.__dict__)
    finally: sys.argv = old
    mod._TC = title_fix
    mod._DUP = dup_resolve
    mod._HOLD = HOLD
    _ss0, _ms0 = mod.song_state, mod.mark_state          # the cleaner reads every file's hidden tag: remember it until the file changes
    def _ss(pth):
        try: st = os.stat(pth); k = (st.st_mtime_ns, st.st_size)
        except OSError: return _ss0(pth)
        h = _SSC.get(pth)
        if h and h[0] == k: return h[1]
        v = _ss0(pth); _SSC[pth] = (k, v); return v
    def _ms(pth, state):
        _SSC.pop(pth, None)
        try: return _ms0(pth, state)
        finally: _SSC.pop(pth, None)
    mod.song_state, mod.mark_state = _ss, _ms
    mod.run_scan = media_scan
    _fin, _plain = mod.finish, mod.move_plain
    def _finish(src, *a, **k):
        stop_check()
        try: return _fin(src, *a, **k)
        finally: PROG.append(src)
    def _move(src, *a, **k):
        stop_check()
        try: return _plain(src, *a, **k)
        finally: PROG.append(src)
    mod.finish, mod.move_plain = _finish, _move
    _wt = mod.write_tags
    def _write(path, title, artists):
        try: _wt(path, title, artists)
        except mutagen.MutagenError:
            write_tags(path, {"title": mod.label(title, artists), "artist": artists[0], "albumartist": artists[0]})
    mod.write_tags = _write
    _orig_decide = mod.decide
    def _decide(stem, known, idx, mode="auto", path=None):
        r = _orig_decide(stem, known, idx, mode, path)
        try:
            if r[0] == "review" and "no artist" in str(r[2]) and CFG.get("web", 1) and WEB["net"]:
                s0 = mod.clean(stem, mode)[0]; words = s0.split()          # "Adele Skyfall": is the start of the name an artist online?
                for n in (3, 2, 1):
                    if len(words) <= n: continue
                    dz = dz_find(" ".join(words[:n]))
                    if dz and wkey(dz["name"]) == wkey(" ".join(words[:n])) or (dz and n == 1 and len(words[0]) > 3 and difflib.SequenceMatcher(None, wkey(dz["name"]), wkey(words[0])).ratio() >= 0.84):
                        return _orig_decide(dz["name"] + " - " + " ".join(words[n:]), known, idx, mode, path)
        except Exception: log_exc("artist at the start of the name")
        try:
            if r[0] == "ok":
                t, a = web_fix(r[1][0], list(r[1][1]), idx)
                return "ok", (t, a), r[2]
        except Exception: log_exc("web lookup")
        return r
    mod.decide = _decide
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
def covers_dir(): return CFG.get("covers") or os.path.join(CFG["dest"], "Album covers")
def eff_folders(): return {"dest": CFG["dest"], "playlists": pl_dir(), "covers": covers_dir(), "app": APP_DIR}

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
        f = open_tags(p)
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
    d["dm"], d["nc"] = hidden_marks(p)
    return d

def _scan_raw(folder=None):
    out, seen = [], set()
    for base in ([folder] if folder else actives()):
        for root, dns, files in os.walk(base):
            dns[:] = [x for x in dns if os.path.abspath(os.path.join(root, x)) != os.path.abspath(trash_dir())]   # songs in the Trash are not part of the library
            for fn in files:
                p = os.path.join(root, fn)
                if fn.rsplit(".", 1)[-1].lower() in CFG["types"] and p not in seen: seen.add(p); out.append(read_song(p))
    return out

def _date_sig(p):
    f = mutagen.File(p, easy=True)
    return "|".join(str((f.get(k) or [""])[0]) for k in ("title", "artist", "date"))

def date_mark(paths):
    """Hidden 'date updated' tag. It stores title|artist|date, so it stops counting as soon as one of them is edited."""
    n = 0
    for p in paths:
        try:
            sig = _date_sig(p); ext = p.rsplit(".", 1)[-1].lower()
            if not re.search(r"\|(19|20)\d\d[^|]*$", sig) or sig.rsplit("|", 1)[1].startswith("1970"): continue
            if ext == "mp3":
                from mutagen.id3 import ID3, TXXX
                t = ID3(p); t.delall("TXXX:MUSICAPP_DATE"); t.add(TXXX(encoding=3, desc="MUSICAPP_DATE", text=[sig])); t.save(p, v2_version=3)
            elif ext in ("m4a", "mp4"):
                from mutagen.mp4 import MP4
                f = MP4(p); f["----:com.apple.iTunes:MUSICAPP_DATE"] = [sig.encode()]; f.save()
            elif ext in ("flac", "ogg"):
                f = mutagen.File(p); f["MUSICAPP_DATE"] = [sig]; f.save()
            else: continue
            n += 1
        except Exception: log_exc("date mark")
    return n

PICS = {}

def hidden_marks(p):
    """(date updated, no cover search), opening the file once."""
    try:
        ext = p.rsplit(".", 1)[-1].lower(); f = mutagen.File(p)
        if f is None or f.tags is None: return False, False
        if ext == "mp3": dm, nc = "TXXX:MUSICAPP_DATE" in f.tags, "TXXX:MUSICAPP_NOCOVER" in f.tags
        elif ext in ("m4a", "mp4"): dm, nc = "----:com.apple.iTunes:MUSICAPP_DATE" in f.tags, "----:com.apple.iTunes:MUSICAPP_NOCOVER" in f.tags
        else: dm, nc = "MUSICAPP_DATE" in f.tags, "MUSICAPP_NOCOVER" in f.tags
        return (dm and date_marked(p)), nc
    except Exception: return False, False

def set_tag(paths, tag, on):
    name = "MUSICAPP_DATE" if tag == "dm" else "MUSICAPP_NOCOVER"
    if tag == "dm" and on: return date_mark(paths)
    n = 0
    for p in paths:
        try:
            ext = p.rsplit(".", 1)[-1].lower()
            if ext == "mp3":
                from mutagen.id3 import ID3, TXXX
                t = ID3(p); t.delall("TXXX:" + name)
                if on: t.add(TXXX(encoding=3, desc=name, text=["1"]))
                t.save(p, v2_version=3)
            else:
                f = mutagen.File(p)
                key = "----:com.apple.iTunes:" + name if ext in ("m4a", "mp4") else name
                if key in f.tags: del f.tags[key]
                if on: f[key] = [b"1"] if ext in ("m4a", "mp4") else ["1"]
                f.save()
            TAGC.pop(p, None); n += 1
        except Exception: log_exc("set tag")
    return n

def date_marked(p):
    try:
        ext = p.rsplit(".", 1)[-1].lower(); f = mutagen.File(p)
        if ext == "mp3": v = f.tags.get("TXXX:MUSICAPP_DATE"); v = str(v.text[0]) if v else ""
        elif ext in ("m4a", "mp4"): v = f.get("----:com.apple.iTunes:MUSICAPP_DATE"); v = bytes(v[0]).decode("utf-8") if v else ""
        else: v = str((f.get("MUSICAPP_DATE") or [""])[0])
        return bool(v) and v == _date_sig(p)
    except Exception: return False

def album_find(artist, album):
    """An album missing from the artist's list is searched for by artist + album name."""
    try:
        key = lambda x: re.sub(r"\W", "", _plain_title(x).lower())
        for a in (dz_get("search/album", {"q": artist + " " + album}) or {}).get("data", []):
            if key(a.get("title", "")) != key(album): continue
            if key(artist) != key(a.get("artist", {}).get("name", "")): continue
            tr = (dz_get("album/%s/tracks" % a["id"], {"limit": 200}) or {}).get("data", [])
            if tr: return {"title": a["title"], "year": "", "tracks": [{"n": i + 1, "title": t["title"]} for i, t in enumerate(tr)]}
    except Exception: log_exc("album find")
    return {}

def sg_off(add):
    """Suggestions removed for good."""
    if add: CFG["sg_off"] = sorted(set(CFG.get("sg_off", [])) | set(add)); save_cfg()
    return {"off": CFG.get("sg_off", [])}

MOVED = {}   # old path -> new path, so Undo still finds a file whose name has changed
def follow(p):
    for _ in range(20):
        if os.path.exists(p) or p not in MOVED: break
        p = MOVED[p]
    return p

def name_for(p, title):
    """The path this song should have for its title, or '' when nothing should change."""
    t = re.sub(r'[\\/:*?"<>|]', "", str(title or "")).strip(" .")
    want = t + os.path.splitext(p)[1]
    if not t or want == os.path.basename(p) or len(want.encode("utf-8")) > 250: return ""
    return os.path.join(os.path.dirname(p), want)

def move_name(old, new):
    """Rename old to new inside one folder; returns '' when done, else why not.
    It goes through a temporary name, because phone storage ignores a rename that only changes capital letters."""
    folder, name = os.path.split(new)
    tmp = os.path.join(folder, "rn-tmp-%s%s" % (os.urandom(4).hex(), os.path.splitext(old)[1]))
    try:
        if name in os.listdir(folder or "."): return "another file already has this name"
        os.rename(old, tmp)
        try:
            taken = os.path.exists(new)    # the old file is out of the way, so this can only be a different one
            os.rename(tmp, old if taken else new)
        except OSError:
            os.rename(tmp, old); raise
        if taken: return "another file already has this name"
    except OSError:
        log_exc("rename " + os.path.basename(old)); return "the phone refused the new name"
    return ""

def claim_name(old, new):
    """move_name for renaming: when another copy of the song already has the name, the two are merged (see dup_resolve).
    Returns '' when the song now lives under the new name, else why not."""
    why = move_name(old, new)
    if why and os.path.isfile(new):
        r = dup_resolve(old, new)
        if r is True: return ""                     # the other copy was the better one: it stays, this one is in the Trash
        if r == "go": why = move_name(old, new)     # this one was the better one: the other is in the Trash, the name is free
    return why

def rename_to_title(p, title):
    np_ = name_for(p, title)
    if not np_ or move_name(p, np_): return p
    MOVED[p] = np_; MOVED.pop(np_, None)
    return np_

def save_tags(items):
    moved = {}
    for it in items:
        p = follow(it["path"]); old_title = read_song(p)["title"]
        write_tags(p, it["tags"]); np_ = p
        if it["tags"].get("title") and it["tags"]["title"] != old_title: np_ = rename_to_title(p, it["tags"]["title"])
        if np_ != it["path"]: moved[it["path"]] = np_
    after_move(moved, [moved.get(it["path"], it["path"]) for it in items])
    return {"ok": 1, "moved": moved}

def after_move(moved, changed):
    try:
        if moved: pl_remap(list(moved.items()))
    except Exception: log_exc("playlists after rename")
    new = {p.casefold() for p in changed}    # an old name that differs only in capitals would be listed twice
    media_scan(changed + [p for p in moved if p.casefold() not in new])

def name_check():
    """Renamed songs whose file name is not their title."""
    out = []
    for p in lib_files():
        if song_state(p) != "1": continue
        t = read_song(p)["title"]; np_ = name_for(p, t)
        if np_ and " - " in t: out.append({"path": p, "old": os.path.basename(p), "new": os.path.basename(np_)})
    return {"items": out}

def name_fix(paths):
    moved, left = {}, []; DUPN[0] = 0; DIFF.clear()
    for p in paths:
        if not os.path.exists(p): left.append({"name": os.path.basename(p), "why": "the file is no longer there"}); continue
        np_ = name_for(p, read_song(p)["title"])
        if not np_: continue
        why = claim_name(p, np_)
        if p in DIFF: why = "another file has this name but is a different length"
        if why: left.append({"name": os.path.basename(p), "why": why}); continue
        moved[p] = np_; MOVED[p] = np_; MOVED.pop(np_, None)
    after_move(moved, list(moved.values()))
    return {"ok": len(moved), "left": left, "dups": DUPN[0], "undo": 1 if moved else 0}

OTHER_KINDS = ((0, b"\x1a\x45\xdf\xa3", "WebM"), (0, b"RIFF", "WAV"), (0, b"OggS", "Ogg"), (0, b"fLaC", "FLAC"), (4, b"ftyp", "M4A/MP4"))

def open_tags(path):
    """Like mutagen.File(easy=True). An .mp3 whose audio start cannot be found (stray data, unusual frames) still gets its tags."""
    try:
        f = mutagen.File(path, easy=True)
        if f is not None: return f
    except mutagen.MutagenError:
        if not path.lower().endswith(".mp3"): raise
    if not path.lower().endswith(".mp3"): return None
    with open(path, "rb") as h: head = h.read(12)
    for at, mark_, kind in OTHER_KINDS:     # a different format under an .mp3 name: writing MP3 tags into it could break it
        if head[at:at + len(mark_)] == mark_: raise ValueError("this is really a %s file named .mp3, it needs converting" % kind)
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3NoHeaderError
    try: f = EasyID3(path)
    except ID3NoHeaderError: f = EasyID3(); f.filename = path
    f.info = None
    return f

def links(title, track):
    """Songs you linked to a track by hand: {song title: [track keys]}."""
    if title and track:
        d = CFG.setdefault("links", {}); d[title] = sorted(set(d.get(title, [])) | {track}); save_cfg()
    return {"links": CFG.get("links", {})}

def write_tags(path, tags):
    f = open_tags(path)
    easy_id3 = type(f).__name__ == "EasyID3"
    if not easy_id3 and f.tags is None: f.add_tags()
    for k, v in tags.items():
        if k in KEYS:
            if k == "track" and not str(v).isdigit(): v = ""
            if k == "year": v = re.sub(r"\D", "", str(v))[:4]
            if v: f[KEYS[k]] = [v]
            elif KEYS[k] in f: del f[KEYS[k]]
    if easy_id3: f.save(path, v2_version=3)
    else: f.save()

_SSC = {}
def song_state(p):
    """Cached by the file's modification time: the hidden tag of a song that did not change is read only once."""
    try: st = os.stat(p); k = (st.st_mtime_ns, st.st_size)
    except OSError: return _song_state_raw(p)
    h = _SSC.get(p)
    if h and h[0] == k: return h[1]
    v = _song_state_raw(p); _SSC[p] = (k, v); return v

def _song_state_raw(p):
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
    _SSC.pop(p, None)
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
    if not any(f.lower().endswith((".mp3", ".m4a", ".flac", ".ogg")) and not song_state(os.path.join(srcdir, f)) for f in audio_in(srcdir)): return {"ok": 0, "failed": 0}
    DUPN[0] = 0
    r = run_cleaner(srcdir, ["--go"])
    tail = "\n".join((r.stdout + "\n" + r.stderr).strip().splitlines()[-6:])
    if r.returncode != 0: return {"error": "The cleaner stopped with an error:\n" + tail}
    fl = failed_list(srcdir, r.stdout)
    okl = sum(1 for ln in r.stdout.splitlines() if re.match(r"^OK\s+.+?\s{2}->\s", ln))
    bad = sum(1 for ln in r.stdout.splitlines() if re.match(r"^\s*(FAILED:|skipped: a song with that name)", ln))
    rev = sum(1 for ln in r.stdout.splitlines() if re.match(r"^REVIEW( NOW)?\s+.+?\s{3}\(", ln))
    ok = max(0, okl - bad)
    return {"ok": ok, "failed": rev + bad, "tail": tail, "fl": fl, "dups": DUPN[0]}

def failed_list(srcdir, out):
    """The songs the cleaner could not rename, with the reason. None of them gets the 'renamed' tag
    (that tag is written only after the new name and tags were saved; a failed song is marked 'review' instead)."""
    fl, last = {}, None
    for ln in (out or "").splitlines():
        m = re.match(r"^(REVIEW NOW|REVIEW)\s+(.+?)\s{3}\((.*)\)\s*$", ln)
        if m: fl[m.group(2)] = m.group(3); last = None; continue
        m = re.match(r"^OK\s+(.+?)\s{2}->\s", ln)
        if m: last = m.group(1); continue
        if last and re.match(r"^\s*skipped: a song with that name", ln): fl[last] = "another file already has this name"; continue
        m = re.match(r"^\s*FAILED:\s*(.*)$", ln)
        if m and last: fl[last] = "could not save it: " + m.group(1)[:120]
    res = []
    for f, why in fl.items():
        pth = os.path.join(srcdir, f)
        if os.path.exists(pth) and song_state(pth) != "1": res.append({"path": pth, "name": f, "why": why})
    return res

def quick_rename():
    if not cleaner_ok():
        return {"error": "music_cleaner.py not found in Termux home folder"}
    ok = failed = dups = 0; err = None; tail = ""; fl = []
    for s in sources():
        r = rename_one(s)
        if "error" in r: err = err or r["error"]; continue
        ok += r["ok"]; failed += r["failed"]; dups += r.get("dups", 0); tail = r.get("tail", tail); fl += r.get("fl", [])
    if ok == 0 and failed == 0:
        return {"error": err or "There are no songs to rename in the selected folders.\n" + "\n".join(sources())}
    return {"ok": ok, "failed": failed, "fl": fl, "dups": dups}

# Undo: one entry for one whole action (a rename with everything that belongs to it). Before a song is written for the first
# time its complete tag data is saved, byte for byte (every tag, the photo, the hidden "renamed" tag), and every rename or
# move is noted. Undo puts the files back under their old names and places and writes the old tag data into them.
UNDO_J = []        # the last 5 actions, newest last (kept on disk too, so closing the app does not lose them)
UNDO_FILE = APP_DIR + "/undo_journal.json"
UNDO_DIR = APP_DIR + "/undo"
UNDO_T = threading.local()      # UNDO_T.rec: the entry this thread is recording into

def undo_save():
    try:
        os.makedirs(os.path.dirname(UNDO_FILE), exist_ok=True)
        with open(UNDO_FILE + ".tmp", "w", encoding="utf-8") as f: json.dump(UNDO_J, f, ensure_ascii=False)
        os.replace(UNDO_FILE + ".tmp", UNDO_FILE)
    except Exception: log_exc("undo save")

def undo_load():
    try:
        if os.path.exists(UNDO_FILE):
            UNDO_J[:] = [j for j in json.load(open(UNDO_FILE, encoding="utf-8")) if "gid" in j][-5:]
    except Exception: log_exc("undo load")

def _tag_parts(data):
    """Splits an mp3 into (tag block at the start, the sound itself, old-style tag at the end)."""
    n = 0
    if data[:3] == b"ID3" and len(data) > 10:
        n = 10 + ((data[6] & 127) << 21 | (data[7] & 127) << 14 | (data[8] & 127) << 7 | (data[9] & 127)) + (10 if data[5] & 16 else 0)
    m = len(data) - 128 if len(data) - n >= 128 and data[-128:-125] == b"TAG" else len(data)
    return data[:n], data[n:m], data[m:]

def _is_song(p):
    p = p[:-7] if p.endswith(".rn_tmp") else p
    return p.rsplit(".", 1)[-1].lower() in MIME

def _undo_keep(rec, path):
    """Saves what a song holds now, once, before it is changed for the first time."""
    orig = rec["origin"].get(path, path)
    if orig in rec["files"] or not os.path.isfile(path): return
    folder = os.path.join(UNDO_DIR, rec["gid"]); os.makedirs(folder, exist_ok=True)
    name = os.path.join(folder, "%d.bak" % len(rec["files"]))
    mp3 = path.lower().endswith(".mp3")
    if mp3:
        with open(path, "rb") as f: head, _, tail = _tag_parts(f.read())
        with open(name, "wb") as f: f.write(head + tail)
    else: shutil.copyfile(path, name)     # other formats keep their tags inside the file: keep a whole copy
    rec["files"][orig] = {"bak": name, "head": len(head) if mp3 else -1, "mtime": os.stat(path).st_mtime_ns}

def _undo_audit(event, args):
    """Python tells us about every file that is opened: a song opened for writing is saved first."""
    if event != "open": return
    rec = getattr(UNDO_T, "rec", None)
    if rec is None: return
    path, mode = args[0], args[1]
    if not isinstance(path, str) or not isinstance(mode, str) or not set(mode) & set("wa+"): return
    if path.startswith(UNDO_DIR) or not _is_song(path): return
    try: _undo_keep(rec, path)
    except Exception: log_exc("undo: saving the tags")
sys.addaudithook(_undo_audit)

def _pl_snapshot():
    with PL_LOCK: return {l["name"]: list(l["songs"]) for l in PL["lists"]}

class undo_record:
    """with undo_record(id): every song change inside belongs to the undo entry with this id (None: nothing is recorded)."""
    def __init__(self, gid): self.gid = gid and re.sub(r"\W", "", str(gid))[:40]
    def __enter__(self):
        self.rec = None
        if not self.gid or getattr(UNDO_T, "rec", None) is not None: return self
        if not UNDO_J: undo_load()
        rec = next((j for j in UNDO_J if j["gid"] == self.gid), None)
        if rec is None: rec = {"gid": self.gid, "ev": [], "files": {}, "pl": _pl_snapshot(), "pl2": {}}
        cur = {}
        for a, b in rec["ev"]: cur[b] = cur.pop(a, a)
        rec["origin"] = cur                       # where a file is now -> where it was before the action
        self.rec, self.ren, self.rep = rec, os.rename, os.replace
        def note(a, b):
            a, b = str(a), str(b)
            if _is_song(a) or _is_song(b):
                rec["ev"].append([a, b]); rec["origin"][b] = rec["origin"].pop(a, a)
        def _ren(a, b, *k, **kw): r = self.ren(a, b, *k, **kw); note(a, b); return r
        def _rep(a, b, *k, **kw): r = self.rep(a, b, *k, **kw); note(a, b); return r
        os.rename, os.replace, UNDO_T.rec = _ren, _rep, rec
        return self
    def __exit__(self, *exc):
        rec = self.rec
        if rec is None: return False
        os.rename, os.replace, UNDO_T.rec = self.ren, self.rep, None
        rec.pop("origin", None); rec["pl2"] = _pl_snapshot()
        if rec["ev"] or rec["files"]:
            if rec not in UNDO_J: UNDO_J.append(rec)
            for old in UNDO_J[:-5]: shutil.rmtree(os.path.join(UNDO_DIR, old["gid"]), ignore_errors=True)
            del UNDO_J[:-5]; undo_save()
        return False

STOP = []     # filled when you tap outside the progress window
class StopRename(BaseException): pass   # BaseException: the cleaner's own error handling must not swallow it
def stop_check():
    if STOP: raise StopRename()

def apply_edits(edits, skips=(), rechecks=(), moves=(), only=None):
    with undo_record("a%d" % time.time_ns()):    # (inside a request that already records, this adds nothing)
        rec = UNDO_T.rec
        try: res = _apply_edits(edits, skips, rechecks, moves, only)
        except StopRename: res = {"cancelled": 1, "ok": 0, "failed": 0}
        if isinstance(res, dict) and "error" not in res and (rec["ev"] or rec["files"]): res["undo"] = 1
    return res

def undo_apply():
    if not UNDO_J: undo_load()
    if not UNDO_J: return {"error": "Nothing to undo"}
    j = UNDO_J.pop(); undo_save()
    final = {}                                    # old place -> where the file ended up
    cur = {}
    for a, b in j["ev"]: cur[b] = cur.pop(a, a)
    for now, orig in cur.items(): final[orig] = now
    touched, failed = set(), set()
    for a, b in reversed(j["ev"]):                # names and places first, newest change first
        try:
            if os.path.exists(b) and (not os.path.exists(a) or os.path.samefile(a, b)):
                os.makedirs(os.path.dirname(a), exist_ok=True); os.rename(b, a)
        except Exception: log_exc("undo: rename")
    for orig, now in final.items():
        if orig != now:
            (touched if os.path.exists(orig) else failed).add(orig)
    for orig, r in j["files"].items():            # then the tags, exactly as they were
        try:
            if not os.path.isfile(orig): failed.add(orig); continue
            with open(orig, "rb") as f: now = f.read()
            with open(r["bak"], "rb") as f: old = f.read()
            if r["head"] >= 0: old = old[:r["head"]] + _tag_parts(now)[1] + old[r["head"]:]
            if old != now:
                with open(orig, "wb") as f: f.write(old)
                touched.add(orig)
            os.utime(orig, ns=(r["mtime"], r["mtime"]))       # "Date added" order stays as it was
        except Exception: log_exc("undo: tags"); failed.add(orig)
    paths = set(final) | set(final.values()) | set(j["files"])
    for p in paths: TAGC.pop(p, None); _SSC.pop(p, None)
    MOVED.clear(); _cl.clear()
    try:                                          # songs that came back from the Trash leave its list
        t = trash_load(); gone = [n for n in t if not os.path.exists(os.path.join(trash_dir(), n))]
        if gone:
            for n in gone: t.pop(n)
            trash_save(t)
    except Exception: log_exc("undo: trash list")
    try:
        with PL_LOCK:
            back = []
            for l in PL["lists"]:
                n = l["name"]
                if n in j["pl"] and l["songs"] == j["pl2"].get(n) and l["songs"] != j["pl"][n]:
                    l["songs"] = list(j["pl"][n]); back.append(n)
                    if l.get("file"): l["dirty"] = True
            if back:
                pl_store()
                for n in back: pl_api_write(n)
    except Exception: log_exc("undo: playlists")
    media_scan([p for p in paths if _is_song(p) and not p.startswith(APP_DIR + "/")])
    shutil.rmtree(os.path.join(UNDO_DIR, j["gid"]), ignore_errors=True)
    return {"ok": len(touched), "failed": len(failed)}

def _apply_edits(edits, skips=(), rechecks=(), moves=(), only=None):
    if not cleaner_ok(): return {"error": "The cleaner is missing from the app file"}
    if only is not None:   # you were looking at only some songs (search, selection ...): every other song stays exactly as it is
        onl = set(only); skips = set(skips)
        for base in sources():
            for fn in audio_in(base):
                if fn not in onl and not song_state(os.path.join(base, fn)): skips.add(fn)
    typed = {e.get("src"): e for e in edits if e.get("src")}
    listed = {mv.get("src") for mv in moves}   # a song whose title you typed yourself is renamed only to what you typed
    skips = set(skips) | {os.path.basename(p) for p, e in typed.items() if p in listed and (e.get("tags") or {}).get("title")}
    miss = {}   # path -> why it could not be renamed
    HOLD.clear(); DIFF.clear()   # songs you skipped stay exactly as they are, with no tag, and are offered again next time
    for base in sources():
        for fn in os.listdir(base):
            if fn in skips and os.path.isfile(os.path.join(base, fn)): HOLD.add(os.path.join(base, fn))
    held = bool(HOLD)
    try: res = quick_rename()
    finally: HOLD.clear()
    dups = res.get("dups", 0); DUPN[0] = 0
    updated = 0; rcmv = []
    for rc in rechecks:  # already renamed songs whose name or tags no longer line up
        stop_check()
        p = rc.get("path")
        if not p or not os.path.exists(p): continue
        try:
            np_ = os.path.join(os.path.dirname(p), rc["new"])
            why_ = claim_name(p, np_) if np_ != p else ""
            if why_: miss[p] = why_; np_ = p
            tags = {"title": rc.get("title", ""), "artist": rc.get("artist", "")}; tags.update(rc.get("tags") or {})
            write_tags(np_, tags); mark(np_)
            if not why_: updated += 1; rcmv.append((p, np_))
        except Exception: log_exc("rename from the list")
        finally: PROG.append(p)
    if "error" in res:
        if updated or held: res = {"ok": 0, "failed": 0}
        else: return res
    for mv in moves:   # the file takes the name you typed, or else the one the list showed; online finds are renamed here
        stop_check()
        src, new = mv.get("src"), mv.get("new")
        if not src or not new: continue
        try:
            e = typed.get(src); title = str(((e or {}).get("tags") or {}).get("title") or "")
            title = re.sub(r'[\\/:*?"<>|]', "", title).strip()
            old_ = src if os.path.exists(src) else os.path.join(os.path.dirname(src), new)
            if not os.path.exists(old_): continue
            if title: new = title + os.path.splitext(new)[1]
            elif old_ != src: continue          # already renamed by the normal step
            np_ = os.path.join(os.path.dirname(src), new)
            if np_ != old_:
                why_ = claim_name(old_, np_)
                if why_: log("not renamed, %s: %s -> %s" % (why_, old_, new)); miss[src] = why_; continue
            mv["new"] = new
            if e: e["new"] = new
            if old_ == src:
                counted = song_state(np_) == "1"     # the name did not change and the normal step already counted it
                stem_ = os.path.splitext(new)[0]; tg = {"title": stem_}
                if " - " in stem_: tg["artist"] = stem_.rsplit(" - ", 1)[1].split(", ")[0]
                write_tags(np_, tg); res["ok"] = (res.get("ok", 0) or 0) + (0 if counted else 1)
            mark(np_)
        except Exception: log_exc("rename from the list")
        finally: PROG.append(src)
    # every song that was not renamed; the ones waiting for a yes/no answer have their own popup
    why = {x["path"]: x["why"] for x in res.get("fl", [])}
    why.update(miss)
    why.update({p: "another file has this name but is a different length" for p in DIFF})
    for p in [mv.get("src") for mv in moves]:
        if p: why.setdefault(p, "it could not be renamed")
    asked = {mv.get("src") for mv in moves} | {x.get("path") for x in rechecks}
    fl = [{"path": p, "name": os.path.basename(p), "why": w} for p, w in why.items()
          if os.path.exists(p) and (p in miss or song_state(p) not in ("1", "now"))
          and (p in miss or p in DIFF or p in asked)]   # songs left in To review were skipped, they did not fail
    res["fl"], res["failed"] = fl, len(fl)
    for e in edits:
        stop_check()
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
                if os.path.exists(t_):                   # a copy is already there: merge, never overwrite
                    r = dup_resolve(n_, t_)
                    if r is True: remap[n_] = t_
                    if r != "go": continue
                shutil.move(n_, t_); remap[n_] = t_; moved += 1
            except Exception: log_exc("move to the dedicated folder")
        done = {b for _, b in pairs}
        pairs = [(a, remap.get(b, b)) for a, b in pairs] + [(n_, t_) for n_, t_ in remap.items() if n_ not in done]
    res["moved"] = moved
    try: res["playlists"] = pl_remap(pairs)
    except Exception: res["playlists"] = []
    res["updated"] = updated; res["dups"] = dups + DUPN[0]; _cl.clear()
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

# ---------------------------------------------------------------- Trash and duplicates
TRASH_DAYS = 15
DUPN = [0]
APPLY = {"running": False, "res": None, "seen": True}
HOLD = set()  # songs this rename must leave exactly as they are
DIFF = set()  # same name as another file but a clearly different length: never merged
PROG = []     # songs the running rename has finished with (renamed or not), for the progress bar
def trash_dir(): return APP_DIR + "/Trash"
def trash_load():
    try: return json.load(open(trash_dir() + "/trash.json", encoding="utf-8"))
    except Exception: return {}
def trash_save(j):
    try:
        os.makedirs(trash_dir(), exist_ok=True)
        t = trash_dir() + "/trash.json"
        with open(t + ".tmp", "w", encoding="utf-8") as f: json.dump(j, f)
        os.replace(t + ".tmp", t)
        nm = trash_dir() + "/.nomedia"
        if not os.path.exists(nm): open(nm, "w").close()          # the phone's gallery/music apps do not list the Trash
    except Exception: log_exc("trash file")

def to_trash(p, why=""):
    """Moves a song into the Trash folder (kept 15 days, then deleted). Returns its name there, or None."""
    try:
        d = trash_dir(); os.makedirs(d, exist_ok=True)
        j = trash_load(); base = os.path.basename(p); stem, ext = os.path.splitext(base); name = base; n = 1
        while os.path.exists(os.path.join(d, name)) or name in j: n += 1; name = "%s (%d)%s" % (stem, n, ext)
        try: info = read_song(p)
        except Exception: info = {}
        try: shutil.move(p, os.path.join(d, name))
        except Exception:
            log_exc("move to trash (copying instead)")
            shutil.copy2(p, os.path.join(d, name))
            if not os.path.exists(os.path.join(d, name)): raise
            os.remove(p)
        j[name] = {"orig": p, "at": time.time(), "title": info.get("title", ""), "artist": info.get("artist", ""), "len": info.get("len", ""), "why": why}
        trash_save(j); TAGC.pop(p, None)
        return name
    except Exception: log_exc("move to trash"); return None

def keep_old_cover(path):
    """Before an album gets a new picture, the old one is kept in the Trash for 15 days."""
    try: data = get_art(path)[0]
    except Exception: data = None
    if not data: return
    inf = read_song(path)
    artist, album = (inf.get("artist") or "").strip(), (inf.get("album") or "").strip()
    d = trash_dir(); os.makedirs(d, exist_ok=True)
    ext = ".png" if data[:4] == b"\x89PNG" else ".jpg"
    name = "cover %d%s" % (int(time.time() * 1000), ext)
    with open(os.path.join(d, name), "wb") as f: f.write(data)
    j = trash_load()
    j[name] = {"orig": os.path.join(covers_dir(), name), "at": time.time(), "title": "Old cover: " + album, "artist": artist, "len": "", "why": "cover replaced"}
    trash_save(j)
    for old in cover_files(artist, album): os.remove(old)

def trash_purge():
    j = trash_load(); now = time.time(); ch = False
    for name, e in list(j.items()):
        fp = os.path.join(trash_dir(), name)
        if not os.path.exists(fp): del j[name]; ch = True; continue
        if now - e.get("at", now) > TRASH_DAYS * 86400:
            try: os.remove(fp)
            except Exception: pass
            del j[name]; ch = True
    if ch: trash_save(j)

def trash_list():
    trash_purge(); j = trash_load(); now = time.time(); out = []
    for n, e in j.items():
        out.append({"name": n, "title": e.get("title") or n, "artist": e.get("artist", ""), "len": e.get("len", ""),
                    "days": max(0, int(TRASH_DAYS - (now - e.get("at", now)) / 86400 + 0.999)), "at": e.get("at", 0)})
    out.sort(key=lambda x: -x["at"])
    return {"items": out}

def trash_recover(names):
    """A recovered song goes back to the folder it came from, without the 'renamed' tag, so it shows up in the rename list again."""
    j = trash_load(); back = 0
    for n in names:
        e = j.get(n); fp = os.path.join(trash_dir(), n)
        if not e or not os.path.exists(fp): continue
        try:
            folder = os.path.dirname(e.get("orig", ""))
            if not folder or not os.path.isdir(folder): folder = (sources() or [CFG["dest"]])[0]
            base = os.path.basename(e.get("orig", "")) or n; stem, ext = os.path.splitext(base); t = os.path.join(folder, base); k = 1
            while os.path.exists(t): k += 1; t = os.path.join(folder, "%s (%d)%s" % (stem, k, ext))
            shutil.move(fp, t)
            try: mark(t, "")
            except Exception: pass
            del j[n]; back += 1
        except Exception: log_exc("recover from trash")
    trash_save(j)
    try: _cl.clear()
    except Exception: pass
    return {"ok": back}

def trash_delete(names):
    j = trash_load(); n_ = 0
    for n in names:
        if n in j:
            try: os.remove(os.path.join(trash_dir(), n))
            except Exception: pass
            del j[n]; n_ += 1
    trash_save(j)
    return {"ok": n_}

_TAGK = ("title", "artist", "album", "genre", "year", "track")
def has_cover(p):
    try: return bool(get_art(p)[0])
    except Exception: return False

def info_score(p):
    """How much a song carries: every filled tag counts one, a photo outweighs all of them together."""
    try: d = read_song(p)
    except Exception: return 0
    return sum(1 for k in _TAGK if str(d.get(k, "")).strip()) + (100 if has_cover(p) else 0)

def fill_from(main, others, skip=()):
    """The tags (and the photo) the main song lacks are copied from the other copies. Anything listed in skip is not copied."""
    m = read_song(main); add = {}
    for k in _TAGK:
        if k in skip or str(m.get(k, "")).strip(): continue
        for o in others:
            try: v = str(read_song(o).get(k, "")).strip()
            except Exception: v = ""
            if v: add[k] = v; break
    if add:
        try: write_tags(main, add)
        except Exception: log_exc("copy tags")
    if "cover" not in skip and not has_cover(main):
        for o in others:
            data = get_art(o)[0]
            if data:
                try: set_cover(main, data)
                except Exception: log_exc("copy photo")
                break
    TAGC.pop(main, None)

def same_file(a, b):
    try: return os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b)
    except OSError: return False

def dup_resolve(src, dest):
    """The new name of a song is already taken by a copy of it. The copy with more info stays (it also gets the tags the other has and it lacks),
    the other goes to the Trash. True = nothing left to do, "go" = go on and give the song its new name, False = could not.
    Every step is tried on its own: a tag that cannot be copied never stops the merge, and one copy always stays."""
    try:
        if not (os.path.exists(src) and os.path.exists(dest)): return False
        if same_file(src, dest): return "go"          # the same file under another spelling (capital letters): nothing to merge, never to trash
        try:
            da, db = _dur(read_song(src)), _dur(read_song(dest))
            if da and db and abs(da - db) > 30: DIFF.add(src); return False   # two different recordings with one name: both stay (it shows up as a failed song)
        except Exception: pass
        keep_dest = info_score(dest) >= info_score(src)
        keep, lose = (dest, src) if keep_dest else (src, dest)
        try: fill_from(keep, [lose])
        except Exception: log_exc("duplicate at renaming: copying tags")
        if keep_dest:
            try: mark(dest, "1")
            except Exception: log_exc("duplicate at renaming: mark")
        if to_trash(lose, "same name") is None: return False
        if keep_dest:
            try: pl_remap([(src, dest)])
            except Exception: pass
        DUPN[0] += 1
        return True if keep_dest else "go"
    except Exception: log_exc("duplicate at renaming"); return False

_VERW = re.compile(r"\b(remix|mix|live|acoustic|unplugged|instrumental|karaoke|cover|edit|radio|demo|extended|slowed|sped|reverb|nightcore|8d|session|rework|bootleg|mashup|a cappella|acapella|remake|piano|orchestral|club|dub|vip|version)\b", re.I)
_FEATW = re.compile(r"^(?:feat|ft|featuring|with|prod)\b\.?\s*", re.I)
def _dur(d):
    try:
        n = [int(x) for x in str(d.get("len") or "").split(":")]
        return n[0] * 60 + n[1] if len(n) == 2 else (n[0] * 3600 + n[1] * 60 + n[2] if len(n) == 3 else 0)
    except Exception: return 0

def _dup_keys(d):
    """(title key, [artist keys], version marks) of a song as if it were already renamed: 'Title - Artist, Artist'.
    Words like remix / live / acoustic in brackets make a different song, 'official video' or 'remastered' do not."""
    t = str(d.get("title") or ""); a = str(d.get("artist") or "")
    stem = os.path.splitext(os.path.basename(d["path"]))[0]
    if not t.strip(): t = stem
    head, sep, tail = t.rpartition(" - ")
    names = []
    if sep and head.strip(): t = head; names += _split_names(tail)
    elif not a.strip() and " - " in stem: h2, _, t2 = stem.rpartition(" - "); t = h2; names += _split_names(t2)
    names += _split_names(a)
    ver = set()
    def grp(m):
        g = m.group(1).strip()
        if _FEATW.match(g): names.extend(_split_names(_FEATW.sub("", g)))
        else:
            for w in _VERW.findall(g): ver.add("mix" if w.lower() in ("mix", "remix", "rework", "bootleg") else w.lower())
        return " "
    t = re.sub(r"[\(\[]([^\)\]]*)[\)\]]", grp, t)
    fm = re.search(r"\s(?:feat|ft|featuring)\.?\s+(.+)$", t, re.I)
    if fm: names += _split_names(fm.group(1)); t = t[:fm.start()]
    keys = []
    for n in names:
        k = wkey(n)
        if k and k not in keys: keys.append(k)
    return wkey(t), keys, frozenset(ver)

_DUPSTOP = [False]
def _asim(aa, ab):
    """How alike two lists of artist names are, 0 to 1. One shared artist is enough (the order and the extra names do not matter),
    a typo or a name that contains the other counts too. A song with no artist at all is 'unknown' (0.6), not 'different'."""
    if not aa and not ab: return .6
    if not aa or not ab: return .6
    if set(aa) & set(ab): return 1.0
    best = 0.0
    for x in aa:
        for y in ab:
            if len(x) >= 4 and len(y) >= 4 and (x in y or y in x): best = max(best, .88); continue
            if abs(len(x) - len(y)) <= 4: best = max(best, difflib.SequenceMatcher(None, x, y).ratio())
    return best

def dup_sim(a, b):
    """(title similarity, artist similarity) of two songs, (0, 0) when they cannot be the same song (another version, titles too different)."""
    ta, aa, va = a; tb, ab, vb = b
    if not ta or not tb or va != vb: return 0.0, 0.0
    if abs(len(ta) - len(tb)) > max(2, int(0.2 * max(len(ta), len(tb)))): return 0.0, 0.0
    as_ = _asim(aa, ab)
    if as_ < .55: return 0.0, 0.0
    if ta == tb: ts = 1.0
    else:
        m = difflib.SequenceMatcher(None, ta, tb)
        if m.real_quick_ratio() < .8 or m.quick_ratio() < .8: return 0.0, 0.0
        ts = m.ratio()
    if ts < .8: return 0.0, 0.0
    return ts, as_

def dup_pairs(a, b):
    ts, as_ = dup_sim(a, b)
    return (ts + as_) / 2 if ts >= .8 and as_ >= .8 else 0.0

def dup_find(only=None):
    """Two lists. 'Duplicates': the same song (names alike, one artist in common or a typo, same length). Then 'related': songs that look like
    the same song but something is off (an artist missing, a bigger typo, a slightly different length), each one listed next to the best song it matches.
    The first song of each group is the one with the most info or a photo."""
    only = set(only) if only else None
    songs = []
    for p in lib_files():
        if _DUPSTOP[0]: return {"groups": [], "cancelled": 1}
        try: d = read_song(p)
        except Exception: continue
        if only is None or d["path"] in only: songs.append(d)
    keys = [_dup_keys(d) for d in songs]; durs = [_dur(d) for d in songs]
    n = len(songs)
    blocks = {}
    for i in range(n):
        t = keys[i][0]
        if not t: continue
        L = len(t); ks = {"a" + t[:3], "z" + t[-3:], "m" + t[max(0, L // 2 - 1):L // 2 + 2]}
        for w in re.findall(r"\w{5,}", t)[:2]: ks.add("w" + w[:5])
        for k in ks: blocks.setdefault(k, []).append(i)
    seen = set(); strict = []; loose = []
    for lst in blocks.values():
        if len(lst) > 900: continue
        if _DUPSTOP[0]: return {"groups": [], "cancelled": 1}
        for x in range(len(lst)):
            i = lst[x]
            for y in range(x + 1, len(lst)):
                j = lst[y]
                pr = (i, j) if i < j else (j, i)
                if pr in seen: continue
                seen.add(pr)
                dd = abs(durs[i] - durs[j]) if durs[i] and durs[j] else 0
                if dd > 15: continue
                ts, as_ = dup_sim(keys[i], keys[j])
                if not ts: continue
                if dd <= 6 and ((ts + as_) / 2 >= .9 and as_ >= .8 or ts >= .92 and as_ >= .85): strict.append(pr)
                elif as_ >= .55 and ts >= .85 and not (ts < 1.0 and as_ < .7): loose.append((ts + as_, pr))
    par = list(range(n))
    def find(x):
        while par[x] != x: par[x] = par[par[x]]; x = par[x]
        return x
    for i, j in strict:
        a_, b_ = find(i), find(j)
        if a_ != b_: par[b_] = a_
    groups = {}
    for i in range(n): groups.setdefault(find(i), []).append(i)
    out = []; used = set()
    def mk(g, rel):
        ps = sorted(g, key=lambda i: -info_score(songs[i]["path"]))
        mp = songs[ps[0]]["path"]; cv = ""
        if not has_cover(mp):
            for i in ps[1:]:
                if has_cover(songs[i]["path"]): cv = songs[i]["path"]; break
        o = {"main": mp, "others": [songs[i]["path"] for i in ps[1:]], "cv": cv}
        if rel: o["rel"] = 1
        return o
    for g in groups.values():
        if len(g) < 2: continue
        used.update(g); out.append(mk(g, 0))
    out.sort(key=lambda x: str(os.path.basename(x["main"])).lower())
    nb = {}
    gof = {}
    for g in groups.values():
        if len(g) > 1:
            best = max(g, key=lambda k: info_score(songs[k]["path"]))
            for k in g: gof[k] = best
    attach = {}
    for sc_, (i, j) in loose:
        if i in used and j in used: continue
        if i in used or j in used:
            u, o = (i, j) if i in used else (j, i)
            if sc_ > attach.get(o, (0, 0))[0]: attach[o] = (sc_, gof[u])
            continue
        nb.setdefault(i, {})[j] = sc_; nb.setdefault(j, {})[i] = sc_
    rel = []; taken = set()
    for i in sorted(nb, key=lambda k: -info_score(songs[k]["path"])):
        if i in taken: continue
        mem = [j for j in sorted(nb[i], key=lambda j: -nb[i][j]) if j not in taken]
        if not mem: continue
        taken.add(i); taken.update(mem); rel.append(mk([i] + mem, 1))
    by = {}
    for o, (sc_, mn) in attach.items():
        if o in taken: continue
        by.setdefault(mn, []).append(o)
    for mn, lst in by.items(): rel.append(mk([mn] + lst, 1))
    rel.sort(key=lambda x: str(os.path.basename(x["main"])).lower())
    return {"groups": out + rel}

DUPJ = {"id": 0, "running": False, "res": None}
def dup_start(only=None):
    """The search runs on its own thread, so it goes on (and the phone keeps the app alive) whatever the screen does; the page asks how it is going."""
    if DUPJ["running"]: _DUPSTOP[0] = True; time.sleep(.3)
    DUPJ["id"] += 1; jid = DUPJ["id"]; DUPJ.update(running=True, res=None); _DUPSTOP[0] = False
    def work():
        res = {"error": "The search failed"}
        job_begin("Looking for duplicates")
        try: res = dup_find(only)
        except Exception: log_exc("dup find")
        finally:
            n = len((res or {}).get("groups", []))
            try: job_end("Duplicate search finished", "%d groups found" % n)
            except Exception: job_end()
            if DUPJ["id"] == jid: DUPJ.update(running=False, res=res)
    threading.Thread(target=work, daemon=True).start()
    return {"id": jid}

def rename_retry(paths):
    """Try again for the songs that failed: no online search, no list, just the rename of these songs."""
    paths = [p for p in paths if os.path.exists(p)]
    names = [os.path.basename(p) for p in paths]
    for p in paths:
        try: mark(p, "")
        except Exception: log_exc("unmark for retry")
    TL.nonet = True
    try: return apply_edits([], set(), [], [], names)
    finally: TL.nonet = False

def dup_merge(groups):
    """Merge: the main song keeps everything it has and gets the tags it lacks (except those you took off), the other copies go to the Trash."""
    done = 0; gone = 0
    for g in groups:
        main = g.get("main"); others = [o for o in g.get("others", []) if os.path.exists(o) and o != main and not same_file(o, main)]
        if not main or not os.path.exists(main) or not others: continue
        try:
            fill_from(main, others, set(g.get("skip", [])))
            for o in others:
                if to_trash(o, "duplicate") is not None:
                    gone += 1
                    try: pl_remap([(o, main)])
                    except Exception: pass
            done += 1
        except Exception: log_exc("merge duplicates")
    try: _cl.clear()
    except Exception: pass
    return {"ok": done, "trashed": gone}

def unmark_renamed():
    """Takes the hidden 'renamed' tag off every song that has it."""
    job_begin("Removing the renamed tag")
    n = 0
    try:
        for p in state_songs("1"):
            try: mark(p, ""); n += 1
            except Exception: pass
        _cl.clear()
    finally: job_end("Renamed tag removed", "%d songs" % n)
    return {"ok": n}

def review_list(everything=False):
    if not cleaner_ok(): return {"error": "The cleaner is missing from the app file"}
    return {"items": [{"file": os.path.basename(p), "path": p, "dir": "now"} for p in sorted(set(state_songs("now")) | ({p for p in lib_files() if not song_state(p)} if everything else set()))]}

def review_lookup(path):
    """One waiting song: find it online and give it with and without what is in brackets. Not found anywhere -> To review."""
    c = cleaner(); m = c["m"]; f = os.path.basename(path); stem = os.path.splitext(f)[0]
    WEB.update(fails=0, net=True, down=False, until=time.time() + 40); TL.nonet = False; TL.dl = time.time() + PER_SONG
    try: w = web_resolve(f)
    except Exception: w = None
    finally: TL.dl = 0
    y = n = None
    if w:
        br = " ".join(re.findall(r"[\(\[][^\)\]]*[\)\]]", stem))
        base = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title_fix(w["title"])).strip()
        who = ", ".join(c["idx"].lookup(x) for x in w["artists"])
        n = "%s - %s" % (base, who); y = "%s %s - %s" % (base, br, who) if br else n
    else:
        try:
            out = []
            for mode in ("keep", "drop"):
                kind, data, _ = m.decide(stem, c["known"], c["idx"], mode, path)
                out.append(m.label(*data) if kind == "ok" else None)
            y, n = out
        except Exception: pass
    if not (y or n): mark(path, "review"); return {"drop": 1}
    return {"y": y or n, "n": n or y, "tags": read_song(path)}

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
    """A skipped song gets no tag at all: it is in no list and the next rename looks at it again."""
    for p in paths:
        if os.path.exists(p): mark(p, "")
    _cl.clear()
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

def dump_cover(path, data):
    """Every cover the app puts on a song is also saved as a picture file in the album covers folder (set in Advanced settings)."""
    try:
        inf = read_song(path); al = (inf.get("album") or "").strip(); ar = (inf.get("artist") or "").strip()
        if not al or al.lower() in ("unknown", "singles", "single"): return
        name = re.sub(r'[\\/:*?"<>|]', "", ("%s - %s" % (ar, al)) if ar else al).strip()[:120]
        d = covers_dir(); os.makedirs(d, exist_ok=True)
        png = data
        if data[:4] != b"\x89PNG":
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(data)).convert("RGB"); b = io.BytesIO(); im.save(b, "PNG"); png = b.getvalue()
            except Exception: pass
        ext = ".png" if png[:4] == b"\x89PNG" else ".jpg"
        out = os.path.join(d, name + ext)
        if not os.path.exists(out):
            with open(out, "wb") as f:
                f.write(png)
        # A normal filesystem write does not always notify Android's media index.
        # Ask MediaScanner to publish the image so Gallery apps can discover it.
        if BRIDGE is not None:
            try: BRIDGE.scanMedia(os.path.abspath(out), "image/png" if ext == ".png" else "image/jpeg")
            except Exception: log_exc("cover media scan")
    except Exception: log_exc("cover copy")

def cover_file(artist, album):
    """The picture of this album in the covers folder, or ''."""
    name = re.sub(r'[\\/:*?"<>|]', "", ("%s - %s" % (artist, album)) if artist else album).strip()[:120]
    for ext in (".png", ".jpg"):
        p = os.path.join(covers_dir(), name + ext)
        if os.path.isfile(p): return p
    return ""

def online_cover(artist, album):
    """The official album picture from Deezer, or from iTunes. Returns the image bytes or None."""
    key = lambda x: re.sub(r"\W", "", _plain_title(re.sub(r" - (Single|EP)$", "", str(x))).lower())
    urls = []
    try:
        for a in (dz_get("search/album", {"q": artist + " " + album}) or {}).get("data", []):
            if key(a.get("title")) == key(album) and key((a.get("artist") or {}).get("name")) == key(artist):
                urls.append(a.get("cover_xl") or a.get("cover_big")); break
    except Exception: log_exc("cover search")
    if not urls:
        try:
            u = "https://itunes.apple.com/search?" + urllib.parse.urlencode({"term": artist + " " + album, "entity": "album", "limit": 15})
            for a in http_json(u).get("results", []):
                if key(a.get("collectionName")) == key(album) and key(a.get("artistName")) == key(artist):
                    urls.append((a.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")); break
        except Exception: log_exc("cover search")
    for u in filter(None, urls):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "MusicApp"}), timeout=10) as r:
                data = r.read(8000000)
            if data[:4] == b"\x89PNG" or data[:2] == b"\xff\xd8": return data
        except Exception: log_exc("cover download")
    return None

def black_frame(lum, n):
    """lum(x, y): brightness of an n x n copy of a picture. The box inside a thick black frame, or None.
    The inner picture must have solid edges, so a dark cover with a small drawing on black is left alone."""
    lit = [[lum(x, y) > 24 for x in range(n)] for y in range(n)]
    xs = [x for x in range(n) if any(lit[y][x] for y in range(n))]
    ys = [y for y in range(n) if any(lit[y])]
    if not xs or not ys: return None
    l, r, t, b = xs[0], xs[-1] + 1, ys[0], ys[-1] + 1
    thick = n * 0.08
    if not ((l >= thick and n - r >= thick) or (t >= thick and n - b >= thick)): return None
    edges = [[lit[t][x] for x in range(l, r)], [lit[b - 1][x] for x in range(l, r)],
             [lit[y][l] for y in range(t, b)], [lit[y][r - 1] for y in range(t, b)]]
    if sum(sum(e) > len(e) * 0.6 for e in edges) < 3: return None
    return l, t, r, b

def pic_info(data, crop=False):
    """(width, height, has a black frame, the picture without it). None when it cannot be read."""
    n = 64
    try:
        try:
            from java import jclass
        except ImportError:          # on a computer
            from PIL import Image
            im = Image.open(io.BytesIO(data)).convert("RGB"); w, h = im.size
            small = im.convert("L").resize((n, n))
            box = black_frame(lambda x, y: small.getpixel((x, y)), n)
            if box and crop:
                out = io.BytesIO()
                im.crop((box[0] * w // n, box[1] * h // n, box[2] * w // n, box[3] * h // n)).save(out, "PNG")
                data = out.getvalue()
            return w, h, bool(box), data
        Factory, Bitmap = jclass("android.graphics.BitmapFactory"), jclass("android.graphics.Bitmap")
        im = Factory.decodeByteArray(data, 0, len(data))
        if im is None: return None
        w, h = im.getWidth(), im.getHeight()
        small = Bitmap.createScaledBitmap(im, n, n, True)
        def lum(x, y):
            c = small.getPixel(x, y)
            return (((c >> 16) & 255) * 30 + ((c >> 8) & 255) * 59 + (c & 255) * 11) // 100
        box = black_frame(lum, n)
        if box and crop:
            l, t = box[0] * w // n, box[1] * h // n
            cut = Bitmap.createBitmap(im, l, t, box[2] * w // n - l, box[3] * h // n - t)
            out = jclass("java.io.ByteArrayOutputStream")()
            cut.compress(jclass("android.graphics.Bitmap$CompressFormat").PNG, 100, out)
            data = bytes(out.toByteArray())
        return w, h, bool(box), data
    except Exception:
        log_exc("picture check"); return None

def framed(data):
    info = pic_info(data) if data else None
    return bool(info and info[2])

def cover_files(artist, album):
    name = re.sub(r'[\\/:*?"<>|]', "", ("%s - %s" % (artist, album)) if artist else album).strip()[:120]
    return [p for p in (os.path.join(covers_dir(), name + e) for e in (".png", ".jpg")) if os.path.isfile(p)]

def _bytes_of(p):
    with open(p, "rb") as h: return h.read()

def album_cover(artist, album, paths, fresh=()):
    """One good picture for an album. A good picture that is already there always wins (on the songs, then in the
    covers folder); one is downloaded only when there is none. A picture with a black frame does not count.
    fresh: just downloaded songs, which take the album's picture."""
    if not album or album.lower() in ("unknown", "singles", "single"): return {"ok": 0}
    paths = [p for p in paths if os.path.isfile(p)]
    art = {p: get_art(p)[0] for p in paths}
    files = cover_files(artist, album)
    data = next((d for p, d in art.items() if d and p not in fresh and not framed(d)), None)
    if not data: data = next((d for d in map(_bytes_of, files) if not framed(d)), None)
    if not data: data = online_cover(artist, album)
    if not data:     # a new song's own picture, when it is a clean square one
        for p in fresh:
            info = pic_info(art[p]) if art.get(p) else None
            if info and not info[2] and abs(info[0] - info[1]) <= info[0] * 0.02: data = art[p]; break
    if not data:     # nothing better anywhere: cut the frame off what there is
        for d in [x for x in art.values() if x] + [_bytes_of(f) for f in files]:
            info = pic_info(d, crop=True)
            if info: data = info[3]; break
    if not data: return {"ok": 0}
    with LOCK:
        try:
            if not files or framed(_bytes_of(files[0])):
                for f in files: os.remove(f)
                name = re.sub(r'[\\/:*?"<>|]', "", ("%s - %s" % (artist, album)) if artist else album).strip()[:120]
                os.makedirs(covers_dir(), exist_ok=True)
                with open(os.path.join(covers_dir(), name + (".png" if data[:4] == b"\x89PNG" else ".jpg")), "wb") as h: h.write(data)
        except Exception: log_exc("cover file")
        for p in paths:
            try:
                if p in fresh or not art[p] or framed(art[p]): set_cover(p, data)
            except Exception: log_exc("album cover")
    return {"ok": 1}

def cover_fix():
    """Repair albums whose picture has a black frame. Albums with good pictures are not touched."""
    with LOCK: songs = scan()
    albums, fixed = {}, 0
    for x in songs:
        al = str(x.get("album") or "").strip()
        if al: albums.setdefault(al, []).append(x)
    for al, L in albums.items():
        try:
            names = [str(x.get("albumartist") or x.get("artist") or "") for x in L]
            artist = max(set(names), key=names.count)
            paths = [x["path"] for x in L]
            if any(framed(get_art(p)[0]) for p in paths) or any(framed(_bytes_of(f)) for f in cover_files(artist, al)):
                fixed += album_cover(artist, al, paths)["ok"]
        except Exception: log_exc("cover repair")
    return {"ok": 1, "fixed": fixed}

def remove_cover(path, whole_album=False):
    """Takes the picture off a song. For a whole album, its picture in the covers folder goes too."""
    ext = path.rsplit(".", 1)[-1].lower()
    if whole_album:
        inf = read_song(path)
        f = cover_file((inf.get("artist") or "").strip(), (inf.get("album") or "").strip())
        if f: os.remove(f)
    if ext == "mp3":
        from mutagen.id3 import ID3, ID3NoHeaderError
        try: t = ID3(path)
        except ID3NoHeaderError: return
        t.delall("APIC"); t.save(path, v2_version=3)
    elif ext in ("m4a", "mp4"):
        from mutagen.mp4 import MP4
        f = MP4(path); f.pop("covr", None); f.save()
    elif ext == "flac":
        from mutagen.flac import FLAC
        f = FLAC(path); f.clear_pictures(); f.save()
    else: raise ValueError("This file type can't hold a photo")

def set_cover(path, data):
    try: dump_cover(path, data)
    except Exception: pass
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

FOLDER_KEYS = ("dest", "playlists", "covers")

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

_FEAT = re.compile(r"\s*[\(\[]?\s*\b(?:ft|feat|featuring)\b\.?\s+(.+?)[\)\]]?\s*$", re.I)
def _split_names(x): return [n.strip() for n in re.split(r",|&|\band\b|\bκαι\b", x) if n.strip()]

_CLM = [None]
def _cl_mod():
    if _CLM[0] is None:
        try: _CLM[0] = _load_cleaner([], None)
        except Exception: log_exc("cleaner module")
    return _CLM[0]

_LAT = str.maketrans(dict(zip("αβγδεζηθικλμνξοπρσςτυφχψω", "a v g d e z i th i k l m n x o p r s s t y f ch ps o".split())))
import unicodedata
def _same_key(x):
    x = "".join(ch for ch in unicodedata.normalize("NFD", str(x).lower()) if not unicodedata.combining(ch))
    return re.sub(r"\W", "", re.sub(r"[\(\[].*?[\)\]]", "", x).translate(_LAT))

def track_find(stem):
    """A name already written as 'Title - Artist' (or reversed): confirm that exact song online, Greek or Latin spelling."""
    parts = [p.strip() for p in stem.split(" - ")]
    if len(parts) != 2 or not all(parts): return None
    for title, rest in (parts, parts[::-1]):
        artists = [a.strip() for a in rest.split(",") if a.strip()]
        for q in (artists[0] + " " + title, title):
            for x in (dz_get("search", {"q": q}) or {}).get("data", []):
                if _same_key(x.get("title", "")) == _same_key(title) and _same_key(x.get("artist", {}).get("name", "")) == _same_key(artists[0]):
                    return {"title": title, "artists": artists, "year": ""}
    return None

def web_resolve(fname):
    """For a file the cleaner could not place: which part of the name is a real artist? Returns {title, artists, year} or None.
    Works with "Artist - Title", "Title - Artist" and names without a dash ("Artist Title", "Title Artist")."""
    stem = os.path.splitext(fname)[0]
    r = track_find(stem)
    if r: return r
    s0 = _cl_mod().clean(stem)[0] if _cl_mod() else stem
    parts = [p.strip() for p in s0.split(" - ") if p.strip()][:4]
    if len(parts) >= 2:
        r = _web_parts(parts)
        if r: return r
    words = (parts[0] if len(parts) == 1 else s0).split()
    for n in (3, 2, 1):                                  # no dash: the artist is the first or the last words
        if len(words) <= n: continue
        for pp in ([" ".join(words[:n]), " ".join(words[n:])], [" ".join(words[:-n]), " ".join(words[-n:])]):
            r = _web_parts(pp, loose=True)
            if r: return r
    return None

def _greek_title(dz, title):
    """The song is written in Greeklish but the artist is Greek: take the Greek spelling from the artist's songs online (never a translation)."""
    if _GR.search(title) or not dz: return title
    key = wkey(title); best, br = None, 0.0
    cands = [x.get("title", "") for x in ((dz_get("artist/%d/top" % dz["id"], {"limit": 100}) or {}).get("data") or [])]
    cands += [x.get("title", "") for x in ((dz_get("search/track", {"q": 'artist:"%s"' % dz["name"], "limit": 100}) or {}).get("data") or [])]
    for c in cands:
        if not _GR.search(c): continue
        r = difflib.SequenceMatcher(None, key, wkey(c)).ratio()
        if r > br: best, br = c, r
    return best if best and br >= 0.78 else title

def _web_parts(parts, loose=False):
    feats, plain = [], []
    for p in parts:
        m = _FEAT.search(p)
        if m: feats += _split_names(m.group(1)); p = p[:m.start()].strip()
        plain.append(p)
    for ai in range(len(plain)):
        a = plain[ai]
        if not a: continue
        dz = dz_find(a)
        ok = bool(dz) and (wkey(dz["name"]) == wkey(a) or (loose and len(a.split()) == 1 and len(a) > 3 and difflib.SequenceMatcher(None, wkey(dz["name"]), wkey(a)).ratio() >= 0.84))
        if not ok: continue
        rest = [plain[j] for j in range(len(plain)) if j != ai and plain[j]]
        if not rest: continue
        title = rest[0]
        for cand in rest:                      # the part that really is a song by this artist wins
            r = dz_get("search/track", {"q": 'artist:"%s" track:"%s"' % (dz["name"], cand.replace('"', "")), "limit": 3}) or {}
            if any(difflib.SequenceMatcher(None, wkey(t.get("title", "")), wkey(cand)).ratio() >= 0.8 for t in (r.get("data") or [])): title = cand; break
        gr_artist = _GR.search(a) or _GR.search(dz["name"])
        if gr_artist: title = _greek_title(dz, title)
        artists = [a if _GR.search(a) else dz["name"]] + [f for f in feats if wkey(f) != wkey(a)]
        year = ""
        try:
            q = it_get("search", {"term": "%s %s" % (a, title), "entity": "song", "limit": 6, "country": "GR"}) or {}
            for t in q.get("results", []):
                if wkey(t.get("trackName", "")) == wkey(title) and wkey(t.get("artistName", "")).startswith(wkey(a)[:4]): year = _y4(t.get("releaseDate")); break
        except Exception: pass
        return {"title": title, "artists": artists, "year": year}
    return None

def web_rescue(items, rev, review):
    todo = [r for r in rev if r.get("path") and ("no artist" in r["why"] or "featured artist" in r["why"])]
    if not todo: return items, rev, review
    deadline = time.time() + 30
    def one(r):
        if time.time() > deadline: return None
        try: return web_resolve(r["file"])
        except Exception: return None
    with cf.ThreadPoolExecutor(6) as ex: res = list(ex.map(one, todo))
    for r, w in zip(todo, res):
        if not w: continue
        ext = os.path.splitext(r["file"])[1]
        name = re.sub(r'[\\/:*?"<>|]', "", "%s - %s" % (title_fix(w["title"]), ", ".join(w["artists"]))).strip()
        it = {"old": r["file"], "new": name + ext, "title": name, "artist": w["artists"][0], "album": "", "genre": "", "year": w["year"], "track": "", "len": "", "format": ext[1:].upper(), "size": "", "src": r["path"], "web": 1}
        if not CFG.get("auto_date", 1): it["year"] = ""
        try:
            inf = read_song(r["path"]); it.update(album=inf["album"], genre=inf["genre"], track=inf["track"], len=inf["len"], size=inf["size"])
            if not w["year"]: it["year"] = inf["year"]
        except Exception: pass
        items.append(it); rev.remove(r); review -= 1
    return items, rev, review

# ---- long jobs: keep the app running in the background and tell you when it is done (only if you are not in the app)
JOBN = [0]; JOB_LOCK = threading.Lock()

def job_begin(label):
    with JOB_LOCK: JOBN[0] += 1
    try:
        if BRIDGE is not None: BRIDGE.jobStart(label)
    except Exception: log_exc("job start")

def job_end(title="", text=""):
    with JOB_LOCK:
        JOBN[0] = max(0, JOBN[0] - 1); last = JOBN[0] == 0
    try:
        if BRIDGE is not None and last: BRIDGE.jobEnd(title or "", text or "")
    except Exception: log_exc("job end")

def plan(web=False):
    """Step 1: everything the app can understand by itself (no internet), so the list is there at once."""
    WEB.update(fails=0, net=bool(web and CFG.get("web", 1)), down=False, until=time.time() + 40, last=0.0, off=not web)
    try: return _plan(web)
    finally:
        WEB["net"] = False; WEB["off"] = False; web_save()

WJ = {"id": 0, "running": False, "done": 0, "total": 0, "found": [], "cancel": False}

def web_todo(rev): return [r for r in rev if r.get("path") and ("no artist" in r["why"] or "featured artist" in r["why"])]

def web_job_start(rev):
    """Step 2: the songs it could not place are searched for online in the background; each find is reported as it happens."""
    todo = web_todo(rev)
    if not todo or not CFG.get("web", 1): return {"total": 0, "id": WJ["id"]}
    WJ["cancel"] = True; time.sleep(0.05)
    WJ.update(id=WJ["id"] + 1, running=True, done=0, total=len(todo), found=[], cancel=False)
    threading.Thread(target=_web_job, args=(WJ["id"], todo), daemon=True, name="web-job").start()
    return {"total": len(todo), "id": WJ["id"]}

def _web_item(r, w):
    ext = os.path.splitext(r["file"])[1]
    name = re.sub(r'[\\/:*?"<>|]', "", "%s - %s" % (title_fix(w["title"]), ", ".join(w["artists"]))).strip()
    it = {"old": r["file"], "new": name + ext, "title": name, "artist": w["artists"][0], "album": "", "genre": "", "year": w["year"], "track": "", "len": "", "format": ext[1:].upper(), "size": "", "src": r["path"], "web": 1}
    if not CFG.get("auto_date", 1): it["year"] = ""
    try:
        inf = read_song(r["path"]); it.update(album=inf["album"], genre=inf["genre"], track=inf["track"], len=inf["len"], size=inf["size"])
        if not w["year"]: it["year"] = inf["year"]
    except Exception: pass
    return it

def _web_job(jid, todo):
    job_begin("Searching online for song names")
    found = 0
    try:
        WEB.update(fails=0, net=True, down=False, until=time.time() + min(900, 30 + 12 * len(todo)), last=0.0)   # a hard time limit: it can never loop forever
        def one(r):
            if WJ["cancel"] or WJ["id"] != jid or time.time() > WEB["until"]: return r, None
            TL.dl = time.time() + PER_SONG
            try: return r, web_resolve(r["file"])
            except Exception: return r, None
            finally: TL.dl = 0
        ex = cf.ThreadPoolExecutor(4)
        try:
            for f in cf.as_completed([ex.submit(one, r) for r in todo], timeout=max(30, WEB["until"] - time.time())):
                r, w = f.result()
                if WJ["id"] != jid: continue
                WJ["done"] += 1
                if w:
                    try: WJ["found"].append(_web_item(r, w)); found += 1
                    except Exception: log_exc("web item")
        except cf.TimeoutError: log("online search: stopped waiting (time limit)")
        finally:
            try: ex.shutdown(wait=False, cancel_futures=True)
            except TypeError: ex.shutdown(wait=False)
            if WJ["id"] == jid: WJ["done"] = WJ["total"]
    except Exception: log_exc("web job")
    finally:
        WEB["net"] = False
        try: web_save()
        except Exception: pass
        if WJ["id"] == jid: WJ["running"] = False
        cancelled = WJ["cancel"] or WJ["id"] != jid
        job_end("" if cancelled else "Online search finished", "%d of %d songs found online. Tap to look at them." % (found, len(todo)))

def web_job_status(since):
    return {"id": WJ["id"], "running": WJ["running"], "done": WJ["done"], "total": WJ["total"], "found": WJ["found"][since:], "n": len(WJ["found"])}

def web_job_cancel():
    WJ["cancel"] = True; return {"ok": 1}

def _plan(web=False):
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
    done_ = [x for x in rev if x["path"] and song_state(x["path"]) == "1"]
    rev = [x for x in rev if x not in done_]; review -= len(done_)
    if web and CFG.get("web", 1) and rev:
        try: items, rev, review = web_rescue(items, rev, review)
        except Exception: log_exc("web rescue")
    return {"items": items, "review": review, "rev": rev, "todo": len(web_todo(rev)) if CFG.get("web", 1) else 0}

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

def pl_put(l):
    ensure_dirs(); d = pl_dir(); os.makedirs(d, exist_ok=True)
    old = l.get("file")
    fn = old if old and os.path.splitext(old)[0] == l["name"] else pl_fname(l["name"])
    path = os.path.join(d, fn)
    with open(path, "w", encoding="utf-8", newline="\n") as f: f.write(m3u_text(l["songs"]))
    if old and old != fn:
        try: os.remove(os.path.join(d, old))
        except Exception: pass
    l["file"], l["mt"], l["dirty"] = fn, os.path.getmtime(path), False

def pl_store():
    ensure_dirs()
    for l in PL["lists"]:
        if l.get("dirty") or not l.get("file"):
            try: pl_put(l)
            except Exception: log_exc("playlist write")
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
        if b.get("photo") is not None:
            if b["photo"]: l["photo"] = str(b["photo"])
            else: l.pop("photo", None)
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
        pl_put(l)
        pl_store()
        return {"ok": 1, "file": l.get("file")}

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

def _asset_bytes(rel):
    """One file from the APK's assets folder (None when it is not there)."""
    try:
        from java import jarray, jbyte
        from java.io import ByteArrayOutputStream
        st = CTX.getAssets().open(rel)
        out = ByteArrayOutputStream(); buf = jarray(jbyte)(8192)
        while True:
            n = st.read(buf)
            if n < 0: break
            out.write(buf, 0, n)
        st.close()
        return bytes(out.toByteArray())
    except Exception:
        return None

def _asset_list(folder):
    """The file names inside one folder of the APK's assets."""
    try:
        return sorted(str(x) for x in CTX.getAssets().list(folder))
    except Exception:
        return []

# the places where the app uses a font: id, folder (MusicApp/app/fonts/<folder>), name shown in the app
FONT_CATS = [("header", "header-font", "Header Font"), ("accent", "accent-font", "Accent Font"),
             ("album", "album-font", "Album Font"), ("song", "song-title-font", "Song Title Font"),
             ("artist", "artist-font", "Artist Font"), ("settings", "settings-font", "Settings Font"),
             ("quick", "quick-options-font", "Quick Options Font")]
FONT_TYPES = {"ttf": "font/ttf", "otf": "font/otf", "woff2": "font/woff2", "woff": "font/woff"}

def font_file(folder):
    """The font file inside one fonts folder (the first one, any name), or None when the folder has none."""
    for name in _asset_list(folder):
        if name.rsplit(".", 1)[-1].lower() in FONT_TYPES:
            return name
    return None

def read_font(folder):
    if folder not in [c[1] for c in FONT_CATS]: return None, None
    name = font_file(folder)
    if not name: return None, None
    data = _asset_bytes(folder + "/" + name)
    return (data, FONT_TYPES[name.rsplit(".", 1)[-1].lower()]) if data is not None else (None, None)

def read_asset(rel):
    """Files of the theme folder (app/src/main/assets/theme/...) read straight from the APK."""
    rel = (rel or "").strip("/")
    if ".." in rel or not re.fullmatch(r"[A-Za-z0-9_./-]+", rel) or not rel.startswith("theme/"): return None
    return _asset_bytes(rel)

ICON_TYPES = (("svg", "image/svg+xml"), ("png", "image/png"), ("webp", "image/webp"))
_ICON_INDEX = None

def _norm_icon(n):
    """Capitals, - _ and spaces do not matter: Add_to_artist = add-to-artist = AddToArtist."""
    return re.sub(r"[^a-z0-9]", "", str(n).lower())

# when the file for the first name is not in the icons folder, the app uses the older icon named here
ICON_FALLBACK = {"addtoartist": "add-playlist", "albumview1": "view-list-as-albums", "albumview2": "view-list-as-albums", "addalbum": "view-list-as-albums",
                 "createplaylist": "plus", "importplaylist": "folder", "exportplaylist": "folder", "mergeartists": "add-artist",
                 "missingartist": "search", "updatealbums": "download",
                 "addnewartist": "add-artist", "addsongstoartist": "Add_to_artist", "autoupdatedate": "refresh", "deleteduplicates": "minus", "trash": "minus"}

def _icon_index():
    """Every icon file in MusicApp/app/icons, found by its simplified name (read once)."""
    global _ICON_INDEX
    if _ICON_INDEX is None:
        idx = {}
        for f in _asset_list(""):
            base, _, ext = f.rpartition(".")
            if base and ext.lower() in ("svg", "png", "webp"): idx.setdefault(_norm_icon(base), []).append(f)
        _ICON_INDEX = idx
    return _ICON_INDEX

def read_icon(name):
    """An icon from MusicApp/app/icons (packed into the APK). The name is matched loosely (capitals, - and _ do not matter).
    If several files match (rename.svg and Rename.svg): the one with a capital letter wins (your own icons), then .svg before .png before .webp."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name or ""): return None, None
    idx = _icon_index()
    for n in (name, ICON_FALLBACK.get(_norm_icon(name))):
        files = idx.get(_norm_icon(n)) if n else None
        if not files: continue
        rank = {e: k for k, (e, _) in enumerate(ICON_TYPES)}
        best = sorted(files, key=lambda f: (not any(c.isupper() for c in f), rank.get(f.rsplit(".", 1)[-1].lower(), 9), f))[0]
        data = _asset_bytes(best)
        if data is not None:
            ext = best.rsplit(".", 1)[-1].lower()
            return data, dict(ICON_TYPES)[ext]
    return None, None

# ---------------------------------------------------------------- app updates (from the GitHub repository)
# The GitHub workflow publishes every build as the release "latest": MusicApp.apk, plus the lines "versionCode: N"
# and "versionName: X" in the release notes. The app compares N with its own version code and offers the update.
UPD_API = "https://api.github.com"
UPD_REPO = "Doukas2/MusicApp"          # used when the repository is not changed in Advanced settings
UPD_DIR = None                         # where the download goes (None = the app's cache folder)
UPD_ALLOW_HTTP = False                 # only the tests switch this on
UPD = {"state": "idle", "done": 0, "total": 0, "path": "", "error": ""}
UPD_LOCK = threading.Lock()

def _default_repo():
    """The repository this build came from. The GitHub workflow writes its name into the app (update-repo.txt),
    so nobody has to type it; UPD_REPO above is only the fallback."""
    try:
        data = _asset_bytes("update-repo.txt")
        r = data.decode("utf-8").strip() if data else ""
        if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", r): return r
    except Exception:
        pass
    return UPD_REPO

def _app_version():
    """(version code, version name) of the installed app; (0, "") outside Android."""
    try:
        info = CTX.getPackageManager().getPackageInfo(CTX.getPackageName(), 0)
        try: code = int(info.getLongVersionCode())
        except Exception: code = int(info.versionCode)
        return code, str(info.versionName or "")
    except Exception:
        return 0, ""

class _GitHubRedirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects, but only to https, and never hands the access token on to another host
    (the file itself comes from a signed link on a different GitHub server)."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not UPD_ALLOW_HTTP and not newurl.lower().startswith("https://"):
            raise urllib.error.URLError("redirect to a non-https address refused")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.remove_header("Authorization")
        return new

def _gh_open(url, token, accept, timeout=10):
    h = {"Accept": accept, "User-Agent": "Re-tag-updater", "X-GitHub-Api-Version": "2022-11-28"}
    if token: h["Authorization"] = "Bearer " + token
    return urllib.request.build_opener(_GitHubRedirect).open(urllib.request.Request(url, headers=h), timeout=timeout)

def _upd_args(b):
    repo = str(b.get("repo") or _default_repo()).strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo): return None, None, {"error": "The repository must look like owner/name"}
    return repo, "", None

def _gh_release(repo, token):
    """The release called "latest": (release, None) or (None, error text)."""
    try:
        try:
            with _gh_open(UPD_API + "/repos/" + repo + "/releases/tags/latest", token, "application/vnd.github+json") as r:
                return json.loads(r.read().decode("utf-8", "replace")), None
        except urllib.error.HTTPError as e0:
            if token and e0.code == 401:   # an old / wrong token: a PUBLIC repository needs none, so try again without it
                with _gh_open(UPD_API + "/repos/" + repo + "/releases/tags/latest", "", "application/vnd.github+json") as r:
                    return json.loads(r.read().decode("utf-8", "replace")), None
            raise
    except urllib.error.HTTPError as e:
        if e.code == 404: return None, "Nothing found at github.com/" + repo + ""
        if e.code in (401, 403):
            if e.headers.get("X-RateLimit-Remaining") == "0": return None, "GitHub is limiting requests right now. Try again in a while."
            return None, "GitHub did not accept the access token (error " + str(e.code) + ")."
        return None, "GitHub error " + str(e.code)
    except Exception:
        return None, "No internet connection."

def update_check(b):
    repo, token, err = _upd_args(b)
    if err: return err
    code, name = _app_version()
    rel, err = _gh_release(repo, token)
    if err: return {"error": err, "current": code, "currentName": name, "offline": err.startswith("No internet")}
    body = rel.get("body") or ""
    m = re.search(r"versionCode:\s*(\d+)", body); n = re.search(r"versionName:\s*(\S+)", body)
    asset = next((a for a in rel.get("assets") or [] if str(a.get("name", "")).lower().endswith(".apk")), None)
    if not asset: return {"error": "The latest release has no APK file.", "current": code, "currentName": name}
    latest = int(m.group(1)) if m else 0
    return {"current": code, "currentName": name, "latest": latest, "latestName": n.group(1) if n else "", "known": bool(m),
            "available": bool(m) and code > 0 and latest > code, "size": int(asset.get("size") or 0), "published": rel.get("published_at") or ""}

def _upd_folder():
    d = UPD_DIR or (str(CTX.getCacheDir().getAbsolutePath()) + "/update")
    os.makedirs(d, exist_ok=True); return d

def _upd_thread(repo, token):
    try:
        rel, err = _gh_release(repo, token)
        if err: raise RuntimeError(err)
        asset = next((a for a in rel.get("assets") or [] if str(a.get("name", "")).lower().endswith(".apk")), None)
        if not asset: raise RuntimeError("The latest release has no APK file.")
        folder = _upd_folder()
        for f in os.listdir(folder):
            try: os.remove(os.path.join(folder, f))
            except Exception: pass
        want = int(asset.get("size") or 0); dest = os.path.join(folder, "Re-tag-update.apk"); part = dest + ".part"
        import hashlib; h = hashlib.sha256()
        with _gh_open(asset["url"], token, "application/octet-stream", timeout=60) as r, open(part, "wb") as out:
            total = int(r.headers.get("Content-Length") or want or 0)
            with UPD_LOCK: UPD["total"] = total
            while True:
                chunk = r.read(65536)
                if not chunk: break
                out.write(chunk); h.update(chunk)
                with UPD_LOCK: UPD["done"] += len(chunk)
        size = os.path.getsize(part)
        if want and size != want: raise RuntimeError("The download was cut short. Try again.")
        digest = str(asset.get("digest") or "")
        if digest.startswith("sha256:") and digest[7:].lower() != h.hexdigest(): raise RuntimeError("The downloaded file does not match GitHub's checksum.")
        if not zipfile.is_zipfile(part): raise RuntimeError("The downloaded file is not an app.")
        os.replace(part, dest)
        with UPD_LOCK: UPD.update(state="done", path=dest)
    except Exception as e:
        log("Update download failed: " + repr(e))
        with UPD_LOCK: UPD.update(state="error", error=str(e) if isinstance(e, RuntimeError) else "The download failed. Check the internet connection.")

def update_route(path, b):
    if path == "/api/update_check": return update_check(b)
    if path == "/api/update_download":
        repo, token, err = _upd_args(b)
        if err: return err
        with UPD_LOCK:
            if UPD["state"] == "downloading": return {"started": False}
            UPD.update(state="downloading", done=0, total=0, path="", error="")
        threading.Thread(target=_upd_thread, args=(repo, token), daemon=True).start()
        return {"started": True}
    code, name = _app_version()
    with UPD_LOCK: return dict(UPD, version=code, versionName=name, repo=_default_repo())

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
        if self.path.startswith("/fonts/"):
            data, mime = read_font(self.path.split("?")[0][len("/fonts/"):])
            if data is None: return self.send({}, 404)
            self.send_response(200); self.send_header("Content-Type", mime); self.send_header("Cache-Control", "max-age=300")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
        if self.path.split("?")[0] == "/api/fonts":
            return self.send({"fonts": [{"id": c[0], "folder": c[1], "label": c[2], "file": font_file(c[1])} for c in FONT_CATS]})
        if self.path.startswith("/icons/"):
            data, mime = read_icon(urllib.parse.unquote(self.path.split("?")[0][len("/icons/"):]))
            if data is None: return self.send({}, 404)
            self.send_response(200); self.send_header("Content-Type", mime); self.send_header("Cache-Control", "max-age=30")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
        if self.path.startswith("/theme/"):
            rel = urllib.parse.unquote(self.path.split("?")[0].lstrip("/"))
            data = read_asset(rel)
            if data is None: return self.send({}, 404)
            ext = rel.rsplit(".", 1)[-1].lower()
            ct = {"css": "text/css", "js": "application/javascript", "svg": "image/svg+xml", "png": "image/png", "webp": "image/webp", "jpg": "image/jpeg", "json": "application/json", "webm": "video/webm", "mp4": "video/mp4", "gif": "image/gif"}.get(ext, "application/octet-stream")
            self.send_response(200); self.send_header("Content-Type", ct); self.send_header("Cache-Control", "max-age=30")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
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
        if self.path in ("/api/review_list", "/api/review_lookup"):   # never waits behind background work
            try: return self.send(review_list(body.get("all")) if self.path == "/api/review_list" else review_lookup(body["path"]))
            except Exception as e: log_exc("review"); return self.send({"error": str(e)})
        if self.path == "/api/rename_stop": STOP.append(1); return self.send({"ok": 1})
        if self.path == "/api/rename_progress": return self.send({"done": list(PROG)})   # not behind the main lock: read while renaming
        if self.path == "/api/log":
            log("Screen error: " + str(body.get("msg", ""))[:4000]); return self.send({"ok": 1})
        if self.path in ("/api/update_check", "/api/update_download", "/api/update_status"):   # app updates from GitHub: separate from the main lock
            try: self.send(update_route(self.path, body))
            except Exception as e: self.send(err_obj(e, self.path))
            return
        ensure_dirs()
        if self.path in ("/api/discog", "/api/discog_cached", "/api/watch", "/api/album_cover", "/api/cover_fix"):  # web work and file watching: separate from the main lock
            try:
                if self.path == "/api/watch":
                    with LOCK: self.send(watch(body.get("items") or []))
                elif self.path == "/api/cover_fix": self.send(cover_fix())
                elif self.path == "/api/album_cover": self.send(album_cover(body.get("artist", ""), body.get("album", ""), body.get("paths", []), set(body.get("fresh", []))))
                else: self.send(discog(body.get("artist", ""), self.path == "/api/discog_cached", bool(body.get("fast"))))
            except Exception as e: self.send(err_obj(e, self.path))
            return
        if self.path.startswith("/api/pl_"):  # playlists have their own lock so a running sync never blocks the rest of the app
            try: self.send(pl_route(self.path, body))
            except Exception as e: self.send(err_obj(e, self.path))
            return
        undoable = self.path in ("/api/rename_apply", "/api/review_answer", "/api/review_skip", "/api/mark", "/api/tags_bulk", "/api/unmark_songs", "/api/name_fix", "/api/set_renamed")
        with LOCK, undo_record(body.get("_undo") if undoable else None):
            try:
                if self.path == "/api/tags": write_tags(body["path"], body["tags"]); self.send({"ok": 1})
                elif self.path == "/api/date_mark": self.send({"ok": date_mark(body.get("paths", []))})
                elif self.path == "/api/album_find": self.send(album_find(body.get("artist", ""), body.get("album", "")))
                elif self.path == "/api/sg": self.send(sg_off(body.get("add", [])))
                elif self.path == "/api/job":
                    if not body.get("on"): job_end("Task finished", "Tap to open the app and check the result.")
                    elif body.get("first"): job_begin(body.get("label", "Working"))
                    elif BRIDGE is not None: BRIDGE.jobStart(body.get("label", "Working"))
                    self.send({"ok": 1})
                elif self.path == "/api/name_check": self.send(name_check())
                elif self.path == "/api/name_fix": self.send(name_fix(body.get("paths", [])))
                elif self.path == "/api/links": self.send(links(body.get("title"), body.get("track")))
                elif self.path == "/api/tags_bulk":
                    self.send(save_tags(body["items"]))
                elif self.path == "/api/settings":
                    for k in ("types", "folders", "active", "lastfm", "sp_id", "sp_secret", "auto_date", "auto_album"):
                        if k in body: CFG[k] = body[k]
                    if CFG["active"]: CFG["scan"] = CFG["active"][0]
                    save_cfg(); _cl.clear(); self.send({"ok": 1})
                elif self.path == "/api/pick": self.send(pick(body["which"]))
                elif self.path == "/api/pick_path":
                    uri = bridge_pick_uri(); p = uri_to_path(uri) if uri else None
                    self.send({"path": p} if p else {"error": "No folder chosen"})
                elif self.path == "/api/setup": self.send(finish_setup(body.get("move"), body.get("path", ""), body.get("name", "")))
                elif self.path == "/api/mark": mark(body["path"], body.get("state", "1")); _cl.clear(); self.send({"ok": 1})
                elif self.path == "/api/rename_plan": self.send(plan(bool(body.get("web", False))))
                elif self.path == "/api/rename_web": self.send(web_job_start(body.get("rev", [])))
                elif self.path == "/api/rename_web_status": self.send(web_job_status(int(body.get("since", 0))))
                elif self.path == "/api/rename_web_cancel": self.send(web_job_cancel())
                elif self.path == "/api/review_list": self.send(review_list(body.get("all")))
                elif self.path == "/api/review_answer": self.send(review_answer(body["file"], body["ans"], body.get("dir", "now"), body.get("text", ""), body.get("path", "")))
                elif self.path == "/api/review_skip": self.send(review_skip(body.get("paths", [])))
                elif self.path == "/api/review_retry": self.send(review_retry(body.get("paths", [])))
                elif self.path == "/api/review_done": self.send(review_done())
                elif self.path == "/api/undo_apply": self.send(undo_apply())
                elif self.path == "/api/rename_apply":
                    job_begin("Renaming your songs"); res = {}; APPLY.update(running=True, res=None, seen=False); TL.nonet = True; del PROG[:]; STOP.clear()
                    try: res = apply_edits(body.get("edits", []), set(body.get("skips", [])), body.get("rechecks", []), body.get("moves", []), body.get("only"))
                    finally:
                        TL.nonet = False
                        try: job_end("Renaming finished", "%d renamed, %d failed" % (res.get("ok", 0) or 0, res.get("failed", 0) or 0))
                        except Exception: job_end()
                        APPLY.update(running=False, res=res, seen=False)      # kept, so a result that arrives while the app is in the background is not lost
                    self.send(res)
                elif self.path == "/api/rename_retry": self.send(rename_retry(body.get("paths", [])))
                elif self.path == "/api/rename_last": self.send({"running": APPLY["running"], "res": None if APPLY["seen"] else APPLY["res"]})
                elif self.path == "/api/rename_last_clear": APPLY["seen"] = True; self.send({"ok": 1})
                elif self.path == "/api/oldcover": keep_old_cover(body["path"]); self.send({"ok": 1})
                elif self.path == "/api/tag": self.send({"ok": set_tag(body.get("paths", []), body.get("tag"), body.get("on"))})
                elif self.path == "/api/nocover":
                    from concurrent.futures import ThreadPoolExecutor
                    ps = body.get("paths", [])
                    with ThreadPoolExecutor(6) as ex: has = list(ex.map(has_cover, ps))
                    self.send({"paths": [p for p, h in zip(ps, has) if not h]})
                elif self.path == "/api/cover":
                    if body.get("url"):
                        if not str(body["url"]).startswith(("https://", "http://")): raise ValueError("Not a web picture")
                        pic = PICS.get(body["url"])
                        if pic is None:
                            with urllib.request.urlopen(body["url"], timeout=20) as r: pic = r.read()
                            if len(PICS) >= 40: PICS.clear()
                            PICS[body["url"]] = pic
                        set_cover(body["path"], pic)
                    elif body["data"]: set_cover(body["path"], base64.b64decode(body["data"]))
                    else: remove_cover(body["path"], body.get("album"))
                    self.send({"ok": 1})
                elif self.path == "/api/unmark_renamed": self.send(unmark_renamed())
                elif self.path == "/api/trash_list": self.send(trash_list())
                elif self.path == "/api/trash_recover": self.send(trash_recover(body.get("names", [])))
                elif self.path == "/api/trash_delete": self.send(trash_delete(body.get("names", [])))
                elif self.path == "/api/dup_find": self.send(dup_find(body.get("only")))
                elif self.path == "/api/dup_start": self.send(dup_start(body.get("only")))
                elif self.path == "/api/dup_status": self.send({"id": DUPJ["id"], "running": DUPJ["running"], "res": DUPJ["res"] if not DUPJ["running"] else None})
                elif self.path == "/api/dup_cancel":
                    if DUPJ["running"] and body.get("id") in (None, DUPJ["id"]): _DUPSTOP[0] = True
                    self.send({"ok": 1})
                elif self.path == "/api/dup_merge": self.send(dup_merge(body.get("groups", [])))
                elif self.path == "/api/set_renamed":
                    state = "1" if body.get("yes") else ""; n = 0
                    for p_ in body.get("paths", []):
                        try:
                            if os.path.exists(p_) and (song_state(p_) == "1") != bool(state): mark(p_, state)
                            if os.path.exists(p_) and (song_state(p_) == "1") == bool(state): n += 1
                        except Exception: log_exc("renamed tag")
                    _cl.clear(); self.send({"ok": n})
                elif self.path == "/api/mark_review":
                    n = 0
                    for p_ in body.get("paths", []):
                        try:
                            if os.path.exists(p_) and song_state(p_) != "1": mark(p_, "review"); n += 1
                        except Exception: log_exc("mark review")
                    self.send({"ok": n})
                elif self.path == "/api/unmark_songs":
                    n = 0
                    for p_ in body.get("paths", []):
                        try:
                            if os.path.exists(p_) and song_state(p_) != "1": mark(p_, ""); n += 1
                        except Exception: log_exc("unmark")
                    try: _cl.clear()
                    except Exception: pass
                    self.send({"ok": n})
                elif self.path == "/api/setdir":
                    r = set_dir(body["which"], body["path"], body.get("move")); self.send(r if isinstance(r, dict) else {"ok": 1})
                else: self.send({}, 404)
            except Exception as e: self.send(err_obj(e, self.path))

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><link rel="icon" href="/icon.svg"><meta name="theme-color" content="#151a23"><link rel="stylesheet" href="/theme/theme.css"><script src="/theme/presets.js"></script><script src="/theme/animations.js"></script><script src="/theme/fonts.js"></script><script src="/theme/updater.js"></script><title>Re-tag</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;background:var(--background)}
.ph{position:relative;container-type:inline-size;width:100%;height:100dvh;background:var(--background);overflow:hidden;color:var(--text);font-family:Roboto,"Segoe UI",system-ui,sans-serif;display:flex;flex-direction:column}
.ph button{background:none;border:none;color:inherit;font:inherit;cursor:pointer}
.hw{overflow:hidden;max-height:130px;transition:max-height .25s,opacity .2s;flex:none}.hw.h{max-height:0;opacity:0}
.tabs{display:flex;gap:26px;white-space:nowrap;padding:16px 18px 6px;flex:none;align-items:baseline;overflow-x:auto;scrollbar-width:none;touch-action:pan-x}.tabs::-webkit-scrollbar{display:none}
.tabs span{font-size:26px;font-weight:500;color:var(--tabs);cursor:pointer;flex:none;display:inline-block;transform-origin:50% 100%;will-change:transform}.tabs span:first-child{margin-left:auto}.tabs span:last-child{margin-right:auto}.tabs .on{color:var(--active)}.tabs.sm{gap:22px}.tabs.sm span{font-size:21px}
/* one font for a song in every list and in the preview, so a title with Greek and English letters is drawn by a single font */
html .r[data-i] .t,html .tk .t,html .pn .v{font-family:var(--font-song)!important}html .r[data-i] .s{font-family:var(--font-artist)!important}
.dck{width:24px;height:24px;border-radius:50%;border:2px solid var(--muted);flex:none;display:flex;align-items:center;justify-content:center;box-sizing:border-box;cursor:pointer}.dck.on{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.gh{padding:0 8px 8px}.gh b{display:block;font-size:16px;font-weight:600}.gh span{display:block;font-size:13px;color:var(--muted);line-height:1.4;margin-top:2px}
.dg{background:var(--tile);border-radius:18px;padding:8px 6px 10px;margin:0 0 16px}.dg .dso{opacity:.85;padding-top:6px;padding-bottom:6px}.dg .dso .art{transform:scale(.8)}
.v.inh{color:var(--muted);font-style:italic}.dmn{float:right;width:20px;height:20px;border-radius:50%;background:#ff5c5c;color:var(--background);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;margin-left:8px}
.sr{display:flex;align-items:center;gap:8px;background:var(--search);border-radius:24px;padding:0 16px;margin:6px auto 0;width:min(88%,330px);flex:none;color:var(--search-text)}
.sr input{flex:1;background:none;border:none;outline:none;color:var(--text);font-size:14px;padding:10px 0;min-width:0}.sr input::placeholder{color:var(--search-text)}
.srt{display:flex;align-items:center;gap:8px;padding:8px 18px;font-size:13px;color:var(--muted);flex:none}
.srt button{display:flex;align-items:center;gap:4px;background:var(--card);border-radius:12px;padding:2px 10px;font-size:13px;line-height:18px;color:var(--muted)}
.ls,.pl,.pn{overflow-y:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch}
.ls{flex:1;min-height:0;padding:8px 18px 160px 10px;user-select:none}
.r{display:flex;gap:12px;align-items:center;padding:8px 6px;border-radius:12px;cursor:pointer;user-select:none}
.ls>.r:not(.dv):not(.sel),.ls>.ab2>.r:not(.sel){border:0;outline:0;box-shadow:none;-webkit-tap-highlight-color:transparent}.ls>.r:focus,.ls>.r:focus-visible,.ls>.r:active{outline:0;box-shadow:none}
.r.sel,.tk.sel{background:var(--highlight);border-radius:12px}
.mf{background:var(--highlight);border-radius:14px}.mf+.mf{border-top-left-radius:0;border-top-right-radius:0}.mf:has(+.mf){border-bottom-left-radius:0;border-bottom-right-radius:0}.mr{outline:1.5px solid var(--accent);outline-offset:-2px;border-radius:14px}
.dr{display:flex;align-items:center;gap:12px;padding:8px 6px}.r.dv{background:rgba(255,184,77,.26);outline:1.5px solid #ffb84d;border-radius:12px}
.sug{background:var(--card);border-radius:12px;max-height:220px;overflow-y:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;touch-action:pan-y;margin:6px 0 2px}.sug div{padding:11px 14px;font-size:15px;border-bottom:.5px solid var(--border)}.sug div:last-child{border-bottom:0}
.art{position:relative;width:44px;height:44px;border-radius:10px;background:var(--tile);display:flex;align-items:center;justify-content:center;color:var(--icons);flex:none;overflow:hidden}
.art img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.art.on:after{content:"";position:absolute;inset:0;border-radius:inherit;background:var(--highlight-strong)}
.tk2{position:absolute;color:#fff;z-index:1;display:flex}
.art.big{width:64px;height:64px;border-radius:14px}
.t{font-size:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.s{font-size:13px;color:var(--muted)}
.wsb,#snk{font-family:Roboto,"Segoe UI",system-ui,sans-serif}.wsb{color:var(--text,#fff);position:fixed;left:14px;right:14px;bottom:calc(92px + env(safe-area-inset-bottom));z-index:30;background:var(--card,#262b40);border:1px solid var(--border,#3a3f55);border-radius:14px;padding:11px 14px 12px;box-shadow:0 6px 24px rgba(0,0,0,.35);display:none}
.wsb .wt{display:flex;justify-content:space-between;font-size:13px;gap:10px}.wsb .wt span:last-child{color:var(--muted)}
.wsb .wl{height:6px;background:var(--border,#3a3f55);border-radius:3px;margin-top:8px;overflow:hidden}.wsb .wl i{display:block;height:100%;width:0;background:var(--accent);border-radius:3px;transition:width .7s ease-out}
.fab{position:fixed;right:16px;bottom:calc(16px + env(safe-area-inset-bottom));z-index:3;cursor:pointer}
.mn{position:fixed;max-height:68dvh;overflow-y:auto;right:16px;bottom:84px;background:var(--menu);border-radius:12px;padding:6px;z-index:7;display:none}
.mi{display:flex;gap:10px;align-items:center;padding:10px 14px;font-size:15px;cursor:pointer;white-space:nowrap}
.pg{position:absolute;inset:0;background:var(--background);z-index:4;display:none;flex-direction:column}
.hd{display:flex;align-items:center;gap:14px;padding:16px 16px 8px;flex:none}.bk{cursor:pointer;display:flex;padding:4px}.pt{font-size:24px;font-weight:500}
.pl{flex:1;min-height:0;padding-bottom:30px}
.ab{display:flex;gap:16px;align-items:center;padding:12px 16px}
.tk{display:flex;align-items:center;gap:6px;padding:12px 16px 12px 6px;border-radius:12px;cursor:pointer}
.nm{width:56px;text-align:center;font-size:17px;flex:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.wrap{white-space:normal!important;overflow:visible!important;text-overflow:clip!important;word-break:break-word}.du{font-size:13px;color:var(--muted)}
.cv{position:relative;width:150px;height:150px;border-radius:18px;background:var(--tile);margin:8px auto 14px;display:flex;align-items:center;justify-content:center;color:var(--icons);overflow:hidden}
.cv img,.pa img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.an{text-align:center;font-size:22px;padding:0 16px}.aa{text-align:center;font-size:15px;color:var(--text2);margin-top:6px}
.pn{position:fixed;top:0;right:0;bottom:0;width:54%;background:var(--panel);border-left:.5px solid var(--border);padding:0 14px 14px;z-index:6;display:none}
.pa{position:relative;width:calc(100% + 28px);aspect-ratio:1;border-radius:0 0 14px 14px;margin:0 -14px 12px;background:var(--tile);display:flex;align-items:center;justify-content:center;color:var(--icons);cursor:pointer;overflow:hidden}
.k{font-size:11px;color:var(--muted);margin-top:12px}
.v{outline:none;caret-color:var(--accent);font-size:15px;min-height:20px;word-break:break-word}
.v.hl{background:var(--highlight-soft);border-radius:8px;padding:6px}
.tl{font-size:17px;font-weight:500}
.v:empty:before{content:"-";color:var(--muted)}
.bar,.rb,.xb,.wsb{translate:0 var(--kb,0px)}
.bar{position:fixed;right:0;bottom:0;width:54%;display:none;gap:10px;padding:10px 12px;background:var(--panel);border-top:.5px solid var(--border);border-left:.5px solid var(--border);z-index:8}
.rb,.xb{position:fixed;left:0;right:0;bottom:0;display:none;gap:12px;padding:12px 16px;background:var(--background);border-top:.5px solid var(--border);z-index:5;align-items:center}
.bc,.bsv{flex:1;border-radius:12px;padding:10px 0;font-size:14px}.bc{border:1.5px solid var(--outline)}.bsv{background:var(--accent);color:var(--on-accent);font-weight:500}
.bt{flex:1;background:var(--tile);border-radius:10px;padding:10px 0;font-size:14px}
#tts{position:fixed;left:50%;transform:translateX(-50%);bottom:calc(16px + env(safe-area-inset-bottom));min-height:56px;display:flex;flex-direction:column-reverse;justify-content:center;gap:8px;z-index:12;pointer-events:none;align-items:center}
.tt2{background:var(--tile);padding:10px 18px;border-radius:12px;font-size:14px;white-space:nowrap;max-width:calc(100vw - 150px);overflow:hidden;text-overflow:ellipsis}
.md.prog{align-items:flex-end;background:rgba(5,8,14,.15);padding-bottom:28px}.r.sweep{transform:translateX(70%);opacity:0;transition:transform .3s ease-in,opacity .3s ease-in}
.md{position:fixed;inset:0;background:rgba(5,8,14,.65);z-index:9;display:none;align-items:center;justify-content:center}
.cd{position:relative;width:88%;max-width:420px;max-height:86dvh;overflow-y:auto;background:var(--panel);border-radius:16px;padding:16px}
.sk{position:absolute;right:16px;bottom:64px;background:var(--tile);border-radius:12px;padding:6px;display:none;z-index:2}
.in{width:100%;margin-top:6px;background:var(--background);color:var(--text);border:.5px solid var(--border);border-radius:8px;padding:10px;font-size:15px}
.ft{position:fixed;right:3px;width:5px;border-radius:3px;background:var(--accent);opacity:0;transition:opacity .25s;z-index:3;touch-action:none}
.ft:before{content:"";position:absolute;top:0;bottom:0;left:-16px;right:-4px}
.ix{position:fixed;right:6px;display:none;flex-direction:column;justify-content:flex-start;align-items:center;padding:6px 4px;background:color-mix(in srgb,var(--menu) 92%,transparent);border-radius:14px;width:30px;overflow:hidden;z-index:4;touch-action:none;pointer-events:none}
.bb{position:fixed;right:48px;width:54px;height:54px;border-radius:50%;background:var(--accent);color:var(--on-accent);display:none;align-items:center;justify-content:center;font-size:24px;font-weight:500;z-index:4}
.sh{font-size:13px;color:var(--accent);margin:22px 0 8px}
.ck{display:flex;align-items:center;gap:8px;padding:9px 14px;background:var(--card);border-radius:12px;cursor:pointer;font-size:15px}
.bx{width:18px;height:18px;border-radius:5px;border:1.5px solid var(--outline);display:flex;align-items:center;justify-content:center;font-size:13px;color:var(--on-accent)}
.ck.on .bx{background:var(--accent);border-color:var(--accent)}
.sw{display:flex;align-items:center;gap:12px;padding:12px 14px;background:var(--card);border-radius:14px;cursor:pointer}
.nt{font-size:12px;color:var(--muted);margin-top:8px;line-height:1.4}
.fp{position:fixed;inset:0;background:var(--background);z-index:11;display:none;flex-direction:column}
.fr{display:flex;align-items:center;gap:12px;padding:12px 18px;cursor:pointer;font-size:16px}
@media(min-width:0){.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}}
.gt{position:relative;background:var(--card);border-radius:14px;padding:12px 28px 12px 12px;cursor:pointer;min-height:66px;overflow:hidden}.gt.on{outline:1.5px solid var(--accent);background:var(--highlight)}
.gt.add{display:flex;align-items:center;justify-content:center;color:var(--accent);padding:12px}.gtn{font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.gts{font-size:11px;color:var(--muted);margin-top:4px;word-break:break-all}
.gx{position:absolute;top:2px;right:6px;color:var(--muted);font-size:13px;padding:6px}.gck{position:absolute;right:8px;bottom:6px;color:var(--accent);display:flex}
#ptr{position:fixed;left:50%;top:96px;width:40px;height:40px;margin-left:-20px;border-radius:50%;background:var(--tile);display:none;align-items:center;justify-content:center;z-index:5;transform:translateY(-50px)}
@keyframes sp{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
@container (min-width:560px){.pn,.bar{width:42%}.pa{width:120px;margin:28px auto 12px;border-radius:14px}.v{font-size:18px;min-height:24px}.k{font-size:13px;margin-top:14px}.tl{font-size:22px}}
.ix{display:none;padding:0!important;overflow:hidden;width:30px;border-radius:12px;background:var(--menu);right:6px}
.spn{width:16px;height:16px;border:2px solid var(--border);border-top-color:var(--accent);border-radius:50%;animation:sp .8s linear infinite;flex:none}
.er.sel{background:var(--highlight)}
.v[data-ph]:empty:before{content:attr(data-ph);color:var(--muted)}
.er,.er .v{-webkit-touch-callout:none;-webkit-user-select:none;user-select:none}
.er .v[contenteditable=true]{-webkit-user-select:text;user-select:text}
.pa{position:relative;width:100%;aspect-ratio:1;margin:58px 0 14px;border-radius:16px}
@container (min-width:560px){.pa{width:120px;margin:58px auto 14px}}
.hd.ov{position:absolute;top:0;left:0;right:0;z-index:3;padding:12px 0 0;gap:0;pointer-events:none}
.hd.ov .bk{pointer-events:auto;background:var(--accent);color:var(--on-accent);border-radius:0 18px 18px 0;padding:8px 16px 8px 10px;box-shadow:0 2px 8px rgba(0,0,0,.35)}
.hd.ov #rmv{pointer-events:auto;margin-right:14px}
.pl.ov{padding-top:64px}
.art.xl{width:94px;height:94px;border-radius:14px}
.ft,.ix{z-index:6!important}
#bb,.bb{z-index:7!important}
#md2{z-index:10}
.r,.tk{-webkit-touch-callout:none}
.tk,.dr,.ab2,.ab2 *,.art,.tk *,.dr *{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
.dr.sel{background:var(--highlight);border-radius:12px}
:is(.r,.tk).sel+:is(.r,.tk).sel{border-top-left-radius:0;border-top-right-radius:0}
:is(.r,.tk).sel:has(+:is(.r,.tk).sel){border-bottom-left-radius:0;border-bottom-right-radius:0}
</style><link rel="stylesheet" href="/theme/popups.css"><link rel="stylesheet" href="/theme/animations.css"><link rel="stylesheet" href="/theme/fonts.css"><link rel="stylesheet" href="/theme/layout.css"></head><body>
<div class="ph" id="ph">
<div class="top" id="top"><div class="hw" id="hw"><div class="tabs" id="tb"><span data-t="4">Playlists</span><span class="on" data-t="0">Songs</span><span data-t="1">Artists</span><span data-t="2">Albums</span><span data-t="5">Download</span><span data-t="3">Settings</span></div>
<div class="sr" id="sr0"><span id="srI"></span><input id="q" placeholder="Search" autocomplete="off"></div></div>
<div class="srt" id="srt"><button id="sb"><span id="sbI"></span><span id="sl">Date added</span></button><button id="plv" aria-label="Show playlists" style="display:none"></button><button id="fc" style="display:none"></button><span id="cnt" style="margin-left:auto"></span><button id="sgb">Suggestions</button></div></div>
<div id="ptr"><span class="ico" id="ptri" style="width:23px;height:23px;background-color:var(--accent);-webkit-mask-image:url(/icons/refresh);mask-image:url(/icons/refresh)" aria-hidden="true"></span></div>
<div class="ls" id="ls"></div>
<div class="ft" id="ft"></div><div class="ix" id="ix"></div><div class="bb" id="bb"></div>
<div class="fab" id="fab" role="button" aria-label="Add"></div>
<div class="mn" id="mn"></div>
<div class="pg" id="pg"></div>
<div class="rb" id="rb"><button class="bc" id="rc">Cancel</button><button class="bsv" id="rs">Save</button></div>
<div class="rb" id="pk"><span id="pkn" style="color:var(--muted);font-size:14px;min-width:90px"></span><button class="bc" id="pkc">Cancel</button><button class="bc" id="pka" style="display:none">Skip all below</button><button class="bsv" id="pks">Skip these</button></div>
<div class="rb" id="mb"><button class="bc" id="mc">Cancel</button><button class="bsv" id="nsd" style="display:none;background:#ff5c5c;color:var(--background)">Delete</button></div>
<div class="rb" id="eb"><span id="ebn" style="color:var(--muted);font-size:14px;min-width:90px"></span><button class="bc" id="ebc">Cancel</button><button class="bsv" id="ebs">Export</button></div>
<div class="xb" id="xb"><button class="bc" id="xc">Cancel</button><button class="bsv" id="xn">Next</button></div>
<div class="pn" id="pn"></div>
<div class="bar" id="bar"><button class="bc" id="bc">Cancel</button><button class="bsv" id="bsv">Save</button></div>
<div id="tts"></div>
<div class="md" id="md"><div class="cd" id="cd"></div></div>
<div class="md" id="md2"><div class="cd" id="cd2"></div></div>
<div class="fp" id="fp"><div style="display:flex;align-items:center;gap:12px;padding:16px 16px 6px"><div id="fup" role="button" aria-label="Up" style="cursor:pointer;display:flex;padding:4px"></div><div style="font-size:20px;font-weight:500" id="ftl"></div></div><div style="padding:0 18px 8px;font-size:12px;color:var(--muted);word-break:break-all" id="fth"></div><div id="ffl" style="flex:1;overflow-y:auto"></div><div style="display:flex;gap:12px;padding:12px 16px;border-top:.5px solid var(--border)"><button class="bc" id="fcn">Cancel</button><button class="bsv" id="fok">Use this folder</button></div></div>
<input type="file" id="fi" accept="image/*" hidden><input type="file" id="fm3" multiple hidden>
</div>
<script>
/* ==========================================================================================
   ONE PLACE TO CHANGE WHAT "DOWNLOAD" DOES.
   Every cloud, download button and the Download tab call this one function with the text to look for.
   Put the website address in SITE below (the text to look for is in "query"), or add a message / pop-up before it opens.
   ========================================================================================== */
function openGoogle(query) {
    if (!query || !String(query).trim()) { toast('Enter a song or artist first'); return; }

    // PUT THE WEBSITE ADDRESS HERE (between the quotes), for example 'https://www.mysite.com/'.
    // While it is empty, the old behaviour is used: the YouTube search for "song artist lyrics".
    const SITE = 'https://mp3juice.sc/';

    const text = String(query).trim() + ' lyrics';

    if (!SITE) {
        const url = 'https://www.youtube.com/results?search_query=' + encodeURIComponent(text);
        try { Android.openUrl(url); } catch (e) { window.open(url, '_blank'); }
        return;
    }

    // This small script runs INSIDE the website once it has loaded: it types the text in the search box and presses Search.
    const script = '(function(){'
        + 'var text=' + JSON.stringify(text) + ';'
        + 'var tries=0;'
        + 'var timer=setInterval(function(){'
        +   'tries++;'
        +   'var input=document.querySelector("#query")||document.querySelector("input[name=query]");'
        +   'if(!input){if(tries>75)clearInterval(timer);return;}'
        +   'clearInterval(timer);'
        +   'input.focus();'
        +   'var setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set;'
        +   'setter.call(input,text);'
        +   'input.dispatchEvent(new Event("input",{bubbles:true}));'
        +   'input.dispatchEvent(new Event("change",{bubbles:true}));'
        +   'var waited=0;'
        +   'var press=setInterval(function(){'
        +     'waited++;'
        +     'var form=input.closest("form");'
        +     'var btn=(form&&form.querySelector("button[type=submit]"))||document.querySelector(".form-action button[type=submit]")||document.querySelector("button[type=submit]");'
        +     'if(btn&&!btn.disabled){clearInterval(press);btn.click();return;}'
        +     'if(waited>15){clearInterval(press);'
        +       'if(form){if(form.requestSubmit)form.requestSubmit();else form.submit();}'
        +       'else{var o={key:"Enter",code:"Enter",keyCode:13,which:13,bubbles:true};input.dispatchEvent(new KeyboardEvent("keydown",o));input.dispatchEvent(new KeyboardEvent("keyup",o));}'
        +     '}'
        +   '},200);'
        + '},200);'
        + '})();';

    try {
        // Opens the website inside the app, types the search and presses Search
        Android.openUrlWithScript(SITE, script);
    } catch (e) {
        // Fallback (older app version): just open the website in the browser, without typing
        try { Android.openUrl(SITE); } catch (e2) { window.open(SITE, '_blank'); }
    }
}
const ICD={};
const ICX={};
/* an icon whose drawing sits off to one side of its file is moved sideways (only left-right) so that it is centred */
function icPos(e,n){const d=ICX[n]||0,v='calc(50% + '+(d*(e.offsetWidth||20)).toFixed(2)+'px) 50%';e.style.maskPosition=v;e.style.webkitMaskPosition=v}
function icMeasure(n,url){const im=new Image();im.onload=()=>{try{const W=128,c=document.createElement('canvas');c.width=c.height=W;const x=c.getContext('2d'),nw=im.naturalWidth||W,nh=im.naturalHeight||W,k=Math.min(W/nw,W/nh),w=nw*k,h=nh*k;x.drawImage(im,(W-w)/2,(W-h)/2,w,h);const a=x.getImageData(0,0,W,W).data;let lo=W,hi=-1;for(let j=0;j<W;j++)for(let i=0;i<W;i++)if(a[(j*W+i)*4+3]>24){if(i<lo)lo=i;if(i>hi)hi=i}if(hi<0)return;const dx=(W/2-(lo+hi+1)/2)/W;if(Math.abs(dx)<.004)return;ICX[n]=dx;document.querySelectorAll('.ico[data-n="'+n+'"]').forEach(e=>icPos(e,n))}catch(e){}};im.src=url}
function icLoad(n){if(n in ICD)return;ICD[n]=null;fetch('/icons/'+n).then(r=>r.ok?r.blob():null).then(b=>{if(!b)return;const f=new FileReader();f.onload=()=>{ICD[n]=f.result;icMeasure(n,f.result)};f.readAsDataURL(b)}).catch(()=>{})}
const ic=(n,s,c)=>{icLoad(n);const u=ICD[n]?ICD[n]:'/icons/'+n,q='url(\''+u+'\')';const px=ICX[n]?'calc(50% + '+(ICX[n]*(s||20)).toFixed(2)+'px) 50%':'';return '<span class="ico" data-n="'+n+'" style="width:'+(s||20)+'px;height:'+(s||20)+'px;'+(c?'background-color:'+c+';':'')+'-webkit-mask-image:'+q+';mask-image:'+q+';-webkit-mask-size:contain;mask-size:contain'+(px?';-webkit-mask-position:'+px+';mask-position:'+px:'')+'" aria-hidden="true"></span>'},CHK=ic('check',13,'var(--on-accent)');
const $=id=>document.getElementById(id);let ls=$('ls'),ghostMax=0,qoUntil=0;const pn=$('pn'),pg=$('pg'),md=$('md'),cd=$('cd'),mn=$('mn'),bar=$('bar'),rb=$('rb'),xb=$('xb'),fab=$('fab'),mb=$('mb');
let UG=null;   /* id of the rename that is going on: its changes are one undo step */
const undoId=()=>'u'+Date.now().toString(36)+Math.floor(Math.random()*1e6).toString(36);
const undoStep=id=>{if(!UNDO.length||UNDO[UNDO.length-1].id!==id){UNDO.push({k:'s',id});while(UNDO.length>5)UNDO.shift();undoSave()}};
const rfetch=(u,o,n)=>fetch(u,o).catch(e=>{if(n<1)throw e;return new Promise(k=>setTimeout(k,900)).then(()=>rfetch(u,o,n-1))});
/* every progress popup (dates, renaming, ...) keeps the app working in the background and shows in the notification */
window.addEventListener('load',()=>{let on=false,last='',t0=0;const chk=()=>{const txt=md.style.display=='none'?'':cd.textContent,m=txt.match(/(\d+)\s*%/);if(m){const label=txt.slice(0,40).replace(/\d+\s*%.*/,'').trim()+' '+m[1]+'%';if(label!==last&&(!on||Date.now()-t0>900)){t0=Date.now();last=label;api('/api/job',{on:1,first:!on,label});on=true}}else if(on){on=false;last='';api('/api/job',{on:0})}};new MutationObserver(chk).observe(md,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:['style']})});
const api=(u,b)=>rfetch(u,b?{method:'POST',body:JSON.stringify(UG&&/^\/api\/(rename_apply|review_answer|review_skip|mark|tags_bulk|unmark_songs|set_renamed)$/.test(u)?{...b,_undo:UG}:b)}:{},b?0:3).then(r=>r.json()).then(j=>{if(j&&j.trace&&window.__crash)window.__crash(j.error+'\n'+j.trace);return j}).catch(e=>({error:'The app could not reach its server: '+e}));
$('srI').innerHTML=ic('search',18);$('sbI').innerHTML=ic('sort',16);$('fup').innerHTML=ic('go-back',26);
const NM=["Date added","A–Z, then Α–Ω","Α–Ω, then A–Z","Date released"],F=[["Artist","a"],["Album","al"],["Album artist","aa"],["Genre","g"],["Length","len"],["Year","y"],["Track","tr"]],RO={len:1,f:1,p:1,sz:1,aa:1};
const FM={MP3:'audio/mpeg',M4A:'audio/mp4',FLAC:'audio/flac',WAV:'audio/wav',OGG:'audio/ogg',AAC:'audio/aac',MP4:'video/mp4',MKV:'video/x-matroska'};
/* the second word of each line is the icon file (in MusicApp/app/icons) that menu item uses; capitals, - and _ do not matter */
const OPT=[["Quick rename","Rename"],["Add new artist","Add_new_artist"],["Add songs to artist","Add_songs_to_artist"],["Add entire albums to artist","view-list-as-albums"],["Create new album","Add_album"],["Edit album","Rename"],["Add songs to this artist","Add_songs_to_artist"],["Export song names","music"],["Create new playlist","Create_Playlist"],["Edit playlist","Rename"],["Import playlist","Import_Playlist"],["Export playlist","Export_Playlist"],["Merge artists","Merge_Artists"],["Missing songs by artist","Missing_Artist"],["Update albums","Update_Albums"],["Undo","undo"],["Auto update date","Auto_update_date"],["Delete duplicates","Delete_duplicates"],["Bulk edit","Rename"],["Auto albums","Update_Albums"],["Add covers","Add_covers"]];
OPT.forEach(o=>icLoad(o[1]));['Album_View_1','Album_View_2','check','refresh','music','undo'].forEach(icLoad);
const SHOW=[[0,16,20,17,2,1,4,8,13,15],[19,1,2,12,13,15],[4,15],[1],[4,6,12,13],[2,4,8,18],[8,10,15]];
let D=[],ST={types:[],all:[],scan:'',dest:'',folders:[],active:[]},m=0,tab=0,cur=-1,pend={},page=null,q='',msOn=false,msel=new Set(),ps=new Set(),kid=0,vf=0,SK=[],artV=Date.now();
const esc=s=>String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'),get=(i,f)=>(i===cur&&f in pend)?pend[f]:D[i][f];
const lf=t=>{const m=String(t||'').match(/\p{L}/u);return m?m[0]:''},gr=x=>/[\u0370-\u03ff\u1f00-\u1fff]/.test(lf(x.t)),lk=t=>String(t||'').replace(/^[^\p{L}\p{N}]+/u,''),open=()=>pn.style.display=='block',stem=f=>String(f||'').replace(/\.[^.]+$/,'');
const sec=s=>{const p=(s||'0:0').split(':');return(+p[0])*60+(+p[1]||0)},fmt=t=>{const h=Math.floor(t/3600),mi=Math.floor(t%3600/60),x=String(t%60).padStart(2,'0');return h?h+':'+String(mi).padStart(2,'0')+':'+x:mi+':'+x},num=i=>/^\d+$/.test(D[i].tr||'')&&+D[i].tr>0?D[i].tr:'-';
const np=o=>Object.assign({sub:0,sel:new Set(),selA:new Set(),selR:new Set(),selP:new Set(),ord:[],q:'',m:0},o);
const snap=d=>({t:d.t,a:d.a,al:d.al,g:d.g,y:d.y,tr:d.tr});
const IMGOK=new Set();   /* covers that were already shown once: drawn again at once (no fade-in), so re-drawing the list never makes them blink */
const img=p=>{if(!p)return'';if(p.startsWith('data:'))return'<img src="'+p+'">';const u='/api/art?p='+encodeURIComponent(p)+'&v='+artV,ok=IMGOK.has(u);
  return'<img alt="" '+(ok?'':'loading="lazy" decoding="async" style="opacity:0" ')+'src="'+u+'" onload="IMGOK.add(this.getAttribute(\'src\'));this.style.opacity=1" onerror="if(this._r){this.remove()}else{this._r=1;var t=this,u=t.getAttribute(\'src\');setTimeout(function(){t.src=u},500)}">'};
const tl=(on,p)=>'<div class="art'+(on?' on':'')+'">'+ic('music',22)+img(p)+(on?'<span class="tk2">'+ic('check',26)+'</span>':'')+'</div>';
const okb=t=>'<button class="bsv" style="width:100%;margin-top:14px;flex:none" onclick="$(\'md\').style.display=\'none\'">'+(t||'OK')+'</button>';
let srchOn=false,srchTok=0;
function pop(h,b){srchOn=false;md.classList.remove('prog');cd.innerHTML=h;const fq=Date.now()<qoUntil;cd.classList.toggle('f-quick',fq);cd.classList.toggle('f-settings',tab==3&&!page&&!fq);md.style.display='flex';if(b)b()}
function toasts(l){return new Promise(res=>{const b=$('tts');l.forEach((t,i)=>setTimeout(()=>{const e=document.createElement('div');e.className='tt2';e.textContent=t;b.appendChild(e);setTimeout(()=>e.remove(),1800)},i*350));setTimeout(res,350*l.length+1900)})}
const toast=t=>toasts([t]);
const rowH=i=>{const on=(msOn&&msel.has(i))||ps.has(i);return'<div class="r'+((open()&&i===cur)||on?' sel':'')+(page&&page.chk&&D[i].dr?' dv':'')+'" data-i="'+i+'">'+tl(on,D[i].p||D[i].ap)+'<div style="min-width:0"><div class="t f-song">'+esc(get(i,'t'))+'</div><div class="s f-artist">'+esc(D[i].rc?'Was: '+D[i].old:D[i].a)+'</div></div></div>'};
const SR=(v,id)=>'<div class="sr">'+ic('search',18)+'<input id="'+id+'" placeholder="Search" autocomplete="off" value="'+esc(v)+'"></div>';
const scrollPos={};let restoreT=null,tabHist=[];
function rs0(){if(restoreT!==null){const v=scrollPos[restoreT]||0;restoreT=null;ls.scrollTop=v;lastT=v}}
function setTab(i){if(i!==tab){scrollPos[tab]=ls.scrollTop;restoreT=i;ls.scrollTop=0}tab=i;ls.dataset.tab=i;[...$('tb').children].forEach(x=>x.classList.toggle('on',+x.dataset.t==i));$('srt').style.display=$('sr0').style.display=(i==3||i==5)?'none':'';hw.classList.remove('h');const t=$('tb'),o=t.querySelector('.on');if(o)t.scrollLeft=o.offsetLeft-(t.clientWidth-o.offsetWidth)/2}
function albs(){const M=new Map();D.forEach(d=>{if(!d.al||d.rn)return;const o=M.get(d.al)||{n:d.al,k:0,ar:new Set(),p:''};o.k++;o.ar.add(d.a);if(!o.p&&d.p)o.p=d.p;M.set(d.al,o)});return[...M.values()].map(o=>({n:o.n,p:o.p,s:[...o.ar].join(', ')+' | '+o.k+(o.k==1?' track':' tracks')}))}
/* every artist of a song: the tag and everything listed after " - " in the title */
function artistNames(d){const key=(d.t||'')+'|'+(d.a||'');if(d._ak!==key){const L=[],seen=new Set(),add=x=>{x=String(x||'').trim();const k=skel(x);if(k&&x!=='Unknown'&&!seen.has(k)){seen.add(k);L.push([k,x])}},t=String(d.t||''),j=t.lastIndexOf(' - ');add(d.a);if(j>0)t.slice(j+3).split(',').forEach(add);if(!L.length)L.push([skel('Unknown'),'Unknown']);d._ak=key;d._an=L}return d._an}
function artists(){const M=new Map();D.forEach(d=>{if(d.rn)return;artistNames(d).forEach(([k,name])=>{const o=M.get(k)||{t:name,n:0,al:new Set(),p:''};o.n++;if(d.al)o.al.add(d.al);if(!o.p&&d.p)o.p=d.p;M.set(k,o)})});return[...M.values()].map(o=>({t:o.t,p:o.p,s:o.al.size+(o.al.size==1?' album':' albums')+' | '+o.n+(o.n==1?' track':' tracks')+pctOf(o.t)}))}
const nz=s=>String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/ς/g,'σ');const flt=(a,s)=>s?a.filter(x=>nz(x.t+' '+(x.s||'')).includes(nz(s))):a;
const G2L={α:'a',β:'v',γ:'g',δ:'d',ε:'e',ζ:'z',η:'i',θ:'th',ι:'i',κ:'k',λ:'l',μ:'m',ν:'n',ξ:'x',ο:'o',π:'p',ρ:'r',σ:'s',τ:'t',υ:'y',φ:'f',χ:'ch',ψ:'ps',ω:'o'};
var SKM=new Map(),PCT=new Map();function skel(s){let v=SKM.get(s);if(v===undefined){v=skel0(s);SKM.set(s,v)}return v}
function skel0(s){let x=nz(s).replace(/ου/g,'u').replace(/μπ/g,'b').replace(/ντ/g,'d').replace(/γγ/g,'ng').replace(/τσ/g,'ts').replace(/αυ/g,'av').replace(/ευ/g,'ev').replace(/[α-ω]/g,c=>G2L[c]||c);x=x.replace(/ph/g,'f').replace(/th/g,'t').replace(/kh|ch/g,'x').replace(/ou/g,'u').replace(/ei|oi|ee|ii|y/g,'i').replace(/w/g,'v').replace(/[^a-z0-9]/g,'').replace(/(.)\1+/g,'$1');return x}
let DYM=[];const fz=(a,s)=>{if(!s)return[];const k=skel(s);return k.length>=3?a.filter(x=>{const tx=x.t+' '+(x.s||'');return !nz(tx).includes(nz(s))&&skel(tx).includes(k)}):[]};
function relDate(d){const c=DG[skel(d.a||'')];if(c){const al=(c.albums||[]).find(a=>a.date&&skel(a.title)==skel(d.al||'')&&(a.tracks||[]).some(t=>sameT(d.t,t.title)))||(c.singles||[]).find(x=>x.date&&sameT(d.t,x.title))||(c.albums||[]).filter(a=>a.date&&(a.tracks||[]).some(t=>sameT(d.t,t.title))).sort((x,y)=>x.date.localeCompare(y.date))[0];if(al)return al.date}return badY(d.y)?'':String(d.y).trim()}
function byDate(a){const of=x=>x.i!==undefined?relDate(D[x.i]):D.filter(d=>!d.rn&&d.al===x.t).map(relDate).sort().pop()||'';
 const L=a.filter(x=>!x.gap).map(x=>({x,d:of(x)})).sort((p,q)=>q.d.localeCompare(p.d)),out=[];let last=null;
 L.forEach(({x,d})=>{if(d!==last){last=d;out.push({gap:1,head:!d?'No release date':d.length==10?new Date(d+'T12:00').toLocaleDateString('en-GB',{day:'numeric',month:'long',year:'numeric'}):d.slice(0,4)})}out.push(x)});return out}
const dHead=x=>'<div style="color:var(--muted);font-size:13px;padding:16px 6px 6px">'+x.head+'</div>';
let dWarm=false;async function warmDates(){if(dWarm)return;dWarm=true;for(const a of artists())await discGet2(a.t,false);if(page)rp();else render()}
function ord(a,mm){if(!mm)return a;if(mm==3){warmDates();return byDate(a)}const L=a.filter(x=>!gr(x)).sort((x,y)=>lk(x.t).localeCompare(lk(y.t),'en',{sensitivity:'base'})),G=a.filter(gr).sort((x,y)=>lk(x.t).localeCompare(lk(y.t),'el',{sensitivity:'base'})),g=L.length&&G.length?[{gap:1}]:[];return mm==1?[...L,...g,...G]:[...G,...g,...L]}
let tagF=false;const tagQ=()=>tab==0&&tagF;   /* typing one of these words shows only the songs with the 'renamed' tag */
/* 'top' in the search bar: artists with more songs than average, or with over 30% of their songs on the phone */
function topArtists(){const A=artists().filter(a=>a.t!=='Unknown'),avg=A.reduce((n,a)=>n+a.n,0)/(A.length||1);return new Map(A.filter(a=>a.n>avg||parseInt(pctOf(a.t).replace(/\D/g,''))>30).sort((x,y)=>y.n-x.n).map((a,k)=>[a.t,k]))}
function items(){if(String(q||'').trim().toLowerCase()==='top'&&tab<3){const T=topArtists(),rk=x=>T.get(x);DYM=[];if(!pctDone&&D.length)setTimeout(warmPct,0);
 if(tab==0)return D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn&&T.has(D[x.i].a)).sort((x,y)=>rk(D[x.i].a)-rk(D[y.i].a));
 if(tab==1)return artists().filter(a=>T.has(a.t)).sort((x,y)=>rk(x.t)-rk(y.t));
 const best=o=>Math.min(...D.filter(d=>!d.rn&&d.al===o.n&&T.has(d.a)).map(d=>rk(d.a)));return albs().map(o=>({t:o.n,s:o.s,p:o.p,r:best(o)})).filter(o=>isFinite(o.r)).sort((x,y)=>x.r-y.r)}
 let a;if(tab==0){a=D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn&&(!tagF||D[x.i].ma=='1'))}else if(tab==1)a=artists();else if(tab==4)a=plRows();else a=albs().map(o=>({t:o.n,s:o.s,p:o.p}));const mm=tab==0||tab==2?m:m%3;DYM=q?ord(fz(a,q),mm):[];return ord(flt(a,q),mm)}
let drawTk=0;let ALBV=false;try{ALBV=localStorage.getItem('albview')=='1'}catch(e){}
function render(){if(tab==1&&!pctDone&&D.length)setTimeout(warmPct,0);if(nsOn&&tab!=nsTab)nsExit0();$('plv').style.display=tab==2?'flex':'none';$('plv').innerHTML=ic(ALBV?'Album_View_2':'Album_View_1',18);$('plv').style.background=ALBV?'var(--highlight)':'';$('fc').style.display=(vf||tagQ())?'':'none';$('fc').innerHTML=(tagQ()?'Renamed':esc((ST.dest||'').split('/').pop()))+' '+ic('x',12,'currentColor');if(tab==5){renderDl();return}if(tab==3){renderSet();rs0();return}const a=items();const rowX=x=>x.gap?(x.head?dHead(x):'<div style="height:120px"></div>'):tab==0?rowH(x.i):'<div class="r'+(nsOn&&nsel.has(x.t)?' sel':'')+'" data-n="'+encodeURIComponent(x.t)+'">'+tl(nsOn&&nsel.has(x.t),x.p)+'<div style="min-width:0"><div class="t '+(tab==1?'f-artist':'f-album')+(tab==2?' wrap':'')+'">'+esc(x.t)+'</div><div class="s">'+esc(x.s)+'</div></div></div>',rowA=x=>{if(x.gap)return rowX(x);const L=D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===x.t).sort((p,q)=>(parseInt(D[p].tr)||999)-(parseInt(D[q].tr)||999));return'<div class="ab2"><div class="r'+(nsOn&&nsel.has(x.t)?' sel':'')+'" data-n="'+encodeURIComponent(x.t)+'" style="flex-direction:column;align-items:center;justify-content:center;gap:0;padding:12px 10px"><div class="art xl">'+ic('music',36)+img(x.p)+'</div><div class="an" style="padding:8px 0 0;font-size:18px;text-align:center">'+esc(x.t)+'</div><div class="aa" style="margin:2px 0 0;font-size:12px;text-align:center">'+esc(x.s)+'</div></div>'+L.map(i=>'<div class="tk"><div class="nm" style="width:34px">'+(parseInt(D[i].tr)||'')+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:16px">'+esc(baseT(D[i].t))+'</div></div></div>').join('')+'</div><div style="height:22px"></div>'},dy=DYM.filter(x=>!x.gap);
const tk9=++drawTk,more=!ghostMax&&!dy.length&&a.length>80&&ls.scrollTop<10&&!(restoreT!==null&&scrollPos[restoreT]>0),fn9=tab==2&&ALBV?rowA:rowX;ls.innerHTML=(tab==4&&SYN?SYNB:'')+(ghostMax?a.slice(0,ghostMax):more?a.slice(0,60):a).map(tab==2&&ALBV?rowA:rowX).join('')+(dy.length?'<div id="dym">'+(a.length?'<div style="height:60px"></div><div style="border-top:1px solid var(--separator);margin:0 6px"></div><div style="height:60px"></div>':'')+'<div style="color:var(--muted);font-size:13px;padding:0 6px 8px">Did you mean this?</div>'+dy.map(rowX).join('')+'</div>':'')+(a.length||dy.length?'':q?'<div style="padding:30px 12px;color:var(--muted);font-size:14px">No results</div>':tab==4?PLEMPTY:'<div style="padding:30px 12px;color:var(--muted);font-size:14px;line-height:1.5">No songs found in<br>'+esc(vf?ST.dest:ST.scan)+'<br><br>Pull down to refresh, or choose another folder in Settings.</div>');$('cnt').textContent=nsOn?nsel.size+' selected':msOn?msel.size+(msel.size==1?' song selected':' songs selected'):a.filter(x=>!x.gap).length+[' songs',' artists',' albums','',' playlists'][tab];$('sl').textContent=NM[tab==0||tab==2?m:m%3];lmap=null;rs0();ftPos();if(more){let n=60;const step=()=>{if(tk9!==drawTk)return;ls.insertAdjacentHTML('beforeend',a.slice(n,n+120).map(fn9).join(''));n+=120;lmap=null;if(n<a.length)setTimeout(step,16)};setTimeout(step,30)}}
const srow=(n,nm)=>'<div class="sw" data-w="'+n+'">'+ic('folder',22)+'<div style="min-width:0"><div>'+nm+'</div><div class="s" style="word-break:break-all">'+esc(ST[n])+'</div></div></div>';
function renderSet(){const st=ls.scrollTop;ls.innerHTML='<div style="padding:4px 8px 0">'+THEME.html()+'<div class="sh" style="margin-top:30px">Songs and folders</div><div class="s" style="margin:0 0 10px">Folders with songs</div><div class="grid">'+(ST.folders||[]).map(p=>{const on=(ST.active||[]).includes(p);return'<div class="gt'+(on?' on':'')+'" data-fp="'+esc(p)+'"><span class="gx" data-rm="'+esc(p)+'">'+ic('x',12,'currentColor')+'</span><div class="gtn">'+esc(p.split('/').pop()||p)+'</div><div class="gts">'+esc(p.replace('/storage/emulated/0','Internal storage'))+'</div>'+(on?'<div class="gck">'+ic('check',16)+'</div>':'')+'</div>'}).join('')+'<div class="gt add" data-add="1">'+ic('plus',22)+'<span style="margin-left:6px">Add folder</span></div></div><div class="nt">Tap folders to choose which ones are shown. Songs from all the selected folders appear together.</div><div class="sh" style="margin-top:30px">Renaming</div><button class="bt" id="rnset" style="width:100%;flex:none;padding:12px 0">After renaming</button><div class="nt">Choose whether renamed songs are moved to a dedicated folder.</div>'+(()=>{const n=D.filter(d=>!d.rn&&d.ma=='1').length;return'<div class="ck'+(n?' on':'')+'" id="rntag" style="margin-top:16px"><div class="bx">'+(n?CHK:'')+'</div>Songs carry the "renamed" tag</div><div class="nt">'+(n?n+(n==1?' song has':' songs have')+' the tag. Untick the box to take it off every song.':'No song has the tag. It is added the moment a song is renamed.')+'</div>'})()+'<div class="sh" style="margin-top:30px">More</div><button class="bt" id="nfx" style="width:100%;flex:none;padding:12px 0;margin-bottom:10px">Match file names to titles</button><button class="bt" id="trs" style="width:100%;flex:none;padding:12px 0;margin-bottom:10px;display:flex;align-items:center;justify-content:center;gap:8px">'+ic('Trash',20)+'Trash</button><div class="nt" style="margin-top:0;margin-bottom:16px">Songs removed as duplicates stay here for 15 days. You can bring them back.</div><button class="bt" id="adv" style="width:100%;flex:none;padding:12px 0">Advanced settings</button><div class="nt">Music and playlist folders, song file types, online services and updates.</div><div style="height:60px"></div></div>';ls.scrollTop=st;ftPos()}
function chooseFolder(w){pop('<div style="font-size:18px;font-weight:500;margin-bottom:6px">Choose folder</div><button class="bsv" style="width:100%;margin-top:10px;flex:none" id="c1">Choose a folder</button><button class="bc" style="width:100%;margin-top:10px;flex:none" id="c2">Browse inside the app</button><button class="bc" style="width:100%;margin-top:10px;flex:none;border-color:transparent" id="c3">Cancel</button>',()=>{$('c3').onclick=()=>md.style.display='none';$('c2').onclick=()=>browse(w,ST[w]);$('c1').onclick=async()=>{pop('<div style="font-size:18px">Opening the folder picker…</div><div style="color:var(--muted);margin-top:10px;font-size:14px">Choose a folder, then tap Use this folder.</div>');const r=await api('/api/pick',{which:w});if(r.path){md.style.display='none';ST[w]=r.path;await load()}else pop('<div style="word-break:break-word">'+esc(r.error||'No folder chosen')+'</div><button class="bsv" style="width:100%;margin-top:14px;flex:none" id="c4">Browse inside the app instead</button><button class="bc" style="width:100%;margin-top:10px;flex:none" onclick="$(\'md\').style.display=\'none\'">Cancel</button>',()=>$('c4').onclick=()=>browse(w,ST[w]))}})}
let fw='scan',fcur='';
async function browse(w,p){const r=await api('/api/ls?path='+encodeURIComponent(p||''));if(r.error){pop('<div>'+esc(r.error)+'</div>'+okb());return}fw=w;fcur=r.path;md.style.display='none';$('ftl').textContent=({scan:'Scan folder',dest:'Destination folder',review_now:'Review now folder',to_review:'To review folder',playlists:'Playlists folder',covers:'Album covers folder'})[w]||'Folder';$('fth').textContent=r.path;$('ffl').innerHTML=r.dirs.map(d=>'<div class="fr" data-f="'+esc(d)+'">'+ic('folder',22)+esc(d)+'</div>').join('')||'<div class="fr" style="color:var(--muted)">No subfolders</div>';$('fp').style.display='flex'}
$('ffl').onclick=e=>{const f=e.target.closest('.fr[data-f]');if(f)browse(fw,fcur+'/'+f.dataset.f)};
$('fup').onclick=()=>{const up=fcur.replace(/\/[^/]+$/,'');if(up.length>='/storage/emulated/0'.length)browse(fw,up);else $('fp').style.display='none'};
$('fcn').onclick=()=>$('fp').style.display='none';
$('fok').onclick=async()=>{await api('/api/setdir',{which:fw,path:fcur});ST[fw]=fcur;$('fp').style.display='none';await load();toast('Folder saved')};
function fabU(){const k=page&&page.k;fab.style.display=nsOn?'none':((!page&&tab!=3&&tab!=5)||k=='pa'||k=='ar'||((k=='al'||k=='pl')&&!asel.size))?'block':'none';fab.style.zIndex=page?5:(msOn?6:3);fab.style.bottom=msOn&&!page?'80px':'';fab.innerHTML=(k=='al'||k=='pl')?ic('fab-edit',28,'var(--on-accent)'):ic('fab-add',22,'var(--on-accent)')}
const asel=new Set();let nsOn=false,nsTab=0;const nsel=new Set();
function exitAs(){asel.clear();if(!msOn)mb.style.display='none';fabU();if(page)rp()}
function delAlbumAsk(){const n=page.name,L=D.filter(d=>!d.rn&&d.al===n);pop('<div style="text-align:center"><div style="font-size:18px;font-weight:500">Delete this album?</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.45;word-break:break-word">"'+esc(n)+'" will be removed from its '+L.length+(L.length==1?' song':' songs')+'. The songs themselves stay.</div><button class="bsv" id="da1" style="width:100%;margin-bottom:10px;flex:none;background:#ff5c5c;color:var(--background)">Delete album</button><button class="bc" id="da2" style="width:100%;flex:none">Cancel</button></div>',()=>{$('da2').onclick=()=>{md.style.display='none'};$('da1').onclick=async()=>{md.style.display='none';L.forEach(d=>d.al='');await persist(L);while(page&&(page.k=='al'||page.k=='ed')&&(page.n===n||page.name===n))page=page.prev||null;renderPage();render();toast('Album deleted')}})}
async function removeFromAlbum(){const L=[...asel].map(i=>D[i]);L.forEach(d=>d.al='');asel.clear();mb.style.display='none';await persist(L);toast(L.length+(L.length==1?' song':' songs')+' removed from the album');const n=page.n;if(!D.some(d=>!d.rn&&d.al===n)){page=page.prev||null;renderPage()}else{fabU();rp()}render()}
function nsEnter(n){nsOn=true;nsTab=tab;nsel.clear();nsel.add(n);mb.style.display='flex';$('nsd').style.display='';fabU();render()}
function nsExit0(){nsOn=false;nsel.clear();if(!msOn)mb.style.display='none';$('nsd').style.display='none';fabU()}
function nsExit(){nsExit0();render()}
$('nsd').onclick=()=>{const L=[...nsel],art=nsTab==1,N=L.length;let cnt=0;const ids=new Set();L.forEach(n=>(art?songsOf(n):D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===n)).forEach(i=>ids.add(i)));
 pop('<div style="text-align:center"><div style="font-size:18px;font-weight:500">Delete '+N+(art?(N==1?' artist?':' artists?'):(N==1?' album?':' albums?'))+'</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.45">'+(art?'They will be taken out of ':'They will be removed from ')+ids.size+(ids.size==1?' song':' songs')+'. The songs themselves stay.</div><button class="bsv" id="nd1" style="width:100%;margin-bottom:10px;flex:none;background:#ff5c5c;color:var(--background)">Delete</button><button class="bc" id="nd2" style="width:100%;flex:none">Cancel</button></div>',()=>{$('nd2').onclick=()=>{md.style.display='none'};$('nd1').onclick=async()=>{md.style.display='none';const ks=new Set(L.map(skel)),ch=[];
  ids.forEach(i=>{const d=D[i];if(art){const P=tparts(d.t),Ls=P.list.filter(x=>!ks.has(skel(x))),hadA=ks.has(skel(d.a||''));if(Ls.length!==P.list.length||hadA){d.t=P.head+(Ls.length?' - '+Ls.join(', '):'');d.a=hadA||!P.list.length?(Ls[0]||''):(d.a||Ls[0]||'');ch.push(d)}}else{d.al='';ch.push(d)}});
  await persist(ch);nsExit();toast(N+(art?(N==1?' artist':' artists'):(N==1?' album':' albums'))+' deleted')}})};
/* hold and slide to tick rows in pop-up lists */
let pt=null,pxy=[0,0],pheld=0;
cd.addEventListener('pointerdown',e=>{const el=e.target.closest('[data-aa],[data-pf]');if(!el)return;pxy=[e.clientX,e.clientY];pheld=0;pt=setTimeout(()=>{pheld=1;const k=el.dataset.aa!==undefined?'aa':'pf',sel='[data-'+k+']',key=x=>x.dataset[k],get=v=>cd.querySelector('[data-'+k+'="'+v+'"]'),has=v=>{const x=get(v);return k=='pf'?x.classList.contains('sel'):x.textContent.startsWith('✓')},flip=v=>get(v).click();
  const v=key(el),off=has(v),box=()=>{const x=get(v);return x&&x.parentElement};flip(v);
  DS.start({off,box,sel,key,anchor:v,set:{has,add:flip,delete:flip,[Symbol.iterator]:function*(){for(const r of cd.querySelectorAll(sel))if(has(key(r)))yield key(r)}},draw:()=>{},count:()=>{},done:()=>{}})},350)});
cd.addEventListener('pointermove',e=>{if(Math.hypot(e.clientX-pxy[0],e.clientY-pxy[1])>8)clearTimeout(pt)});
['pointerup','pointercancel','touchend'].forEach(n=>document.addEventListener(n,()=>{clearTimeout(pt);setTimeout(()=>pheld=0,150)},true));
document.addEventListener('click',e=>{if(pheld&&e.isTrusted&&cd.contains(e.target)){e.stopPropagation();e.preventDefault()}},true);
/* Add covers: find a picture for each song, preview, then apply */
async function addCovers(){const sc=scopeSet();let L=D.filter(d=>!d.rn&&d.p&&!d.nc&&(!sc||sc.has(d.p)));if(msOn)exitMs();
 if(!sc){const r=await api('/api/nocover',{paths:L.map(d=>d.p)}),no=new Set(r.paths||[]);L=L.filter(d=>no.has(d.p))}
 if(!L.length){toast('Every song already has a photo');return}
 const tk=++srchTok,byA=new Map(),found=[];L.forEach(d=>{const k=skel(d.a||'');if(!byA.has(k))byA.set(k,[]);byA.get(k).push(d)});const G=[...byA.values()];let n=0,done=0;
 const show=()=>{pop('<div style="font-size:18px">Looking for covers</div><div style="margin:18px 0 6px;font-size:13px;color:var(--muted)">'+Math.round(100*done/G.length)+'%</div><div style="font-size:13px;color:var(--muted)">Tap outside this box to cancel.</div>');srchOn=true};show();
 const work=async()=>{while(n<G.length&&tk===srchTok){const g=G[n++];let c=null;if(g[0].a&&g[0].a!=='Unknown')try{c=await discGet2(g[0].a,true,1)}catch(e){}
   if(c)g.forEach(d=>{const has=a=>(a.tracks||[]).some(t=>sameT(d.t,t.title)),al=(c.albums||[]).find(a=>d.al&&nz(a.title)==nz(d.al)&&covU(a))||(c.singles||[]).find(x=>sameT(d.t,x.title)&&covU(x))||(c.albums||[]).find(a=>covU(a)&&has(a));if(al)found.push({d,u:covU(al)})});done++;if(tk===srchTok)show()}};
 await Promise.all(Array.from({length:6},work));if(tk!==srchTok)return;srchOn=false;md.style.display='none';if(!found.length){toast('No covers found');return}
 coverSheet(found)}
/* the song page, view only, with the new cover */
function cvView(x){openP(D.indexOf(x.d));pn.querySelectorAll('.v,#rnT,#pimg').forEach(v=>{v.removeAttribute('contenteditable');v.style.pointerEvents='none'});$('pimg').innerHTML='<img src="'+esc(x.u)+'">'}
/* one review screen for covers, dates and tags: tabs, hold-and-slide selecting like the Songs tab, an "All" circle */
let SH=null,cvT=null,cvHeld=0;
function sheet(cfg){cvClose();SH=Object.assign({tab:0,sel:new Set(),open:new Set()},cfg);cvDraw()}
function cvClose(){const o=$('cvr');if(o)o.remove();SH=null}
function cvDraw(){if(!SH)return;let o=$('cvr');if(!o){o=document.createElement('div');o.id='cvr';o.style.cssText='position:fixed;inset:0;z-index:5;background:var(--background);display:flex;flex-direction:column;padding-top:env(safe-area-inset-top,0px);-webkit-user-select:none;user-select:none';document.body.appendChild(o);o.addEventListener('click',cvTap);o.addEventListener('pointerdown',cvHold)}
 const top=o.querySelector('#cvl'),sc=top?top.scrollTop:0,L=SH.items(),all=L.length&&L.every(x=>SH.sel.has(x.id));SH.cur=L;
 const head=SH.tabs().map((t,j)=>'<span data-cvt="'+j+'" class="'+(SH.tab==j?'on':'')+'">'+t+'</span>').join(''),acts=SH.sel.size?SH.bar():SH.foot();SH.acts=acts;
 o.innerHTML='<div class="tabs sm" style="justify-content:center;zoom:1.1;padding-top:18px">'+head+'</div><div data-cvall="1" style="align-self:flex-start;display:flex;align-items:center;gap:8px;padding:4px 20px;cursor:pointer;color:var(--muted)">All<span style="width:20px;height:20px;border-radius:50%;display:flex;align-items:center;justify-content:center;color:#fff;border:2px solid '+(all?'var(--accent);background:var(--accent)':'var(--muted)')+'">'+(all?CHK:'')+'</span></div><div id="cvl" style="flex:1;overflow-y:auto;padding:8px 12px">'+(L.map(x=>'<div data-cv="'+x.id+'"'+(SH.sel.has(x.id)?' class="mf"':'')+' style="cursor:pointer">'+x.html+'</div>').join('')||'<div style="padding:24px;color:var(--muted)">Nothing here.</div>')+'</div><div style="display:flex;gap:10px;padding:12px 16px calc(12px + env(safe-area-inset-bottom,0px))">'+acts.map((a,j)=>'<button class="'+a[1]+'" data-cvb="'+j+'" style="flex:1">'+a[0]+'</button>').join('')+'</div>';$('cvl').scrollTop=sc;cvBar(o)}
function cvBar(o){const l=$('cvl'),h=document.createElement('div');h.style.cssText='position:fixed;right:0;width:26px;height:56px;touch-action:none;display:flex;justify-content:flex-end;z-index:2';h.innerHTML='<div style="width:6px;height:100%;border-radius:3px;background:var(--accent)"></div>';o.appendChild(h);
 const place=()=>{const r=l.getBoundingClientRect(),m=l.scrollHeight-l.clientHeight;h.style.display=m>20?'flex':'none';if(m>0)h.style.top=(r.top+(r.height-56)*l.scrollTop/m)+'px'};l.onscroll=place;place();
 h.onpointerdown=e=>{e.stopPropagation();h.setPointerCapture(e.pointerId)};h.onpointermove=e=>{if(!h.hasPointerCapture(e.pointerId))return;const r=l.getBoundingClientRect();l.scrollTop=(e.clientY-r.top-28)/(r.height-56)*(l.scrollHeight-l.clientHeight)};h.onclick=e=>e.stopPropagation()}
function cvHold(e){if(pn.style.display=='block')closeP();const el=e.target.closest('[data-cv]');if(!el)return;const x0=e.clientX,y0=e.clientY;cvHeld=0;clearTimeout(cvT);const stop=ev=>{if(ev.type!='pointermove'||Math.hypot(ev.clientX-x0,ev.clientY-y0)>8){clearTimeout(cvT);['pointermove','pointerup','pointercancel'].forEach(n=>document.removeEventListener(n,stop,true))}};['pointermove','pointerup','pointercancel'].forEach(n=>document.addEventListener(n,stop,true));
 cvT=setTimeout(()=>{if(!SH)return;cvHeld=1;const v=el.dataset.cv,off=SH.sel.has(v);off?SH.sel.delete(v):SH.sel.add(v);el.classList.toggle('mf',!off);DS.start({off,box:()=>$('cvl'),sel:'[data-cv]',key:r=>r.dataset.cv,anchor:v,set:SH.sel,draw:(r,on)=>r.classList.toggle('mf',on),count:()=>{},done:cvDraw});document.addEventListener('pointerup',()=>setTimeout(()=>{cvHeld=0;cvDraw()},80),{once:true,capture:true})},350)}
function cvTap(e){e.stopPropagation();const t=x=>e.target.closest('['+x+']');let el;
 if((el=t('data-cvt'))){SH.tab=+el.dataset.cvt;SH.sel.clear();cvDraw()}
 else if(t('data-cvall')){const all=SH.cur.every(x=>SH.sel.has(x.id));SH.cur.forEach(x=>all?SH.sel.delete(x.id):SH.sel.add(x.id));cvDraw()}
 else if((el=t('data-cva'))){const u=el.dataset.cva;SH.open.has(u)?SH.open.delete(u):SH.open.add(u);cvDraw()}
 else if((el=t('data-cvb'))){SH.acts[+el.dataset.cvb][2]()}
 else if((el=t('data-cv'))){if(cvHeld){cvHeld=0;return}const id=el.dataset.cv;if(SH.sel.size){SH.sel.has(id)?SH.sel.delete(id):SH.sel.add(id);cvDraw()}else{const s=t('data-song');SH.tap(id,s&&+s.dataset.song)}}}
const sRow=(d,pic,right)=>'<div class="r">'+pic+'<div style="min-width:0;flex:1"><div class="t">'+esc(d.t)+'</div><div class="s">'+esc(d.a||'')+'</div></div>'+(right||'')+'</div>';
/* covers */
const cPic=(u,z)=>'<img loading="lazy" src="'+esc(u)+'" style="width:'+z+';height:'+z+';border-radius:14px;object-fit:cover">';
function coverSheet(found){let L=found.map((x,j)=>Object.assign({id:'s'+j},x));const groups=()=>{const g=new Map();L.forEach(x=>{if(!g.has(x.u))g.set(x.u,[]);g.get(x.u).push(x)});return[...g]};
 const chosen=()=>SH.tab?groups().filter(g=>SH.sel.has('g'+g[1][0].id)).flatMap(g=>g[1]):L.filter(x=>SH.sel.has(x.id));
 const drop=()=>{const gone=new Set(chosen());L=L.filter(x=>!gone.has(x));SH.sel.clear();L.length?cvDraw():cvClose()};
 sheet({tabs:()=>['Songs','Images'],
  items(){if(!this.tab)return L.map(x=>({id:x.id,html:sRow(x.d,cPic(x.u,'48px'))}));return groups().map(([u,l])=>{const on=this.open.has(u);return{id:'g'+l[0].id,html:'<div style="position:relative;text-align:center;padding:10px 0 14px">'+cPic(u,'168px')+'<div style="position:relative;padding:8px 40px;color:var(--muted);font-size:14px"><span data-cva="'+esc(u)+'" role="button" aria-label="Expand" style="position:absolute;left:4px;top:0;padding:8px;display:flex;transform:rotate('+(on?90:-90)+'deg)">'+ic('go-back',20)+'</span>'+l.length+(l.length==1?' song':' songs')+'</div>'+(on?'<div style="text-align:left">'+l.map(x=>'<div data-song="'+L.indexOf(x)+'">'+sRow(x.d,cPic(x.u,'40px'))+'</div>').join('')+'</div>':'')+'</div>'}})},
  tap(id,j){if(this.tab){if(j!==null&&j!==undefined)cvView(L[j]);else{this.sel.add(id);cvDraw()}}else{const x=L.find(y=>y.id==id);if(x)cvView(x)}},
  bar(){const b=[['Remove','bc',drop]];if(!this.tab)b.push(['Permanently remove','bsv',async()=>{const ds=chosen().map(x=>x.d);await api('/api/tag',{tag:'nc',on:1,paths:ds.map(d=>d.p)});ds.forEach(d=>d.nc=true);drop()}]);return b},
  foot:()=>[['Cancel','bc',cvClose],['Next','bsv',()=>cvApply(L.slice())]]})}
async function cvApply(L){const tk=++srchTok;cvClose();let ok=0,done=0,n=0;const show=()=>{pop('<div style="font-size:18px">Adding covers</div><div style="margin:18px 0 6px;font-size:13px;color:var(--muted)">'+Math.round(100*done/L.length)+'%</div><div style="font-size:13px;color:var(--muted)">Tap outside this box to stop.</div>');srchOn=true};show();
 const work=async()=>{while(n<L.length&&tk===srchTok){const x=L[n++];try{const r=await api('/api/cover',{path:x.d.p,url:x.u});if(r.ok)ok++}catch(e){}done++;if(tk===srchTok)show()}};
 await Promise.all(Array.from({length:4},work));srchOn=false;md.style.display='none';artV=Date.now();await load();if(page)rp();toast(ok+(ok==1?' cover added':' covers added'))}
/* release dates: check and correct before they are written */
function dateSheet(L){const found=()=>L.filter(x=>x.y),miss=()=>L.filter(x=>!x.y);
 const ask=xs=>{pop('<div style="font-size:18px;font-weight:500;margin-bottom:6px">'+esc(xs.length==1?D[xs[0].i].t:xs.length+' songs')+'</div><div class="nt">Year, or full date as 2024-05-17</div><input class="in" id="dtv" inputmode="numeric" autocomplete="off" value="'+esc(xs.length==1?xs[0].y||'':'')+'"><div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="dtc" style="flex:1">Cancel</button><button class="bsv" id="dts" style="flex:1">Save</button></div>',()=>{$('dtc').onclick=()=>{md.style.display='none'};$('dts').onclick=()=>{const v=$('dtv').value.trim();if(v&&!/^(19|20)\d\d(-\d\d(-\d\d)?)?$/.test(v)){toast('Write it like 2024 or 2024-05-17');return}xs.forEach(x=>x.y=v);md.style.display='none';SH.sel.clear();cvDraw()}})};
 sheet({tabs:()=>['Found ('+found().length+')','Not found ('+miss().length+')'],
  items(){return(this.tab?miss():found()).map(x=>({id:'i'+x.i,html:sRow(D[x.i],tl(0,D[x.i].p),x.y?'<div style="font-size:13px;color:var(--accent)">'+esc(x.y)+'</div>':'')}))},
  tap(id){ask(L.filter(x=>'i'+x.i==id))},
  bar(){return[['Edit date','bsv',()=>ask(L.filter(x=>this.sel.has('i'+x.i)))]]},
  foot:()=>[['Cancel','bc',cvClose],['Save','bsv',async()=>{const S=found().map(x=>{const d=D[x.i];d.y=x.y;return d});cvClose();if(!S.length||!await persist(S))return;await dateMark(S);toast(S.length+(S.length==1?' song':' songs')+' updated');render();if(page)rp()}]]})}
/* the three hidden tags, from Advanced settings */
const TAGS=[['ren','Renamed',d=>d.ma=='1'],['dm','Date updated',d=>d.dm],['nc','No cover search',d=>d.nc]];
function tagSheet([key,name,has]){const L=()=>D.filter(d=>!d.rn&&d.p&&has(d));if(!L().length){toast('No song has this tag');return}md.style.display='none';
 const strip=async S=>{const paths=S.map(d=>d.p);const r=key=='ren'?await api('/api/set_renamed',{paths,yes:false}):await api('/api/tag',{tag:key,on:0,paths});if(r.error){toast(r.error);return}await load();if(!SH)return;SH.sel.clear();L().length?cvDraw():cvClose();if(page)rp();else render()};
 sheet({tabs:()=>[name+' ('+L().length+')'],items:()=>L().map(d=>({id:'p'+D.indexOf(d),html:sRow(d,tl(0,d.p))})),tap(){},
  bar(){return[['Remove tag','bsv',()=>strip(L().filter(d=>this.sel.has('p'+D.indexOf(d))))]]},
  foot:()=>[['Close','bc',cvClose],['Remove from all','bsv',()=>{pop('<div style="margin-bottom:16px">Remove the tag "'+name+'" from '+L().length+' songs?</div><div style="display:flex;gap:10px"><button class="bc" id="tgc" style="flex:1">Cancel</button><button class="bsv" id="tgy" style="flex:1">Remove</button></div>',()=>{$('tgc').onclick=()=>{md.style.display='none'};$('tgy').onclick=()=>{md.style.display='none';strip(L())}})}]]})}
/* tap any song photo to change it */
let askT=0;
let askEl=null;document.addEventListener('pointerdown',e=>{const x=e.target.closest('#pimg,.cv,#be_img');if(x)askEl=x},true);
function askPhoto(cb){if($('askp')||Date.now()-askT<400)return;const r=askEl&&askEl.isConnected?askEl.getBoundingClientRect():null,big=!!r,w=big?r.width:Math.min(innerWidth*.72,300),h=big?r.height:w,x=big?r.left:(innerWidth-w)/2,y=big?r.top:(innerHeight-h)/2,m=askEl&&askEl.querySelector('img');
 const o=document.createElement('div');o.id='askp';o.style.cssText='position:fixed;inset:0;z-index:90';
 o.innerHTML='<div style="position:absolute;left:'+x+'px;top:'+y+'px;width:'+w+'px;height:'+h+'px;border-radius:18px;overflow:hidden;background:var(--tile)">'+(m?'<img src="'+esc(m.getAttribute('src'))+'" style="width:100%;height:100%;object-fit:cover">':'')+'<div style="position:absolute;inset:0;background:rgba(20,22,28,.55);display:flex;align-items:center;justify-content:center;gap:8px;padding:0 7%"><button class="bsv" style="flex:1;margin:0;padding:0;height:40px;font-size:14px;border:0;background:#a9676e;color:#fff">Remove</button><button class="bsv" style="flex:1;margin:0;padding:0;height:40px;font-size:14px;border:0">Upload</button></div></div>';
 document.body.appendChild(o);const[rm,up]=o.querySelectorAll('button'),shut=()=>{askT=Date.now();o.remove()};
 o.onclick=e=>{e.stopPropagation();if(e.target===rm){shut();cb('')}else if(e.target===up){shut();pickPhoto(cb)}else if(!e.target.closest('#askp>div'))shut()}}
async function setPhotos(L,url,album){let n=0;for(const d of L){const r=await api('/api/cover',{path:d.p,data:url.split(',')[1]||'',album:album?1:0});if(r&&r.ok)n++}artV=Date.now();await load();if(page)rp();toast(n==L.length?(url?(n==1?'Photo changed':n+' photos changed'):(n==1?'Photo removed':n+' photos removed')):(L.length-n)+' photos could not be changed')}
document.addEventListener('click',e=>{const el=e.target.closest('#pimg,.cv');if(el&&el.classList.contains('cv')){if(!page||page.k!='al'||asel.size||plong)return;e.stopPropagation();const L=D.filter(d=>!d.rn&&d.al===page.n);askPhoto(async u=>{if(L.length)await api('/api/oldcover',{path:L[0].p});await setPhotos(L,u,!u)});return}if(!el)return;const d=D[cur];if(!d||!d.p)return;e.stopPropagation();e.preventDefault();askPhoto(async u=>{await setPhotos([d],u);if(open()&&cur>=0&&D[cur])openP(cur)})},true);
/* bulk edit: laid out like the song page, in the middle of the screen */
function bulkEdit(){const L=[...msel].filter(i=>D[i]&&!D[i].rn);if(!L.length)return;let photo=null;const same=k=>L.every(i=>(D[i][k]||'')===(D[L[0]][k]||''))?(D[L[0]][k]||''):'',was={a:same('a'),al:same('al')||(L.some(i=>D[i].al)?'Multiple albums':''),g:same('g'),y:same('y')};
 const fld=(k,lb)=>'<div class="k">'+lb+'</div><div class="v" id="be_'+k+'" contenteditable="true">'+esc(was[k])+'</div>';
 pop('<div style="max-height:72vh;overflow-y:auto"><div id="be_img" class="pa" role="button" aria-label="Change photo" style="margin:0 auto;cursor:pointer">'+ic('music',48)+img(D[L[0]].p||D[L[0]].ap)+'</div><div class="v tl" style="text-align:center">'+esc(L.length==1?D[L[0]].t:L.length+' songs')+'</div>'+fld('a','Artist')+fld('al','Album')+fld('g','Genre')+fld('y','Year')+'<div class="k">Renamed</div><div class="v" id="be_r" style="cursor:pointer">'+(L.every(i=>D[i].ma=='1')?'Yes':L.every(i=>D[i].ma!='1')?'No':'Mixed')+'</div><div style="font-size:12px;color:var(--muted);margin-top:10px">Clearing a filled box removes that detail (not the artist).</div></div><div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="be_c" style="flex:1">Cancel</button><button class="bsv" id="be_s" style="flex:1">Save changes</button></div>',()=>{$('be_c').onclick=()=>{md.style.display='none'};let ren=null;$('be_r').onclick=()=>{ren=$('be_r').textContent!='Yes';$('be_r').textContent=ren?'Yes':'No'};
  $('be_img').onclick=e=>{e.stopPropagation();askPhoto(u=>{photo=u;$('be_img').innerHTML=u?'<img src="'+u+'">':ic('music',48)})};
  $('be_s').onclick=async()=>{const val=k=>{const t=$('be_'+k).textContent.trim();return t===was[k]?'':t||null};const v={a:val('a'),al:val('al'),g:val('g'),y:val('y')&&val('y').replace(/\D/g,'').slice(0,4),ren};if(v.y===undefined)v.y='';if(v.a===null)v.a='';const songs=L.map(i=>D[i]);
   const done=async(md2)=>{await bulkApply(L,v,md2);if(photo!==null)await setPhotos(songs,photo)};
   if(!v.a&&v.al===''&&v.g===''&&!v.y&&v.y!==null&&ren===null){md.style.display='none';if(photo!==null){exitMs();await setPhotos(songs,photo)}return}
   const multi=v.a&&L.filter(i=>{const P=tparts(D[i].t);return P.list.length>1&&nz(P.list[0])!==nz(v.a)}).length;
   if(!multi){done('rep');return}
   pop('<div style="font-size:18px;font-weight:500">Songs with more than one artist</div><div style="font-size:14px;color:var(--muted);margin:10px 0 16px;line-height:1.45">'+multi+(multi==1?' of these songs has':' of these songs have')+' other artists too. What should happen to the artist that is first now?</div><button class="bsv" id="bf1" style="width:100%;margin-bottom:10px;flex:none">Replace it with '+esc(v.a)+'</button><button class="bt" id="bf2" style="width:100%;margin-bottom:10px;flex:none">Keep it as a second artist</button><button class="bc" id="bf3" style="width:100%;flex:none">Cancel</button>',()=>{$('bf1').onclick=()=>done('rep');$('bf2').onclick=()=>done('add');$('bf3').onclick=()=>{md.style.display='none'}})}})}
async function bulkApply(L,v,mode){md.style.display='none';const ch=[];L.forEach(i=>{const d=D[i];let c=false;
 if(v.a){const P=tparts(d.t),b=P.list.length?P.list.slice():(d.a?[d.a]:[]),j=b.findIndex(x=>nz(x)==nz(v.a));let Ls;if(j==0)Ls=b;else if(j>0){Ls=b.slice();Ls[0]=b[j];Ls[j]=b[0]}else if(mode=='add'||!b.length)Ls=[v.a].concat(b);else{Ls=b.slice();Ls[0]=v.a}
  const nt=P.head+' - '+Ls.join(', ');if(nt!==d.t||Ls[0]!==d.a){d.t=nt;d.a=Ls[0];c=true}}
 ['al','g','y'].forEach(k=>{if((v[k]||v[k]===null)&&d[k]!==(v[k]||'')){d[k]=v[k]||'';c=true}});if(c)ch.push(d)});
 const n=L.length,songs=L.map(i=>D[i]);UG=undoId();const id=UG;let did=ch.length>0;
 try{if(!await persist(ch))return;
  if(v.ren!==null&&v.ren!==undefined){const set=songs.filter(d=>(d.ma=='1')!==v.ren);if(set.length){const r=await api('/api/set_renamed',{paths:set.map(d=>d.p),yes:v.ren});if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}set.forEach(d=>d.ma=v.ren?'1':'');did=true}}
 }finally{UG=null;if(did)undoStep(id)}
 exitMs();toast(n+(n==1?' song':' songs')+' updated')}
function exitMs(){msOn=false;msel.clear();asel.clear();mb.style.display='none';fabU();render();if(page){if(page.k=='al'&&!D.some(d=>!d.rn&&d.al===page.n)){page=page.prev||null;renderPage()}else rp()}}
function plsHtml(bk){const rows=PL.length?PL.map(p=>{const n=p.songs.length,sg=p.songs.map((e,pos)=>{const i=entIdx(e);return'<div class="tk"><div class="nm" style="width:34px">'+(pos+1)+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:16px">'+esc(i>=0?D[i].t:entName(e))+'</div></div></div>'}).join('');return'<div class="ab2"><div class="r" style="flex-direction:column;align-items:center;justify-content:center;gap:0;padding:12px 10px"><div class="art xl">'+ic('music',36)+img(plCover(p))+'</div><div class="an" style="padding:8px 0 0;font-size:18px;text-align:center">'+esc(p.name)+'</div><div class="aa" style="margin:2px 0 0;font-size:12px;text-align:center">'+n+(n==1?' song':' songs')+'</div></div>'+sg+'</div><div style="height:22px"></div>'}).join(''):PLEMPTY;return'<div class="hd">'+bk+'<div class="pt">Playlists</div></div><div class="pl" style="padding:0 10px">'+rows+'<div style="height:100px"></div></div>'}
function msRow(r,i){const on=msel.has(i);r.classList.toggle('sel',on);const a=r.querySelector('.art');if(a){a.classList.toggle('on',on);let k=a.querySelector('.tk2');if(on&&!k){k=document.createElement('span');k.className='tk2';k.innerHTML=ic('check',26);a.appendChild(k)}else if(!on&&k)k.remove()}}
function cntMs(){$('cnt').textContent=msel.size+(msel.size==1?' song selected':' songs selected')}
function enterMs(i){const was=open();if(was){discard();pn.style.display='none'}msOn=true;msel=new Set([i]);mb.style.display='flex';fabU();const r=!was&&tab==0?ls.querySelector('.r[data-i="'+i+'"]'):null;if(r){msRow(r,i);cntMs()}else render()}
const firstP=L=>{const d=L.map(i=>D[i]).find(d=>d.p);return d?d.p:''};
function albumRow(a,L){const y=L.map(i=>D[i].y).find(Boolean)||'Unknown';return'<div class="ab" data-al="'+encodeURIComponent(a||'')+'" style="cursor:pointer"><div class="art big">'+ic('music',30)+img(firstP(L))+'</div><div><div class="t wrap" style="font-size:18px">'+esc(a||'Unknown album')+'</div><div class="s" style="font-size:15px">'+esc(y)+'</div></div></div>'}
function trk(i,sa){return'<div class="tk'+((open()&&i===cur)||asel.has(i)?' sel':'')+'" data-i="'+i+'"><div class="nm">'+num(i)+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:17px">'+esc(get(i,'t'))+'</div>'+(sa?'<div class="s" style="font-size:15px">'+esc(D[i].a)+'</div>':'')+'</div><div class="du">'+esc(D[i].len)+'</div></div>'}
function pkKind(){const mo=page.mode;if(mo=='simseed'||mo=='simpick')return's';if(mo=='plnew'||mo=='pladd')return['s','r'][page.sub];if(mo=='albums')return'a';if(mo=='to'||mo=='alb')return's';return page.sub==1?'a':'s'}
function fillPk(){if(page.k!='pk')return fillSimple();const l=$('pkl'),st=l.scrollTop,kd=pkKind();let a;
if(kd=='a')a=albs().map(o=>({t:o.n,s:o.s,p:o.p}));else if(kd=='r')a=artists();else if(kd=='p')a=plRows();
else{a=D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn);if(page.only)a=a.filter(x=>page.only.has(x.i));if(page.mode=='alb'&&page.art)a=a.filter(x=>D[x.i].a===page.art||page.sel.has(x.i));if(page.mode=='add'||page.mode=='pladd'){const ex=new Set(page.prev.rows.map(r=>r.i));a=a.filter(x=>!ex.has(x.i))}}
const base0=a;a=ord(flt(a,page.q),page.m);const dyl=page.q?ord(fz(base0,page.q),page.m).filter(x=>!x.gap).map(x=>({...x,dym:1})):[];if(dyl.length)a=a.concat([{dymHead:1,first:!a.length}],dyl);
l.innerHTML=a.map(x=>{if(x.dymHead)return(x.first?'':'<div style="height:60px"></div><div style="border-top:1px solid var(--separator);margin:0 6px"></div><div style="height:60px"></div>')+'<div style="color:var(--muted);font-size:13px;padding:0 6px 8px">Did you mean this?</div>';if(x.gap)return x.head?dHead(x):'<div style="height:120px"></div>';if(kd=='a')return albBlock(x.t,alIds(x.t))+'<div style="height:22px"></div>';let on,att,sub,p;
if(kd=='a'){on=allSel(alIds(x.t));att='data-a="'+encodeURIComponent(x.t)+'"';sub=x.s;p=x.p}else if(kd=='r'){on=allSel(arIds(x.t));att='data-pkar="'+encodeURIComponent(x.t)+'"';sub=x.s;p=x.p}else if(kd=='p'){on=page.selP.has(x.t);att='data-pkpl="'+encodeURIComponent(x.t)+'"';sub=x.s;p=x.p}else{on=page.sel.has(x.i);att='data-p="'+x.i+'"';sub=D[x.i].a;p=D[x.i].p}
return'<div class="r'+(on?' sel':'')+'" '+att+'>'+tl(on,p)+'<div style="min-width:0"><div class="t'+(kd=='a'?' wrap':'')+'">'+esc(x.t)+'</div><div class="s">'+esc(sub)+'</div></div></div>'}).join('')+'<div style="height:100px"></div>';l.scrollTop=st;lmap=null;$('pc2').textContent=a.filter(x=>!x.gap&&!x.dymHead&&!x.dym).length+{s:' songs',a:' albums',r:' artists',p:' playlists'}[kd]}
function renderPage(){const k=page&&page.k;chkSync();if(k!='ms')alPick.clear();hideBar();stgBar();rb.style.display=k=='rn'&&!ps.size?'flex':'none';$('pk').style.display=k=='rn'&&ps.size?'flex':'none';$('pkn').textContent=ps.size+' selected';$('pka').style.display=k=='rn'&&ps.size==1?'':'none';xb.style.display=(k=='du'&&page.gr.length||k=='tr'&&page.sel.size||k=='pk'||k=='ed'||k=='ped'||k=='dt'||(k=='mg'&&(!page.mode||page.mode=='merge'))||(k=='ms'&&(page.sel.size||page.selA.size)))?'flex':'none';if(k=='mg')$('xn').textContent='Next';if(k=='dt')$('xn').textContent='Continue';if(k=='du')$('xn').textContent='Merge';if(k=='tr')$('xn').textContent='Recover ('+page.sel.size+')';if(k=='ms')$('xn').textContent='Next';$('eb').style.display=k=='pll'&&page.mode=='export'&&page.psel.size?'flex':'none';if(k=='pll')$('ebn').textContent=page.psel.size+' selected';fabU();if(!page){pg.style.display='none';return}const ids=D.map((d,i)=>i),bk='<div class="bk" id="bk" role="button" aria-label="Back">'+ic('go-back',28)+'</div>';let h;
if(k=='pl'||k=='pll'||k=='ped'){h=plPage(k,bk)}
else if(k=='tr'){h='<div class="hd">'+bk+'<div class="pt">Trash</div></div><div class="pl" style="padding:0 10px"><div class="nt" style="margin:0 8px 14px">Songs stay here for 15 days and are then deleted for good. Tick the songs you want back and press Recover. They return to their folder as songs that still need renaming.</div>'+(page.items.length?page.items.map(x=>'<div class="r" data-tr="'+encodeURIComponent(x.name)+'" style="gap:12px"><div class="dck'+(page.sel.has(x.name)?' on':'')+'">'+(page.sel.has(x.name)?ic('check',16):'')+'</div><div style="min-width:0;flex:1"><div class="t f-song">'+esc(x.title)+'</div><div class="s f-artist">'+esc(x.artist)+'</div></div><div style="font-size:12px;color:var(--muted);white-space:nowrap;padding-right:6px">'+x.days+(x.days==1?' day left':' days left')+'</div></div>').join(''):'<div style="padding:24px 12px;color:var(--muted);font-size:14px">The Trash is empty.</div>')+'<div style="height:100px"></div></div>'}
else if(k=='du'){const G=page.gr,rowM=(i,c)=>'<div class="r'+(c?'':' dso')+'" '+(c?'data-dm="':'data-do="')+(c?'':'')+c+'" style="gap:10px;cursor:pointer">'+tl(0,D[i].p)+'<div style="min-width:0;flex:1"><div class="t f-song">'+esc(D[i].t)+'</div><div class="s f-artist">'+esc(D[i].a||'')+(D[i].al?' · '+esc(D[i].al):'')+'</div></div></div>';const nR=G.filter(g=>g.rel).length;h='<div class="hd">'+bk+'<div class="pt">Duplicates ('+(G.length-nR)+(nR?' + '+nR+' related':'')+')</div>'+(page.sel.size?'<div id="dxr" role="button" aria-label="Remove from the list" style="margin-left:auto;width:40px;height:40px;border-radius:50%;background:#ff5c5c;display:flex;align-items:center;justify-content:center;color:var(--background);cursor:pointer">'+ic('minus',22)+'</div>':'')+'</div><div class="pl" style="padding:0 10px"><div class="nt" style="margin:0 8px 14px">The best copy of each song is on top. Tick the pairs you do not want to merge and press the red minus to take them off the list. Merge keeps the top song, gives it the tags it lacks and moves the others to the Trash.</div>'+G.map((g,n)=>(g.rel&&(n==0||!G[n-1].rel)?'<div style="height:30px"></div><div style="border-top:1px solid var(--separator);margin:0 6px"></div><div class="nt" style="margin:18px 8px 14px">Possibly the same song. These look alike but something is different (an artist is missing, a typo, a slightly different length). Look at them before you merge: tick the ones that are not the same and take them off the list.</div>':'')+'<div class="dg"><div style="display:flex;align-items:center;gap:6px"><div style="flex:1;min-width:0">'+rowM(g.m,n+'" data-dmi="'+g.m)+'</div><div class="dck'+(page.sel.has(n)?' on':'')+'" data-gs="'+n+'" style="margin-right:8px">'+(page.sel.has(n)?ic('check',16):'')+'</div></div>'+g.o.map(i=>rowM(i,0).replace('data-do="0"','data-do="'+n+':'+i+'"')).join('')+'</div>').join('')+'<div style="height:100px"></div></div>'}
else if(k=='dt'){const L=page.rt?page.un:page.ch,rowD=x=>{const d=D[x.i];return'<div class="r" style="cursor:default">'+tl(0,d.p)+'<div style="min-width:0;flex:1"><div class="t">'+esc(d.t)+'</div><div class="s">'+esc(d.a||'')+'</div></div>'+(x.y?'<div style="text-align:right;font-size:13px;white-space:nowrap;padding-right:6px"><div style="color:var(--muted)">'+(x.old||'none')+'</div><div style="color:var(--accent)">&rarr; '+x.y+'</div></div>':'')+'</div>'};h='<div class="hd" style="justify-content:center;padding-bottom:0"><div class="tabs sm" style="padding:0"><span data-dtt="0" class="'+(page.rt?'':'on')+'">Changed ('+page.ch.length+')</span><span data-dtt="1" class="'+(page.rt?'on':'')+'">Not changed ('+page.un.length+')</span></div></div><div class="pl" style="padding:8px 10px">'+(L.length?L.map(rowD).join(''):'<div style="padding:24px 12px;color:var(--muted);font-size:14px">'+(page.rt?'Every song got a date.':'No dates were found.')+'</div>')+'<div style="height:100px"></div></div>'}
else if(k=='rn'){h='<div class="hd" style="justify-content:center;padding-bottom:0"><div class="tabs sm" style="padding:0"><span data-rt="0" class="'+(page.rt?'':'on')+'">Renamed songs</span><span data-rt="1" class="'+(page.rt?'on':'')+'">To review ('+(()=>{const g=revRows();return g.fail.length+g.tg.length})()+')</span></div></div>'+(page.rt?'':'<div class="srt"><span id="rcnt">'+ids.filter(i=>D[i].rn).length+(ids.filter(i=>D[i].rn).length==1?' song':' songs')+'</span><button id="psb" style="margin-left:auto">'+ic('sort',16)+'<span id="psl">'+NM[page.m]+'</span></button></div>')+'<div class="pl" id="pkl" style="padding:0 10px">'+(page.rt?rnReview():(()=>{const rr=ids.filter(i=>D[i].rn),so=a=>ord(a.map(i=>({t:D[i].t,i})),page.m).map(x=>x.gap?x:x.i),LR=x=>x.gap?(x.head?dHead(x):'<div style="height:120px"></div>'):rowH(x),nw=so(rr.filter(i=>!D[i].rc&&!D[i].web)),rcs=so(rr.filter(i=>D[i].rc)),wbs=so(rr.filter(i=>D[i].web&&!D[i].rc));if(!rr.length)return'<div style="padding:24px 12px;color:var(--muted);font-size:14px;line-height:1.5">No songs need renaming.</div>';return nw.map(LR).join('')+(nw.length&&rcs.length?'<div style="height:60px"></div><div style="border-top:1px solid var(--separator);margin:0 6px"></div><div style="height:60px"></div>':'')+rcs.map(LR).join('')+(wbs.length?'<div style="height:120px"></div><div style="font-size:13px;color:var(--muted);letter-spacing:.04em;text-transform:uppercase;padding:0 8px 12px">Songs found online</div>'+wbs.map(LR).join(''):'')})())+'<div style="height:100px"></div></div>'}
else if(k=='pk'){$('xn').textContent=page.mode=='pladd'||page.mode=='simpick'?'Add':page.mode=='simseed'?'Search':page.target!==undefined?'Save':'Next';const so=page.mode=='to'||page.mode=='alb',hd=page.mode=='simseed'?'<div class="pt">Find songs similar to…</div>':page.mode=='simpick'?'<div class="pt">Similar songs</div>':PLM()?'<div class="tabs" style="padding:0">'+['Songs','Artists'].map((n,j)=>'<span data-sub="'+j+'" class="'+(page.sub==j?'on':'')+'">'+n+'</span>').join('')+'</div>':page.mode=='albums'?'<div class="pt">Albums</div>':so?'<div class="pt">Songs</div>':'<div class="tabs" style="padding:0"><span data-sub="0" class="'+(page.sub==0?'on':'')+'">Songs</span><span data-sub="1" class="'+(page.sub==1?'on':'')+'">Albums</span></div>';h=page.open?'<div class="hd ov">'+bk+'</div><div class="pl ov" id="pkl" style="padding:64px 10px 0"></div>':'<div class="hd" style="justify-content:center;padding-bottom:0">'+(page.mode=='alb'&&page.art?bk:'')+hd+'</div>'+SR(page.q,'pq')+(page.mode=='alb'&&page.art?'<div style="padding:2px 14px 8px"><button class="bt" id="noart" style="display:inline-flex;align-items:center;gap:8px;flex:none;padding:7px 14px">'+esc(page.art)+ic('x',12,'currentColor')+'</button></div>':'')+'<div class="srt"><button id="psb">'+ic('sort',16)+'<span id="psl">'+NM[page.m]+'</span></button><span style="margin-left:auto" id="pc2"></span></div><div class="pl" id="pkl" style="padding:0 10px"></div>'}
else if(k=='pa'){h=simpleHd(bk,'Choose an artist')}
else if(k=='mg'){h=simpleHd(bk,page.mode=='miss'?'Missing songs: choose an artist':page.mode=='auto'?'Auto create: choose an artist':'Merge artists')}
else if(k=='ms'){h=msHtml(bk)}
else if(k=='pls'){h=plsHtml(bk)}
else if(k=='upl'){h='<div class="hd">'+bk+'<div class="pt">Update albums</div></div><div class="pl" style="padding:0 10px">'+(page.list.length?page.list.map(x=>'<div class="dr" data-aln="'+encodeURIComponent(x.n)+'" style="cursor:pointer">'+tl(0,x.p)+'<div style="min-width:0;flex:1"><div class="t">'+esc(x.n)+'</div><div class="s">'+x.k+(x.k==1?' song can be added':' songs can be added')+'</div></div><span style="width:12px;height:12px;border-radius:50%;background:var(--accent);margin-right:8px"></span></div>').join(''):'<div style="padding:24px 12px;color:var(--muted);font-size:14px">No album needs updating.</div>')+'<div style="height:100px"></div></div>'}
else if(k=='el'){h=simpleHd(bk,'Albums')}
else if(k=='ed'){$('xn').textContent='Save';const T=page.tags,cp=page.photo||firstP(page.rows.map(r=>r.i));h='<div class="pl" style="padding:14px 18px 0">'+(page.isNew?'':'<div style="position:relative;height:0;z-index:2"><div id="delAlb" role="button" aria-label="Delete album" style="position:absolute;right:0;top:0;width:40px;height:40px;border-radius:50%;background:#ff5c5c;display:flex;align-items:center;justify-content:center;color:var(--background);cursor:pointer"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg></div></div>')+'<div class="cv" id="cvr">'+ic('music',56)+img(cp)+'</div><div class="v tl" style="text-align:center;font-size:22px" data-ed="name">'+esc(page.name)+'</div>'+[['Artist','a'],['Genre','g'],['Year','y']].map(x=>'<div class="k">'+x[0]+'</div><div class="v" data-ed="'+x[1]+'">'+esc(T[x[1]])+'</div>').join('')+'<div class="k" style="margin-top:22px">Songs</div><div style="display:flex;padding:8px 0;font-size:12px;color:var(--muted)"><div class="nm" style="width:48px;font-size:12px">No</div><div>Title</div></div><div id="rows">'+page.rows.map(r=>'<div class="er" data-k="'+r.k+'" style="display:flex;align-items:center;gap:6px;padding:8px 0;border-radius:10px"><div class="v nm" style="width:48px;font-size:15px" data-ed="n'+r.k+'">'+esc(r.num)+'</div><div class="v" style="flex:1" data-ed="t'+r.k+'">'+esc(r.t)+'</div></div>').join('')+'</div><div style="display:flex;justify-content:center;padding:14px"><div id="addS" role="button" aria-label="Add songs" style="width:44px;height:44px;border-radius:50%;background:var(--tile);display:flex;align-items:center;justify-content:center;color:var(--icons);cursor:pointer">'+ic('plus',24)+'</div></div><div style="height:90px"></div></div>'}
else{h='<div class="hd ov">'+bk;
if(k=='ar'){const mine=new Set(songsOf(page.n)),L=ids.filter(i=>mine.has(i)),als=[...new Set(L.map(i=>D[i].al))];h+='</div><div class="pl ov"><div class="pt" id="arn" style="padding:0 16px 8px'+(page.n!=='Unknown'?';cursor:pointer':'')+'">'+esc(page.n)+'</div><div id="aprog" style="padding:0 16px 14px"></div>';const loose=i=>!(D[i].al||'').trim()||/^unknown$/i.test(D[i].al.trim()),named=als.filter(a=>a&&!/^unknown$/i.test(String(a).trim())),lo=L.filter(loose);if(page.first)named.sort((x,y)=>page.first.includes(y)-page.first.includes(x));named.forEach(a=>{const S=L.filter(i=>D[i].al===a).sort((x,y)=>(+D[x].tr||999)-(+D[y].tr||999));h+=albumRow(a,S)+S.map(i=>trk(i,0)).join('')});if(lo.length){if(named.length)h+='<div style="height:28px"></div><div style="border-top:1px solid var(--separator);margin:0 6px"></div><div style="height:28px"></div>';h+=lo.map(i=>trk(i,0)).join('')}h+='<div style="height:90px"></div></div>'}
else{const L=ids.filter(i=>!D[i].rn&&D[i].al===page.n).sort((x,y)=>(+D[x].tr||99)-(+D[y].tr||99)),tot=L.reduce((s,i)=>s+sec(D[i].len),0),y=L.map(i=>D[i].y).find(Boolean);h+=(asel.size?'<div id="rmv" role="button" aria-label="Remove from album" style="margin-left:auto;width:40px;height:40px;border-radius:50%;background:#ff5c5c;display:flex;align-items:center;justify-content:center;color:var(--background);cursor:pointer">'+ic('minus',22)+'</div>':'')+'</div><div class="pl ov">'+''+'<div class="cv">'+ic('music',56)+img(firstP(L))+'</div><div class="an">'+esc(page.n||'Unknown album')+'</div><div class="aa">'+esc([...new Set(L.map(i=>D[i].a))].join(', '))+'</div><div class="aa">'+(y?y+' | ':'')+fmt(tot)+'</div><div style="height:14px"></div>'+L.map(i=>({n:+D[i].tr||99,h:trk(i,1)})).concat(PEND.filter(w=>w.album&&skel(w.album)==skel(page.n)&&!L.some(i=>sameT(D[i].t,w.title))).map(w=>({n:w.track||98,h:'<div class="tk" data-ow="'+encodeURIComponent(w.title)+'|'+encodeURIComponent(w.artist||'')+'" style="cursor:pointer"><div class="nm" style="color:var(--not-downloaded)">'+(w.track||'')+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:17px;color:var(--not-downloaded)">'+esc(w.title)+'</div><div class="s" style="font-size:14px">Waiting for the download</div></div><span style="color:var(--muted);display:flex;padding-right:10px">'+ic('download',22)+'</span></div>'}))).concat([...(page.stg||[])].map(([d,m])=>({n:+m.tr||99,h:upRow(+m.tr,baseT(d.t),D.indexOf(d),page.n,m.y)}))).sort((x,y)=>x.n-y.n).map(x=>x.h).join('')+(page.n?albPlusHtml():'')+'<div style="height:90px"></div></div>'}}
pg.innerHTML=h;pg.style.display='flex';if(k=='pk'||k=='pa'||k=='mg'||k=='el'||k=='pll')page.open?fillDetail():fillPk();if(page._sy){const y=page._sy;delete page._sy;pg.querySelectorAll('.pl').forEach((e,j)=>e.scrollTop=y[j]||0)}}
function rp(){const p=pg.querySelector('.pl'),s=p?p.scrollTop:0;renderPage();const n=pg.querySelector('.pl');if(n)n.scrollTop=s}
function go(p){if(p.q===undefined)p.q='';if(p.m===undefined)p.m=0;if(page)page._sy=[...pg.querySelectorAll('.pl')].map(e=>e.scrollTop);p.prev=page;page=p;mn.style.display='none';renderPage()}
function sync(){bar.style.display=Object.keys(pend).length?'flex':'none';mn.style.display='none'}
function stash(){if(cur>=0&&D[cur]&&(D[cur].rn||page&&page.k=='rn')){if(Object.keys(pend).length)D[cur].dr={...pend};else delete D[cur].dr}}
function discard(real){if(real){if(cur>=0&&D[cur])delete D[cur].dr}else if(open())stash();pend={};sync()}
function chkSync(){if(page&&page.chk&&!D.some(d=>d.dr))page.chk=0;$('rs').textContent=page&&page.chk?'Save all changes':(page&&page.retry?'Try again':'Save')}
function closeP(){dupC=null;discard();pn.style.display='none';render();if(page)rp()}
function pick(i){if(open()&&i===cur){closeP();return}if(open())discard();openP(i)}
async function persist(list,noUndo){const ch=(list||D).filter(d=>d.p&&d._o&&['t','a','al','g','y','tr'].some(k=>d[k]!==d._o[k]));if(!ch.length)return true;const dated=ch.filter(d=>goodY(d.y)&&d.al===d._o.al&&(d.y!==d._o.y||d.dm));setTimeout(()=>{if(dated.length)dateMark(dated)},1500);const r=await api('/api/tags_bulk',{items:ch.map(d=>({path:d.p,tags:{title:d.t,artist:d.a,album:d.al,albumartist:d.al?d.a:'',genre:d.g,year:d.y,track:d.tr}}))});if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return false}ch.forEach(d=>{if(r.moved&&r.moved[d.p])d.p=r.moved[d.p]});if(!UG&&!noUndo)undoPush(ch);PCT.clear();const moved=UG||noUndo||NOCOVER?[]:ch.filter(d=>d.al&&d.al!==d._o.al);ch.forEach(d=>d._o=snap(d));if(moved.length)coverFor(moved);return true}
const UNDO=(()=>{try{return JSON.parse(localStorage.getItem('retag_undo')||'[]').slice(-5)}catch(e){return[]}})();
const undoSave=()=>{try{localStorage.setItem('retag_undo',JSON.stringify(UNDO))}catch(e){}};
function undoPush(ch){UNDO.push({k:'t',L:ch.map(d=>({p:d.p,v:Object.assign({},d._o)}))});while(UNDO.length>5)UNDO.shift();undoSave()}
async function undoLast(){let u=UNDO.pop();undoSave();if(!u){const r=await api('/api/undo_apply',{});if(r&&!r.error){await load();toast('Undone: renaming');return}toast('Nothing to undo');return}
 if(u.k=='s'){pop('<div style="color:var(--muted)">Undoing…</div>');const r=await api('/api/undo_apply',{});md.style.display='none';if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}UG=null;await load();toast('Undone: '+r.ok+(r.ok==1?' song':' songs')+(r.failed?'. '+r.failed+' could not be put back':''));return}
 const r=await api('/api/tags_bulk',{items:u.L.map(x=>({path:x.p,tags:{title:x.v.t,artist:x.v.a,album:x.v.al,albumartist:x.v.al?x.v.a:'',genre:x.v.g,year:x.v.y,track:x.v.tr}}))});
 if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}
 await load();toast('Undone: '+u.L.length+(u.L.length==1?' song':' songs'));if(page)rp()}
function setArtist(d,name){const p=d.t.lastIndexOf(' - ');if(p>0){const tr=d.t.slice(p+3).split(', ');tr[0]=name;d.t=d.t.slice(0,p)+' - '+tr.join(', ')}else d.t=d.t+' - '+name;d.a=name}
function apply(src,name){const idx=new Set(src.sel);D.forEach((d,i)=>{if(src.selA.has(d.al))idx.add(i)});const als=new Set();idx.forEach(i=>{const x=(D[i].al||'').trim();if(x&&!/^(singles?|unknown)$/i.test(x))als.add(x)});D.forEach((d,i)=>{if(!d.rn&&als.has((d.al||'').trim()))idx.add(i)});const L=[];idx.forEach(i=>{setArtist(D[i],name);L.push(D[i])});return L}
const msg=(c,n)=>c+(c==1?' song':' songs')+' moved to '+n;
async function finish(src,name){const L=apply(src,name);md.style.display='none';await persist(L);if(msOn){msOn=false;msel.clear();mb.style.display='none'}page=null;renderPage();setTab(1);render();toast(msg(L.length,name))}
function pickPhoto(cb){const f=$('fi');f.onchange=e=>{const file=e.target.files[0];e.target.value='';if(!file)return;const rd=new FileReader();rd.onload=()=>cb(String(rd.result));rd.readAsDataURL(file)};f.click()}
async function setCover(p,url){return api('/api/cover',{path:p,data:url.split(',')[1]})}
function newAlbum(){md.style.display='flex';cd.innerHTML='<div style="font-size:18px;font-weight:500">Create new album</div><div style="font-size:13px;color:var(--muted);margin-top:14px">Album title</div><input class="in" id="nm" autocomplete="off"><div id="er" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 8px"></div><div style="display:flex;gap:10px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Next</button></div>';const i=$('nm'),er=$('er');i.focus();$('ac').onclick=()=>{md.style.display='none'};$('ax').onclick=()=>{const v=i.value.trim();if(!v){er.textContent='Enter an album title';return}photoQ(v)}}
function photoQ(name){cd.innerHTML='<div style="font-size:18px;font-weight:500">Add a photo?</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px">Every song in this album will use it.</div><div style="display:flex;gap:10px"><button class="bsv" id="py">Choose from Gallery</button><button class="bt" id="ps">Skip</button></div><button class="bc" id="pc" style="width:100%;margin-top:12px;flex:none">Cancel</button>';$('pc').onclick=()=>{md.style.display='none'};$('ps').onclick=()=>afterPhoto(name,'');$('py').onclick=()=>pickPhoto(c=>afterPhoto(name,c))}
let NEWART='';
function afterPhoto(name,c){md.style.display='none';if(msOn){const s=[...msel];exitMs();openNew(name,c,s)}else go(np({k:'pk',mode:'alb',name,photo:c,art:NEWART}))}
const mk=(i,num)=>({k:++kid,i,t:D[i].t,num,typed:0});
function tagsOf(L){const f=x=>L.map(i=>D[i][x]).find(Boolean)||'';return{a:f('a'),g:f('g'),y:f('y')}}
function openNew(name,photo,ids){go({k:'ed',isNew:1,name,photo,tags:{a:'',g:'',y:''},t0:{a:'',g:'',y:''},rows:ids.map((i,p)=>mk(i,String(p+1)))})}
function openEd(n){const L=D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===n).sort((x,y)=>(+D[x].tr||99)-(+D[y].tr||99)),t=tagsOf(L);go({k:'ed',isNew:0,name:n,photo:'',tags:{...t},t0:{...t},rows:L.map(i=>mk(i,D[i].tr&&D[i].tr!=='0'?D[i].tr:''))})}
async function saveEd(){const p=page,L=[];let art=p.tags.a||p.t0.a;if(!art&&p.rows.length)art=D[p.rows[0].i].a||'';p.rows.forEach(r=>{const d=D[r.i];d.al=p.name;d.tr=/^\d+$/.test(r.num||'')?r.num:'';d.t=r.t;['g','y'].forEach(x=>{if(p.tags[x]!==p.t0[x])d[x]=p.tags[x]});if(art){if(d.a!==art||!/ - /.test(d.t))setArtist(d,art)}else d.a='';L.push(d)});NOCOVER=!!p.photo;const okp=await persist(L);NOCOVER=false;if(!okp)return;if(p.photo){for(const d of L)await setCover(d.p,p.photo);artV=Date.now()}toast('Album saved');if(p.isNew){page=null;renderPage();setTab(2);render();go({k:'al',n:p.name})}else{page=p.prev;page.n=p.name;renderPage();render()}}
function commit(d,v){const p=page;if(d=='name')p.name=v;else if(d in p.tags)p.tags[d]=v;else{const r=p.rows.find(x=>x.k==d.slice(1));if(!r)return;if(d[0]=='t'){r.t=v;r.edited=1}else if(v!==r.num){r.num=v;r.typed=1;if(p.k=='ped'){p.rows.sort((a,b)=>(parseFloat(a.num)||1e9)-(parseFloat(b.num)||1e9)||(b.typed?1:0)-(a.typed?1:0));plRenum(p)}else p.rows.sort((a,b)=>(parseFloat(a.num)||1e9)-(parseFloat(b.num)||1e9));rp()}}}
let noC=0,plong=0,plt=null,pp=[0,0];
pg.onclick=e=>{if(plong){plong=0;return}if(noC)return;if(page&&(page.k=='du'||page.k=='tr')&&pgDupClick(e))return;if(page&&page.k=='ed'&&!page.isNew&&e.target.closest('#delAlb')){delAlbumAsk();return}if(e.target.closest('#rmv')){page.k=='pl'?removeFromPl():removeFromAlbum();return}
if(page&&page.k=='ped'&&plEdClick(e))return;if(page&&page.k=='pk'&&page.mode=='alb'&&page.art){if(e.target.closest('#noart')){page.art='';renderPage();return}if(e.target.closest('#bk')){page=page.prev;renderPage();return}}if(e.target.closest('#bk')&&page&&page.k=='pk'&&page.open){page.open=null;renderPage();return}
if(e.target.closest('#bk')){asel.clear();if(!msOn)mb.style.display='none';page=page.prev||null;renderPage();return}
if(page&&page.k=='ms'){const c=e.target.closest('[data-m]');if(c){msAct(c.dataset.m);return}}
if(page&&page.k=='upl'){const c=e.target.closest('[data-aln]');if(c){go({k:'al',n:decodeURIComponent(c.dataset.aln)});return}}
if(page&&page.k=='al'){if(e.target.closest('#albplus')){albPlus();return}const c=e.target.closest('[data-m2]');if(c){const t=page.po.tracks.find(x=>x.n==+c.dataset.m2);pendAdd({title:t.title,artist:page.pa,album:page.n,track:t.n,year:page.po.year});openGoogle(t.title+' '+page.pa);rp();return}if(e.target.closest('#updbtn')){updApply();return}}
const ow=e.target.closest('[data-ow]');if(ow){const[t,a]=ow.dataset.ow.split('|').map(decodeURIComponent);openGoogle(t+' '+a);return}
const ed=e.target.closest('[data-ed]');if(ed){if(!ed.isContentEditable){ed.contentEditable='true';ed.focus();const r=document.createRange();r.selectNodeContents(ed);r.collapse(false);const s=getSelection();s.removeAllRanges();s.addRange(r)}return}
if(e.target.closest('#cvr')){pickPhoto(c=>{page.photo=c;rp()});return}
if(e.target.closest('#addS')){go(np({k:'pk',mode:'add'}));return}
if(e.target.closest('#psb')){{const n=page.k=='el'||page.k=='rn'||(page.k=='pk'&&'sa'.includes(pkKind()))?4:3;page.m=(page.m+1)%n}$('psl').textContent=NM[page.m];lmap=null;const P0=page;requestAnimationFrame(()=>setTimeout(()=>{if(page!==P0)return;if(page.k=='rn'||page.k=='ms')rp();else fillPk()},0));return}
const s=e.target.closest('[data-sub]');if(s){page.sub=+s.dataset.sub;renderPage();return}
const p=e.target.closest('[data-p]');if(p){const i=+p.dataset.p;if(page.mode=='simseed'&&!page.sel.has(i)){page.sel.clear();page.ord=[]}togSel(page.sel,i,'s:'+i);page.open?fillDetail():fillPk();return}
const a=e.target.closest('[data-a]');if(a){const n=decodeURIComponent(a.dataset.a);page.open={k:'al',n};renderPage();return}
const rtb=e.target.closest('[data-rt]');if(rtb&&page){page.rt=+rtb.dataset.rt;renderPage();return}const dtb=e.target.closest('[data-dtt]');if(dtb&&page&&page.k=='dt'){page.rt=+dtb.dataset.dtt;renderPage();return}
if(e.target.closest('#rtry')){rnRetry();return}
const pall=e.target.closest('[data-pall]');if(pall){togAll(pall.dataset.pall.split(',').filter(Boolean).map(Number));page.open?fillDetail():fillPk();return}
const arn=e.target.closest('#arn');if(arn&&page&&page.k=='ar'&&page.n!=='Unknown'){artNameEdit();return}const pkr=e.target.closest('[data-pkar]');if(pkr){const n=decodeURIComponent(pkr.dataset.pkar);page.open={k:'ar',n};renderPage();return}
const pkp=e.target.closest('[data-pkpl]');if(pkp){const n=decodeURIComponent(pkp.dataset.pkpl);togSel(page.selP,n,'p:'+n);fillPk();return}
const pll=e.target.closest('[data-pll]');if(pll){const n=decodeURIComponent(pll.dataset.pll);if(page.mode=='edit')openPlEd(n);else if(page.psel.size){page.psel.has(n)?page.psel.delete(n):page.psel.add(n);rp()}else plDownload([n]);return}
const mg=e.target.closest('[data-mg]');if(mg){const n=decodeURIComponent(mg.dataset.mg);if(page.mode=='miss'||page.mode=='auto'){discStart(n);return}if(page.sel.has(n))page.sel.delete(n);else{if(page.mode=='miss')page.sel.clear();page.sel.add(n)}fillSimple();return}
const al=e.target.closest('[data-al]');if(al){const n=decodeURIComponent(al.dataset.al);if(page.k=='el')openEd(n);else go({k:'al',n});return}
const r=e.target.closest('[data-ar]');if(r){const n=decodeURIComponent(r.dataset.ar),src=page.src||page.prev;pop('<div style="font-size:18px;font-weight:500">Save to '+esc(n)+'?</div><div style="font-size:14px;color:var(--muted);margin:14px 0 16px">Do you confirm you want to save the songs to this artist?</div><div style="display:flex;gap:10px"><button class="bc" id="cc">Cancel</button><button class="bsv" id="cs">Save</button></div>',()=>{$('cc').onclick=()=>{md.style.display='none'};$('cs').onclick=()=>finish(src,n)});return}
const t=e.target.closest('[data-i]');if(t){const i=+t.dataset.i;if(page.k=='rn'&&ps.size){ps.has(i)?ps.delete(i):ps.add(i);rp()}else if((page.k=='al'||page.k=='pl')&&asel.size){asel.has(i)?asel.delete(i):asel.add(i);if(!asel.size)exitAs();else rp()}else pick(i)}};
pg.addEventListener('focusout',e=>{const d=e.target.dataset&&e.target.dataset.ed;if(!d)return;e.target.contentEditable='false';commit(d,e.target.textContent.trim())});
pg.addEventListener('keydown',e=>{if(e.key=='Enter'&&e.target.dataset&&e.target.dataset.ed){e.preventDefault();e.target.blur()}});
let lp=null,dr=null,ps2=[0,0];
pg.addEventListener('pointerdown',e=>{const r=e.target.closest('.er');if(r&&!e.target.isContentEditable){ps2=[e.clientX,e.clientY];lp=setTimeout(()=>{dmv=0;dr=r;r.style.outline='1.5px solid var(--outline)';r.style.background='var(--panel)'},450)}
const q2=e.target.closest('.r[data-i]');if(q2&&page&&page.k=='rn'){pp=[e.clientX,e.clientY];plt=setTimeout(()=>{plt=null;plong=1;if(open()){discard();pn.style.display='none'}const k=+q2.dataset.i,off=ps.has(k);off?ps.delete(k):ps.add(k);rp();dsPage(ps,'.r[data-i]',x=>+x.dataset.i,k,off)},350)}});
pg.addEventListener('pointermove',e=>{if(lp&&Math.hypot(e.clientX-ps2[0],e.clientY-ps2[1])>8){clearTimeout(lp);lp=null}if(plt&&Math.hypot(e.clientX-pp[0],e.clientY-pp[1])>8){clearTimeout(plt);plt=null}});
const endD=()=>{clearTimeout(lp);lp=null;clearTimeout(plt);plt=null;if(dr){if(page&&page.k=='ped'&&!dmv){const kk=+dr.dataset.k;dr.style.outline='';dr.style.background='';dr=null;plTogD(kk);noC=1;setTimeout(()=>noC=0,300);rp();return}dr.style.transform='';const o=[...$('rows').children].map(x=>+x.dataset.k);page.rows.sort((a,b)=>o.indexOf(a.k)-o.indexOf(b.k));page.rows.forEach((r,p)=>{if(!r.typed)r.num=String(p+1)});dr=null;noC=1;setTimeout(()=>noC=0,300);rp()}};
pg.addEventListener('pointerup',endD);pg.addEventListener('pointercancel',endD);
/* reorder by holding a row: follows the finger, scrolls near the edges, and drops the moment the finger lifts */
let dgY=0,dgY0=0,dgRaf=0,dgLast=0,dgCarry=0;
function dgPlace(){const rw=$('rows');if(!dr||!rw||dr.parentNode!==rw)return;const o=[...rw.children].filter(x=>x!==dr);let n=o.findIndex(x=>{const b=x.getBoundingClientRect();return dgY<b.top+b.height/2});if(n<0)n=o.length;
 /* the other rows move around the held one, so the touched element never leaves the page */
 if([...rw.children].indexOf(dr)!==n){o.slice(0,n).forEach(x=>rw.insertBefore(x,dr));dr.after(...o.slice(n));
  if(dmv){const row=x=>page.rows.find(r=>r.k==+x.dataset.k),held=row(dr);if(held)held.typed=0;[...rw.children].forEach((x,j)=>{const r=row(x),el=x.querySelector('.nm');if(r&&!r.typed&&el)el.textContent=String(j+1)})}}
 /* follow the finger */
 dr.style.transform='';const b=dr.getBoundingClientRect();if(dmv){dr.style.position='relative';dr.style.zIndex=3;dr.style.transform='translateY('+(dgY-(b.top+b.height/2))+'px)'}}
function dgTick(t){if(!dr){dgRaf=0;return}dgRaf=requestAnimationFrame(dgTick);const dt=Math.min(t-(dgLast||t),50)/1000;dgLast=t;const c=dr.closest('.pl');if(!c)return;c.style.overflowAnchor='none';
 const r=c.getBoundingClientRect();let top=Math.max(r.top,0),bot=Math.min(r.bottom,innerHeight);[mb,$('pk'),$('eb')].forEach(x=>{if(x&&x.offsetHeight){const q=x.getBoundingClientRect();if(q.top>r.top&&q.top<bot)bot=q.top}});const E=120,SLOW=90,FAST=900;
 let d=0;if(dgY>bot-E&&dgY>dgY0+10)d=Math.min((dgY-(bot-E))/E,1);else if(dgY<top+E&&dgY<dgY0-10)d=-Math.min((top+E-dgY)/E,1);
 if(!d){dgCarry=0;return}dgCarry+=Math.sign(d)*(SLOW+(FAST-SLOW)*d*d)*dt;const st=Math.trunc(dgCarry);if(st){dgCarry-=st;c.scrollTop+=st;dgPlace()}}
pg.addEventListener('touchstart',e=>{if(dr){endD();return}const t=e.target;if(!t.closest('.er'))return;dgY=dgY0=e.touches[0].clientY;
 const mv=ev=>{const y=ev.touches[0].clientY;dgY=y;if(!dr)return;if(ev.cancelable)ev.preventDefault();if(Math.abs(y-dgY0)>10)dmv=1;const c=dr.closest('.pl');if(c)c.style.overflowAnchor='none';dgPlace();if(!dgRaf){dgLast=0;dgCarry=0;dgRaf=requestAnimationFrame(dgTick)}};
 const up=()=>{t.removeEventListener('touchmove',mv);t.removeEventListener('touchend',up);t.removeEventListener('touchcancel',up);endD()};
 t.addEventListener('touchmove',mv,{passive:false});t.addEventListener('touchend',up);t.addEventListener('touchcancel',up)},{passive:true});
/* hold and slide to select, in the lists that did not have it yet (song / album / artist / playlist picker, merge, trash, duplicates) */
let gt=null,g0=[0,0];
const G_SEL='#pkl [data-a],[data-p],[data-pall],[data-pkar],[data-pkpl],[data-mg],[data-tr],[data-gs],[data-m^="rw"]';
function gKind(el){if(el.dataset.m){const K=v=>{const[t,a,b]=v.split(':');return t=='rw'?'a:'+a+':'+b:'s:'+a};return{sel:'[data-m^="rw"]',key:e=>e.dataset.m,has:v=>page.sel.has(K(v)),flip:v=>{const k=K(v);page.sel.has(k)?page.sel.delete(k):page.sel.add(k)},pk:false}}const d=el.dataset,dec=decodeURIComponent,ids=x=>x.split(',').filter(Boolean).map(Number),C=new Map(),memo=(v,f)=>{if(!C.has(v))C.set(v,f());return C.get(v)};
 const k=['p','pall','pkar','pkpl','mg','tr','gs','a'].find(n=>d[n]!==undefined);if(!k)return null;
 if(k=='mg'&&(page.mode=='miss'||page.mode=='auto'))return null;if(k=='p'&&page.mode=='simseed')return null;
 const key=e=>e.dataset[k];
 const has=v=>k=='p'?page.sel.has(+v):k=='pall'?allSel(ids(v)):k=='pkar'?allSel(memo(v,()=>arIds(dec(v)))):k=='a'?allSel(memo(v,()=>alIds(dec(v)))):k=='pkpl'?page.selP.has(dec(v)):k=='gs'?page.sel.has(+v):page.sel.has(dec(v));
 const flip=v=>{if(k=='p')togSel(page.sel,+v,'s:'+v);else if(k=='pall')togAll(ids(v));else if(k=='pkar')togAll(memo(v,()=>arIds(dec(v))));else if(k=='a')togAll(memo(v,()=>alIds(dec(v))));else if(k=='pkpl')togSel(page.selP,dec(v),'p:'+dec(v));else{const x=k=='gs'?+v:dec(v);page.sel.has(x)?page.sel.delete(x):page.sel.add(x)}};
 return{sel:'[data-'+k+']',key,has,flip,pk:k=='p'||k=='pall'||k=='pkar'||k=='pkpl'||k=='a'}}
function gScroll(){let e=$('pkl');while(e&&e!==pg){if(e.scrollHeight>e.clientHeight+2&&/auto|scroll/.test(getComputedStyle(e).overflowY))return e;e=e.parentElement}return pg.querySelector('.pl')||pg}
pg.addEventListener('pointerdown',e=>{const el=e.target.closest(G_SEL);if(!el||!page||!page.sel)return;const K=gKind(el);if(!K)return;clearTimeout(gt);g0=[e.clientX,e.clientY];
 gt=setTimeout(()=>{gt=null;plong=1;const v=K.key(el),off=K.has(v),isM=el.dataset.m!==undefined;
  /* mark rows in place while sliding (no redraw), redraw once at the end */
  const mark=(r,on)=>{if(!isM){dsMark(r,on);return}const[,a,b]=r.dataset.m.split(':'),X=page.alb&&page.alb[+a];r.parentElement.className=on?(X&&X.rows[+b]&&X.rows[+b].st=='other'?'mr':'mf'):''};
  const done=()=>{if(K.pk)page.open?fillDetail():fillPk();else rp()};
  const box=()=>{let n=(el.isConnected?el:pg.querySelector(K.sel));while(n&&n!==document.body){n=n.parentElement;if(n&&n.scrollHeight>n.clientHeight+2&&/auto|scroll/.test(getComputedStyle(n).overflowY))return n}return pg.querySelector('.pl')||pg};
  let sc=null;const box1=()=>sc&&sc.isConnected?sc:(sc=box());
  K.flip(v);mark(el,!off);
  const set={has:K.has,add:K.flip,delete:K.flip,[Symbol.iterator]:function*(){const c=box1();if(c)for(const r of c.querySelectorAll(K.sel))if(K.has(K.key(r)))yield K.key(r)}};
  DS.start({off,box:box1,sel:K.sel,key:K.key,anchor:v,set,draw:mark,count:()=>{},done})},350)});
pg.addEventListener('pointermove',e=>{if(gt&&Math.hypot(e.clientX-g0[0],e.clientY-g0[1])>8){clearTimeout(gt);gt=null}});
['pointerup','touchend'].forEach(n=>document.addEventListener(n,()=>{if(plong&&!gt&&page&&page.sel){setTimeout(()=>{if(!DS.on&&Date.now()>=DS.block){if(page&&(page.k=='pk'||page.k=='pa'||page.k=='mg'||page.k=='el'||page.k=='pll'))page.open?fillDetail():fillPk();else if(page)rp()}},60)}},true));
['pointerup','pointercancel','touchend','touchcancel'].forEach(n=>document.addEventListener(n,()=>{clearTimeout(gt);gt=null;setTimeout(()=>{plong=0},150)},true));
let pqT=null;pg.oninput=e=>{if(e.target.id=='pq'){page.q=e.target.value;clearTimeout(pqT);pqT=setTimeout(fillPk,120)}};
let alt=null,ap0=[0,0];
pg.addEventListener('pointerdown',e=>{const t=e.target.closest('.tk[data-i]');if(!t||!page||(page.k!='al'&&page.k!='pl'))return;ap0=[e.clientX,e.clientY];alt=setTimeout(()=>{alt=null;plong=1;if(open()){discard();pn.style.display='none'}const k=+t.dataset.i,off=asel.has(k);off?asel.delete(k):asel.add(k);mb.style.display='flex';fabU();rp();dsPage(asel,'.tk[data-i]',x=>+x.dataset.i,k,off)},350)});
pg.addEventListener('pointermove',e=>{if(alt&&Math.hypot(e.clientX-ap0[0],e.clientY-ap0[1])>8){clearTimeout(alt);alt=null}});
['pointerup','pointercancel'].forEach(n=>pg.addEventListener(n,()=>{clearTimeout(alt);alt=null}));
let qT=null,qW=null;const tagConv=()=>{clearTimeout(qW);if(tab==0&&/^(rename|renamed|tag|tagged)$/i.test((q||'').trim())){tagF=true;q='';$('q').value='';render()}};$('q').oninput=e=>{q=e.target.value;clearTimeout(qT);qT=setTimeout(render,120);clearTimeout(qW);qW=setTimeout(tagConv,1200)};$('q').addEventListener('keydown',e=>{if(e.key=='Enter')tagConv()});$('q').addEventListener('blur',tagConv);
$('xc').onclick=()=>{if(page.k=='ms'){page.sel.clear();page.selA.clear();rp();return}const k=page.k,md2=page.mode;page=(k=='ed'&&!page.isNew)||(k=='ped'&&!page.isNew)||md2=='to'||md2=='add'||md2=='pladd'||md2=='simseed'||md2=='simpick'||page.art?page.prev:null;renderPage();toast('Canceled')};
$('xn').onclick=async()=>{if(page.k=='ms'){msNext();return}if(page.k=='mg'){mergeNext();return}if(page.k=='ed'){saveEd();return}if(page.k=='dt'){dtApply();return}if(page.k=='du'){dupMerge();return}if(page.k=='tr'){trRecover();return}if(page.k=='ped'){savePlEd();return}if(page.mode=='simseed'){simSearch();return}if(page.mode=='simpick'){simAdd();return}if(PLM()){plPicked();return}if(!page.sel.size&&!page.selA.size){toast('Select a song first');return}const mo=page.mode;
if(mo=='alb'){openNew(page.name,page.photo,[...page.sel]);return}
if(mo=='add'){const ed=page.prev,idx=new Set(page.sel);D.forEach((d,i)=>{if(page.selA.has(d.al))idx.add(i)});const ex=new Set(ed.rows.map(r=>r.i));const art=ed.tags.a||ed.t0.a||(ed.rows.length?D[ed.rows[0].i].a:'');[...idx].filter(i=>!ex.has(i)).forEach(i=>{const r=mk(i,String(ed.rows.length+1));if(art){const dd=D[i],pp=dd.t.lastIndexOf(' - '),tr=pp>0?dd.t.slice(pp+3).split(', '):[''];tr[0]=art;r.t=(pp>0?dd.t.slice(0,pp):dd.t)+' - '+tr.join(', ')}ed.rows.push(r)});page=ed;renderPage();return}
if(page.target===undefined){go({k:'pa'});return}
if(mo=='to'){const L=apply(page,page.target);await persist(L);const n=page.prev.n;page=page.prev;renderPage();render();toast(msg(L.length,n))}else finish(page,page.target)};
function fld(i,k,f){const d=D[i],v=f=='p'?(d.rn?ST.dest+'/'+d.new:d.p):f=='sz'?d.sz:f=='aa'?(get(i,'al')?get(i,'a'):''):get(i,f);return'<div class="k">'+k+'</div><div class="v" data-f="'+f+'"'+(RO[f]?' style="color:'+(f=='p'?'inherit':'var(--muted)')+'"':' data-e="1"')+'>'+esc(v)+'</div>'}
function prevSec(d){return'<div style="height:22px"></div><div style="border-top:.5px solid var(--separator)"></div><div class="k">Previous title</div><div class="v" id="prv" style="cursor:pointer;margin-top:4px">'+esc(d.old)+'</div><button class="bsv" id="prs" style="display:none;width:100%;margin-top:14px;flex:none">Save</button>'}
function openP(i){cur=i;const d=D[i];if(d.dr&&(d.rn||page&&page.k=='rn')&&!Object.keys(pend).length)pend={...d.dr};pn.innerHTML='<div style="position:sticky;top:0;height:0;z-index:7"><div id="cx" role="button" aria-label="Close" style="position:absolute;right:-4px;top:10px;color:#fff;padding:6px;cursor:pointer;filter:drop-shadow(0 0 3px rgba(0,0,0,.6))">'+ic('x',24)+'</div></div><div id="pimg" class="pa">'+ic('music',48)+img(d.p||d.ap)+'</div><div class="v tl" data-f="t" data-e="1">'+esc(get(i,'t'))+'</div>'+F.map(x=>fld(i,x[0],x[1])).join('')+'<div style="height:26px"></div><div style="border-top:.5px solid var(--separator)"></div>'+(d.rn?'':'<div class="k">Renamed</div><div class="v"'+(page&&page.k=='rn'?' style="color:var(--muted)">':' id="rnT" style="cursor:pointer">')+(d.ma=='1'?'Yes':'No')+'</div>')+(d.dm?'<div class="k">Date updated</div><div class="v">Yes</div>':'')+fld(i,'Format','f')+fld(i,'Size','sz')+fld(i,'Location','p')+(d.rn?prevSec(d):'')+'<div style="height:110px"></div>';pn.style.display='block';sync();render();if(page)rp();$('cx').onclick=closeP;if(!(dupX()&&dupX().role=='sec'))pn.querySelectorAll('.v[data-e]').forEach(v=>v.contentEditable='true');if(dupX())dupPanel(i);if($('rnT'))$('rnT').onclick=async()=>{const x=D[i],on=x.ma=='1';await api('/api/mark',{path:x.p,state:on?'':'1'});x.ma=on?'':'1';$('rnT').textContent=on?'No':'Yes';render();toast(on?'Renamed tag removed':'Marked as renamed')}}
/* Hold a row, then slide without letting go: everything you pass is selected (slide back and it is let go again).
   Near the bottom or top edge the list scrolls, faster the closer the finger is to the edge. */
const DS=(()=>{let A=null,f=null,raf=0,last=0,carry=0;
 const EDGE=120,SLOW=90,FAST=1300;
 const rows=()=>{const c=A.box();return c?[...c.querySelectorAll(A.sel)]:[]};
 function paint(){if(!A||!f)return;const c=A.box(),R=rows();if(!c||!R.length)return;const b=bounds(c),y=Math.min(Math.max(f.y,b.top+2),b.bottom-2);
  let lo=0,hi=R.length-1;while(lo<hi){const m=(lo+hi+1)>>1;if(R[m].getBoundingClientRect().top<=y)lo=m;else hi=m-1}
  const a=R.findIndex(e=>A.key(e)===A.anchor);if(a<0)return;const range=new Set(R.slice(Math.min(a,lo),Math.max(a,lo)+1).map(A.key)),touched=new Set([...A.applied,...range]);
  R.forEach(e=>{const k=A.key(e);if(!touched.has(k))return;const on=A.off?A.base.has(k)&&!range.has(k):A.base.has(k)||range.has(k);if(A.set.has(k)!==on){on?A.set.add(k):A.set.delete(k);A.draw(e,on)}});A.applied=range;A.count()}
 function bounds(c){const r=c.getBoundingClientRect();let bottom=Math.min(r.bottom,innerHeight);[mb,$('pk'),$('eb')].forEach(x=>{if(x&&x.offsetHeight){const q=x.getBoundingClientRect();if(q.top>r.top&&q.top<bottom)bottom=q.top}});return{top:Math.max(r.top,0),bottom}}
 function tick(t){if(!A)return;raf=requestAnimationFrame(tick);const dt=Math.min(t-(last||t),50)/1000;last=t;const c=A.box();if(!c||!f)return;const b=bounds(c);
  let d=0;if(f.y>b.bottom-EDGE&&f.y>f.y0+10)d=Math.min((f.y-(b.bottom-EDGE))/EDGE,1);else if(f.y<b.top+EDGE&&f.y<f.y0-10)d=-Math.min((b.top+EDGE-f.y)/EDGE,1);
  if(!d){carry=0;return}carry+=Math.sign(d)*(SLOW+(FAST-SLOW)*d*d)*dt;const step=Math.trunc(carry);if(step){carry-=step;c.scrollTop+=step;paint()}}
 function move(e){if(!f)return;const t=e.touches[0];f.y=t.clientY;if(!A)return;if(e.cancelable)e.preventDefault();if(Math.abs(t.clientY-f.y0)>8)A.moved=true;paint()}
 function end(e){const t=e.target;t.removeEventListener('touchmove',move);t.removeEventListener('touchend',end);t.removeEventListener('touchcancel',end);f=null;stop()}
 function stop(){if(!A)return;const a=A;A=null;cancelAnimationFrame(raf);if(!a.moved)return;DS.block=Date.now()+350;setTimeout(()=>{lng=0;plong=0},60);a.done()}
 /* the listeners sit on the touched element itself, so they keep working when the list is drawn again under the finger */
 document.addEventListener('touchstart',e=>{if(e.touches.length>1){stop();return}const t=e.target;f={y:e.touches[0].clientY,y0:e.touches[0].clientY};t.addEventListener('touchmove',move,{passive:false});t.addEventListener('touchend',end);t.addEventListener('touchcancel',end)},{capture:true,passive:true});
 document.addEventListener('click',e=>{if(Date.now()<DS.block){e.stopPropagation();e.preventDefault()}},true);
 return{block:0,get on(){return!!A},
  start(o){if(!f)return;if(pn.style.display=='block'){discard();pn.style.display='none'}A=Object.assign({base:new Set(o.set),applied:new Set(),moved:false},o);last=0;carry=0;cancelAnimationFrame(raf);raf=requestAnimationFrame(tick)}}})();
ls.addEventListener('touchmove',e=>{if(DS.on&&e.cancelable)e.preventDefault()},{passive:false});
function dsMark(e,on){e.classList.toggle('sel',on);const a=e.querySelector('.art');if(!a)return;a.classList.toggle('on',on);let k=a.querySelector('.tk2');if(on&&!k){k=document.createElement('span');k.className='tk2';k.innerHTML=ic('check',26);a.appendChild(k)}else if(!on&&k)k.remove()}
const dsSongs=(i,off)=>DS.start({off,box:()=>ls,sel:'.r[data-i]',key:e=>+e.dataset.i,anchor:i,set:msel,draw:dsMark,count:cntMs,done:()=>render()});
const dsNames=(n,off)=>DS.start({off,box:()=>ls,sel:'.r[data-n]',key:e=>decodeURIComponent(e.dataset.n),anchor:n,set:nsel,draw:dsMark,count:()=>{$('cnt').textContent=nsel.size+' selected'},done:()=>render()});
const dsPage=(set,sel,key,anchor,off)=>DS.start({off,box:()=>pg.querySelector('.pl,#pkl'),sel,key,anchor,set,draw:dsMark,count:()=>{if($('pkn'))$('pkn').textContent=ps.size+' selected'},done:()=>rp()});
let lng=0,lt=null,lp0=[0,0];
ls.addEventListener('pointerdown',e=>{const rn=e.target.closest('.r[data-n]');if(rn&&(tab==1||tab==2)){lp0=[e.clientX,e.clientY];lt=setTimeout(()=>{lt=null;lng=1;const n=decodeURIComponent(rn.dataset.n);const off=nsOn&&nsel.has(n);if(nsOn){off?nsel.delete(n):nsel.add(n);render()}else nsEnter(n);dsNames(n,off)},350);return}const r=e.target.closest('.r[data-i]');if(!r||tab!=0)return;lp0=[e.clientX,e.clientY];lt=setTimeout(()=>{lt=null;lng=1;const i=+r.dataset.i;const off=msOn&&msel.has(i);if(msOn){off?msel.delete(i):msel.add(i);msRow(r,i);cntMs()}else enterMs(i);dsSongs(i,off)},350)});
ls.addEventListener('pointermove',e=>{if(lt&&Math.hypot(e.clientX-lp0[0],e.clientY-lp0[1])>8){clearTimeout(lt);lt=null}});
['pointerup','pointercancel'].forEach(n=>ls.addEventListener(n,()=>{clearTimeout(lt);lt=null;setTimeout(()=>{if(DS.on)return;if(msOn&&!msel.size)exitMs();else if(nsOn&&!nsel.size)nsExit()},120)}));
ls.onclick=e=>{mn.style.display='none';if(tab==3){const th=e.target.closest('[data-th]');if(th){THEME.click(th.dataset.th,th.dataset.v);renderSet();return}const c=e.target.closest('.ck'),w=e.target.closest('.sw'),rm=e.target.closest('[data-rm]'),fp=e.target.closest('[data-fp]'),ad=e.target.closest('[data-add]');
if(c){const k=c.dataset.k;ST.types=ST.types.includes(k)?ST.types.filter(x=>x!=k):[...ST.types,k];api('/api/settings',{types:ST.types}).then(()=>load())}
else if(rm){const p=rm.dataset.rm;ST.folders=ST.folders.filter(x=>x!==p);ST.active=ST.active.filter(x=>x!==p);if(!ST.active.length&&ST.folders.length)ST.active=[ST.folders[0]];api('/api/settings',{folders:ST.folders,active:ST.active}).then(()=>load())}
else if(fp){const p=fp.dataset.fp,on=ST.active.includes(p);if(on&&ST.active.length==1){toast('Keep at least one folder selected');return}ST.active=on?ST.active.filter(x=>x!==p):[...ST.active,p];api('/api/settings',{active:ST.active}).then(()=>load())}
else if(ad)chooseFolder('scan');else if(w)chooseFolder(w.dataset.w);return}if(lng){lng=0;return}const r=e.target.closest('.r');if(!r)return;if(nsOn&&r.dataset.n!==undefined){const n=decodeURIComponent(r.dataset.n);nsel.has(n)?nsel.delete(n):nsel.add(n);if(!nsel.size)nsExit();else render();return}if(r.dataset.i!==undefined){const i=+r.dataset.i;if(msOn){msel.has(i)?msel.delete(i):msel.add(i);if(!msel.size)exitMs();else{msRow(r,i);cntMs()}}else pick(i)}else go({k:tab==1?'ar':tab==4?'pl':'al',n:decodeURIComponent(r.dataset.n)})};
$('mc').onclick=()=>{if(nsOn)nsExit();else if(asel.size)exitAs();else exitMs()};
pn.onclick=e=>{if(dupX()&&dupX().role=='sec'){const v=e.target.closest('.v');if(v){const t=v.textContent.trim();if(t&&t!='-'&&t!='–'){copyTxt(t);toast('Copied')}}return}const dn=e.target.closest('[data-dmn]');if(dn&&dupX()){page.gr[dupX().g].skip.add(dn.dataset.dmn);toast('This will not be copied');const i=cur;cur=-1;openP(i);return}if(e.target.closest('#pimg')){const d=D[cur];if(d.rn){toast('You can change the photo after the songs are renamed');return}pickPhoto(async c=>{const r=await setCover(d.p,c);if(r.error){pop('<div>'+esc(r.error)+'</div>'+okb());return}artV=Date.now();const i=cur;cur=-1;openP(i);toast('Photo updated')});return}
if(e.target.closest('#prv')){const p=$('prv'),on=p.classList.toggle('hl');$('prs').style.display=on?'block':'none';return}
if(e.target.closest('#prs')){const i=cur;D[i].t=D[i].old;D[i].a='';D[i].rv=1;cur=-1;openP(i);toast('This song will keep its original name');return}
const v=e.target.closest('.v[data-e]');if(!v||v.isContentEditable)return;v.contentEditable='true';v.focus();const r=document.createRange();r.selectNodeContents(v);r.collapse(false);const s=getSelection();s.removeAllRanges();s.addRange(r)};
/* paste as plain text, on one line */
pn.addEventListener('paste',e=>{const v=document.activeElement;if(!v||!v.isContentEditable||!pn.contains(v))return;const t=e.clipboardData&&e.clipboardData.getData('text/plain');if(!t)return;e.preventDefault();document.execCommand('insertText',false,t.replace(/\s*[\r\n]+\s*/g,' '))});
/* cutting the name of another artist out of the title makes them the main artist: they swap places with the first one (the name is still copied) */
pn.addEventListener('cut',e=>{const v=document.activeElement,S=getSelection();if(!v||!v.dataset||v.dataset.f!='t'||!S.rangeCount||S.isCollapsed||!e.clipboardData)return;const R=S.getRangeAt(0);if(!v.contains(R.startContainer)||!v.contains(R.endContainer))return;
 const before=document.createRange();before.selectNodeContents(v);before.setEnd(R.startContainer,R.startOffset);const t=v.textContent,i=t.lastIndexOf(' - ');if(i<1||before.toString().length<i+2)return;
 const L=t.slice(i+3).split(',').map(x=>x.trim()).filter(Boolean),name=R.toString().replace(/^[\s,]+|[\s,]+$/g,''),j=L.findIndex(x=>x.toLowerCase()==name.toLowerCase());if(j<1)return;
 e.preventDefault();e.clipboardData.setData('text/plain',L[j]);const main=L[j];L[j]=L[0];L[0]=main;const nt=t.slice(0,i)+' - '+L.join(', ');v.textContent=nt;setF('t',nt);setF('a',main);S.selectAllChildren(v);S.collapseToEnd();sync();toast(main+' is now the main artist')});
function setF(f,v){if(v===D[cur][f])delete pend[f];else pend[f]=v;const el=pn.querySelector('[data-f="'+f+'"]');if(el&&el!==document.activeElement)el.textContent=v;const aa=pn.querySelector('[data-f="aa"]');if(aa)aa.textContent=get(cur,'al')?get(cur,'a'):''}
let artBase=null;
pn.addEventListener('focusin',e=>{if(e.target.dataset&&e.target.dataset.f=='a'){const d=D[cur],t=get(cur,'t'),i=t.lastIndexOf(' - ');artBase={cur,head:i>0?t.slice(0,i):t,list:i>0?t.slice(i+3).split(', ').map(x=>x.trim()).filter(Boolean):[]}}});
function artEdit(v){const nv=v.trim(),B=(artBase&&artBase.cur===cur?artBase:(()=>{const t=get(cur,'t'),i=t.lastIndexOf(' - ');return{head:i>0?t.slice(0,i):t,list:i>0?t.slice(i+3).split(', ').map(x=>x.trim()).filter(Boolean):[]}})()),b=B.list.slice();let L;
if(!nv)L=b.slice(1);else{const j=b.findIndex((x,k)=>k>0&&nz(x)==nz(nv));if(j>0){L=b.slice();L[0]=b[j];L[j]=b[0]}else{L=b.slice();if(L.length)L[0]=nv;else L=[nv]}}
setF('t',B.head+(L.length?' - '+L.join(', '):''));setF('a',L[0]||'')}
function fixArt(){const t=get(cur,'t'),i=t.lastIndexOf(' - ');if('a' in pend&&pend.a===''&&i>0){const f=t.slice(i+3).split(', ')[0].trim();if(f)setF('a',f)}}
/* ===== linked artists: change a spelling once, every song in the renaming list that has the old one follows ===== */
const LNK=(()=>{try{return JSON.parse(localStorage.getItem('retag_link')||'{}')}catch(e){return{}}})();
const lnkSave=()=>{try{localStorage.setItem('retag_link',JSON.stringify(LNK))}catch(e){}};
/* the artist part of a title: after the LAST ' - ' (a dash with nothing after it counts too). null = no dash */
function dashT(t){const m=String(t||'').match(/^(.*\S)\s+-(?:\s+(.*))?$/);return m?{head:m[1],first:String(m[2]||'').split(', ')[0].trim()}:null}
function tparts(t){t=String(t||'');const i=t.lastIndexOf(' - ');return i>0?{head:t.slice(0,i),list:t.slice(i+3).split(', ').map(x=>x.trim()).filter(Boolean)}:{head:t,list:[]}}
function relinkOne(d,map){const P=tparts(d.t);let hit=false;const L=[];P.list.forEach(x=>{const to=map(x);if(to&&nz(to)!==nz(x)||(to&&to!==x)){hit=true;if(!L.some(y=>nz(y)==nz(to)))L.push(to)}else if(!L.some(y=>nz(y)==nz(x)))L.push(x)});
 const na=map(d.a||'');const aHit=!!na&&na!==d.a;if(!hit&&!aHit)return null;const was={t:d.t,a:d.a,ed:d.ed?{...d.ed}:undefined};
 if(hit){d.t=P.head+' - '+L.join(', ');d.a=L[0]||d.a}else d.a=na;d.ed={...(d.ed||{}),t:d.t,a:d.a};return{d,was}}
/* which artist NAMES were really changed? Moving an artist to another place in the list is not a change; a different spelling / capital letters is */
function namePairs(oT,oA,nT,nA){const lst=(t,a)=>{const l=tparts(t).list;return l.length?l:(a&&a!=='Unknown'?[a]:[])},o=lst(oT,oA),n=lst(nT,nA),no=o.slice(),nn=n.slice();
  for(let i=no.length-1;i>=0;i--){const j=nn.indexOf(no[i]);if(j>=0){no.splice(i,1);nn.splice(j,1)}}
  if(!no.length||no.length!==nn.length)return[];const r=[];no.forEach((x,i)=>{if(nn[i]&&nz(x)&&x!==nn[i])r.push([x,nn[i]])});return r}
function relink(o,n,skip){const ko=nz(o),ch=[];D.forEach(d=>{if(!d.rn||d.rv||d===skip)return;const r=relinkOne(d,x=>nz(x)==ko?n:null);if(r)ch.push(r)});return ch}
function lnkApply(d){if(!d||!d.rn||!Object.keys(LNK).length)return;relinkOne(d,x=>LNK[nz(x)]||null)}
function snack(text,undo){let e=$('snk');if(e)e.remove();e=document.createElement('div');e.id='snk';e.style.cssText='position:fixed;left:14px;right:14px;bottom:calc(24px + env(safe-area-inset-bottom));z-index:60;background:var(--card,#262b40);border:1px solid var(--border,#3a3f55);border-radius:14px;padding:12px 14px;display:flex;align-items:center;gap:12px;box-shadow:0 6px 24px rgba(0,0,0,.4);font-size:14px';
 e.innerHTML='<span style="flex:1;line-height:1.35">'+esc(text)+'</span><button class="bc" style="flex:none;padding:8px 16px">Undo</button>';document.body.appendChild(e);const t=setTimeout(()=>e.remove(),9000);e.querySelector('button').onclick=()=>{clearTimeout(t);e.remove();undo()}}
function linkDone(o,n,ch){LNK[nz(o)]=n;lnkSave();if(!ch.length)return;if(page&&page.k=='rn')rp();
 snack(ch.length+(ch.length==1?' other song now uses':' other songs now use')+' "'+n+'" instead of "'+o+'"',()=>{ch.forEach(c=>{c.d.t=c.was.t;c.d.a=c.was.a;if(c.was.ed)c.d.ed=c.was.ed;else delete c.d.ed});delete LNK[nz(o)];lnkSave();if(page&&page.k=='rn')rp();toast('Undone')})}
function allArtistNames(){const M=new Map(),add=x=>{x=String(x||'').trim();const k=nz(x);if(k&&x!=='Unknown'&&!M.has(k))M.set(k,x)};artists().forEach(a=>add(a.t));Object.values(LNK).forEach(add);D.forEach(d=>{tparts(d.t).list.forEach(add);if(d.rn)add(d.a)});return[...M.values()]}
function hideSug(){const x=$('sug');if(x)x.remove()}
function showSug(el,v){hideSug();const q=v.trim();if(!q)return;const A=allArtistNames().map(t=>({t})),a=flt(A,q).concat(fz(A,q)).filter(x=>nz(x.t)!==nz(q)).sort((x,y)=>(nz(y.t).startsWith(nz(q))?1:0)-(nz(x.t).startsWith(nz(q))?1:0)).slice(0,40);if(!a.length)return;const d=document.createElement('div');d.className='sug';d.id='sug';d.innerHTML=a.map(x=>'<div data-sg="'+encodeURIComponent(x.t)+'">'+esc(x.t)+'</div>').join('');el.insertAdjacentElement('afterend',d);d.onmousedown=ev=>ev.preventDefault();['touchstart','touchmove','pointerdown','pointermove'].forEach(k=>d.addEventListener(k,ev=>ev.stopPropagation(),{passive:true}));
 d.onclick=ev=>{const t=ev.target.closest('[data-sg]');if(!t)return;const n=decodeURIComponent(t.dataset.sg);el.textContent=n;artEdit(n);hideSug();sync()}}
pn.oninput=e=>{const f=e.target.dataset.f;if(!f)return;let v=e.target.textContent;if(f=='tr'||f=='y'){const nv=v.replace(/\D/g,'').slice(0,4);if(nv!==v){e.target.textContent=nv;v=nv}}
if(f=='a'){setF('a',v);artEdit(v);showSug(e.target,v);sync();return}
const pv=get(cur,'t');setF(f,v);const d=D[cur];
if(f=='t'){const P=dashT(v);if(P)setF('a',P.first);else if(dashT(pv))setF('a','')}   /* a dash with nothing after it, or no dash any more = no artist */
sync()};
pn.addEventListener('focusout',e=>{if(e.target.dataset&&e.target.dataset.f=='t'){const v=e.target.textContent,n=v.replace(/\s+-\s*$/,'');if(n!==v){e.target.textContent=n;setF('t',n);sync()}}
if(e.target.dataset&&e.target.dataset.f=='a'){setTimeout(hideSug,150);artBase=null;fixArt();const el=e.target;el.textContent=get(cur,'a');sync()}});
document.addEventListener('click',e=>{if(!open())return;const t=e.target;if(pn.contains(t)||bar.contains(t)||md.contains(t)||$('fp').contains(t)||(t.closest&&t.closest('#askp,.tt2,.r[data-i],.tk[data-i],#snk')))return;e.stopPropagation();e.preventDefault();closeP()},true);
pn.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();e.target.blur()}};
$('bsv').onclick=async()=>{const d=D[cur],oldAl=d.al,oldA=d.a,oldT=d.t,L=[d];if(typeof pend.t=='string'&&/\s+-\s*$/.test(pend.t))pend.t=pend.t.replace(/\s+-\s*$/,'');fixArt();const chg={...pend};delete d.dr;Object.assign(d,pend);let lkO=null,lkN=null,lkCh=[];if(chg.a!==undefined||chg.t!==undefined){for(const [o,n] of namePairs(oldT,oldA,d.t,d.a)){const c=relink(o,n,d);if(!lkO){lkO=o;lkN=n}else{LNK[nz(o)]=n;lnkSave()}lkCh=lkCh.concat(c)}}if(d.rn){d.ed={...(d.ed||{}),...pend}}else{if(page&&page.k=='rn'&&page.rt==1){d.tv=1;pend={};sync();const j=cur;cur=-1;openP(j);rp();toast('Kept here. Applied when you press Save');return}if(pend.al!==undefined){if(oldAl)D.forEach(x=>{if(!x.rn&&x!==d&&x.al===oldAl){x.al=pend.al;L.push(x)}});else if(pend.al&&pend.a===undefined){const mate=D.find(x=>!x.rn&&x!==d&&x.al===pend.al&&x.a);if(mate&&mate.a!==d.a)setArtist(d,mate.a)}}if(!await persist(L))return;if(Object.keys(chg).length&&d.ma!='1'&&d.p){await api('/api/mark',{path:d.p,state:'1'});d.ma='1'}if(page&&page.k=='rn'&&page.rt==1&&Object.keys(chg).length){await toRenamed(d,chg);return}}pend={};sync();plSyncRows();const i=cur;cur=-1;openP(i);chkSync();if(page&&page.k=='rn')rp();if(lkO)linkDone(lkO,lkN,lkCh);else toast('Saved')};
async function toRenamed(d,chg,quiet){const base=d.p.split('/').pop(),ex0=(base.match(/\.[^.]+$/)||[''])[0],nm=String(d.t||'').replace(/[\\\/:*?"<>|]/g,'').trim(),nw=(nm||stem(base))+ex0;
 const r=await api('/api/mark',{path:d.p,state:'1'});if(r&&r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}
 d.ma='1';page.rev=(page.rev||[]).filter(x=>x.path!==d.p);
 const it={t:d.t,a:d.a,al:d.al,g:d.g,y:d.y,tr:d.tr,len:d.len,f:d.f,sz:d.sz,p:'',ap:d.p,old:stem(base),of:base,new:nw,rc:1,rn:1,ed:{...chg}},ex=D.findIndex(x=>x.rn&&x.ap===d.p);
 if(ex>=0)D[ex]=Object.assign(D[ex],it);else D.push(it);
 if(quiet)return;pend={};sync();cur=-1;pn.style.display='none';chkSync();render();rp();toast('Saved. Moved to Renamed songs')}
$('bc').onclick=()=>{discard(true);const i=cur;cur=-1;openP(i)};
function goTab(t,hist){discard();if(msOn)exitMs();if(hist&&t!==tab){tabHist=tabHist.filter(x=>x!==t&&x!==tab);tabHist.push(tab)}setTab(t);pn.style.display='none';mn.style.display='none';page=null;renderPage();render()}
$('tb').onclick=e=>{const s=e.target.closest('span');if(!s)return;pagerGo(+s.dataset.t)};
$('sb').onclick=()=>{const n=tab==0||tab==2?4:3;m=(m%n+1)%n;$('sl').textContent=NM[m];requestAnimationFrame(()=>setTimeout(render,0))};
$('plv').onclick=()=>{ALBV=!ALBV;try{localStorage.setItem('albview',ALBV?'1':'0')}catch(e){}render()};
$('fc').onclick=async()=>{if(tagQ()){tagF=false;render();return}vf=0;await load();toast('Showing the scan folder')};
fab.onclick=()=>{const k0=page&&page.k;if(k0=='al'){openEd(page.n);return}if(k0=='pl'){openPlEd(page.n);return}if(mn.style.display=='block'){mn.style.display='none';return}const k=k0=='pa'?3:k0=='ar'?4:msOn?5:tab==4?6:tab;mn.style.bottom=(msOn&&!page?144:84)+'px';mn.innerHTML=SHOW[k].filter(i=>!(i==4&&k0=='ar'&&page.n==='Unknown')).map(i=>'<div class="mi" data-i="'+i+'">'+ic(OPT[i][1],24)+OPT[i][0]+'</div>').join('');mn.style.display='block'};
mn.onclick=e=>{const o=e.target.closest('.mi');if(!o)return;qoUntil=Date.now()+2500;mn.style.display='none';const i=+o.dataset.i;if(i==0)quick();else if(i==1)addArtist();else if(i==2){if(msOn)go({k:'pa',src:{sel:new Set(msel),selA:new Set()}});else go(np({k:'pk',mode:'songs'}))}else if(i==19)autoAlbums();else if(i==3)go(np({k:'pk',mode:'albums',sub:1}));else if(i==4){NEWART=page&&page.k=='ar'?page.n:'';if(msOn)newAlbum();else autoOrManual()}else if(i==17)dupStart();else if(i==5)go({k:'el'});else if(i==6)go(np({k:'pk',mode:'to',target:page.n}));else if(i==7)exportNames();else if(i==8){if(msOn)plAsk(n=>{const sl=[...msel];exitMs();openNewPl(n,sl)});else createPl()}else if(i==9)editPlPick();else if(i==10)importPl();else if(i==11)exportPlPick();else if(i==12)mergeArtists();else if(i==13)mergeArtists('miss');else if(i==15)undoLast();else if(i==16)dateScan();else if(i==18)bulkEdit();else if(i==20)addCovers()};
const baseT=t=>{t=String(t||'');const i=t.lastIndexOf(' - ');return(i>0?t.slice(0,i):t).replace(/\(.*?\)|\[.*?\]/g,'').trim()};
const _gl={α:'a',β:'v',γ:'g',δ:'d',ε:'e',ζ:'z',η:'i',θ:'th',ι:'i',κ:'k',λ:'l',μ:'m',ν:'n',ξ:'ks',ο:'o',π:'p',ρ:'r',σ:'s',ς:'s',τ:'t',υ:'y',φ:'f',χ:'h',ψ:'ps',ω:'o'};
/* consonants only, so AUTOKINHTO / PROSEFHI / SPIRTO KE VENZINI meet their Greek titles */
function glKey(t){return baseT(t).split(' - ')[0].normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().split(/[^a-zα-ω0-9]+/).filter(Boolean).map(w=>w.replace(/[α-ω]/g,c=>_gl[c]||c).replace(/g(?=[eiy])/g,'').replace(/ph/g,'f').replace(/[bfu]/g,'v').replace(/ch|x/g,'').replace(/c/g,'k').replace(/[aeiouyhv]/g,'')).join(' ')}
const sameGl=(a,b)=>/[α-ω]/i.test(a.normalize('NFD'))!=/[α-ω]/i.test(b.normalize('NFD'))&&glKey(a).replace(/ /g,'').length>=3&&glKey(a)==glKey(b);
var LINKS={};const sameT=(a,b)=>{if((LINKS[nz(a)]||[]).includes(skel(baseT(b)))||(LINKS[nz(b)]||[]).includes(skel(baseT(a))))return true;if(sameGl(String(a),String(b)))return true;const x=skel(baseT(a)),y=skel(baseT(b));return !!x&&!!y&&(x==y||(x.length>=6&&y.length>=6&&(x.includes(y)||y.includes(x))))};
let IX=null,IXD=null;const songsOf=n=>{if(!IX||IXD!==D){IX=new Map();IXD=D;D.forEach((d,i)=>{if(d.rn)return;for(const[k]of artistNames(d)){let l=IX.get(k);if(!l)IX.set(k,l=[]);l.push(i)}});setTimeout(()=>IX=null,0)}return(IX.get(skel(n))||[]).slice()};
const srch=t=>{pop('<div style="font-size:18px;font-weight:500">'+t+'</div><div style="color:var(--muted);margin-top:12px;font-size:14px;line-height:1.45">Searching online. Tap anywhere outside this box to cancel.</div>');srchOn=true}
/* ===== songs you went to download: watched for 5 minutes, then renamed (and added to the album if it exists) ===== */
let PEND=[];try{PEND=JSON.parse(localStorage.getItem('pend')||'[]')}catch(e){PEND=[]}
const pendSave=()=>{try{localStorage.setItem('pend',JSON.stringify(PEND))}catch(e){}};
const pendHas=(title,artist)=>PEND.some(x=>sameT(x.title,title)&&(!artist||!x.artist||skel(x.artist)==skel(artist)));
function pendAdd(p){PEND=PEND.filter(x=>!(sameT(x.title,p.title)&&skel(x.artist)==skel(p.artist)));PEND.push({...p,t:Date.now()});pendSave()}
function refreshView(){if(page&&(page.k=='al'||page.k=='ms'))rp();else if(!page&&tab==2)render()}
let pendBusy=false;
async function pendTick(){if(pendBusy||!PEND.length||D.some(d=>d.rn))return;pendBusy=true;try{
 const pid=x=>x.t+'|'+x.title;
 const r=await api('/api/watch',{items:PEND.map(x=>({id:pid(x),t:x.t,title:x.title,artist:x.artist,album:x.album?((albs().find(a=>skel(a.n)==skel(x.album))||{}).n||x.album):'',track:x.track,year:x.year,loose:!!x.loose}))});
 const F=new Map(((r&&r.found)||[]).map(f=>[f.id,f.path])),got=PEND.filter(x=>F.has(pid(x))),now=Date.now(),before=PEND.length;
 PEND=PEND.filter(x=>!F.has(pid(x))&&now-x.t<=86400000);
 if(PEND.length!==before){pendSave();refreshView()}
 if(!got.length)return;
 await load();
 const fresh=got.map(x=>F.get(pid(x)));coverFor(D.filter(d=>fresh.includes(d.p)&&d.al),fresh);
 render();refreshView();toast(got.length+(got.length==1?' song':' songs')+' found and renamed');warmDisc(got.map(x=>x.artist).filter(Boolean))
}finally{pendBusy=false}}
/* every album that just got songs: keep its picture in the covers folder, download one if it has none */
let NOCOVER=false;
async function coverFor(L,fresh){const names=[...new Set(L.map(d=>d.al).filter(Boolean))];if(!names.length)return;let done=0;
 for(const al of names){const S=D.filter(d=>!d.rn&&d.p&&d.al===al);if(!S.length)continue;const c={};S.forEach(d=>{c[d.a]=(c[d.a]||0)+1});const artist=Object.keys(c).sort((a,b)=>c[b]-c[a])[0];
  const r=await api('/api/album_cover',{artist,album:al,paths:S.map(d=>d.p),fresh:fresh||[]});if(r&&r.ok)done++}
 if(done){artV=Date.now();if(!page){render()}else if(page.k=='al'||page.k=='ar')rp()}}
setInterval(()=>{if(document.visibilityState==='visible')pendTick()},15000);
/* once: replace album pictures that were saved with a black frame */
setTimeout(async()=>{try{if(localStorage.getItem('coverfix1'))return;const r=await api('/api/cover_fix',{});if(!r||!r.ok)return;localStorage.setItem('coverfix1','1');if(r.fixed){artV=Date.now();await load();toast(r.fixed+(r.fixed==1?' album picture':' album pictures')+' repaired')}}catch(e){}},6000);
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')pendTick()});

/* ===== online album lists (remembered by the app) ===== */
const DG={};
async function discGet(n,online){const k=skel(n);if(DG[k])return DG[k];const r=await api(online?'/api/discog':'/api/discog_cached',{artist:n});if(r&&r.albums)DG[k]=r;return r}
let warming=false;
async function warmDisc(names){if(warming)return;warming=true;try{for(const n of [...new Set((names||[]).filter(Boolean))]){if(DG[skel(n)])continue;const c=await api('/api/discog_cached',{artist:n});if(c&&c.albums){DG[skel(n)]=c;continue}const r=await api('/api/discog',{artist:n});if(r&&r.albums)DG[skel(n)]=r}}catch(e){}warming=false;refreshView()}
md.addEventListener('click',e=>{if(e.target!==md)return;if(APPLYING&&md.classList.contains('prog')){api('/api/rename_stop',{});if($('pgt'))$('pgt').textContent='Canceling…';return}if(window.__qk&&window.__qk.on){window.__qk.cancel();return}if(srchOn){srchOn=false;srchTok++;md.style.display='none';toast('Canceled');if(window.srchX){const f=window.srchX;window.srchX=null;try{f()}catch(e){}}}else if(tab==3&&!page)md.style.display='none'});
async function discStart(n){const tok=++srchTok;srch('Looking for albums by '+esc(n));let r=await api('/api/discog',{artist:n});if(r.error&&tok===srchTok)r=await api('/api/discog',{artist:n});if(tok!==srchTok)return;md.style.display='none';if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}DG[skel(n)]=r;go({k:'ms',artist:n,data:r,m:0,sel:new Set(),selA:new Set(),selMode:false})}

/* ===== the albums of an artist: what you have (white), what is missing (grey) ===== */
/* which of your songs is each track of an album: the same answer on every screen. A song fills one track only.
   Songs already in the album go first (same name, then same track number, then a close name), then the rest. */
function matchTracks(al,tracks,own){const res=tracks.map(()=>-1),used=new Set(),inAl=i=>!!(D[i].al||'').trim()&&skel(D[i].al)==skel(al),noAl=i=>/^(unknown)?$/i.test((D[i].al||'').trim()),
 exact=(i,t)=>skel(baseT(D[i].t))==skel(baseT(t.title)),near=(i,t)=>sameT(D[i].t,t.title),free=own.slice().sort((a,b)=>noAl(b)-noAl(a)),mine=own.filter(inAl);
 [[mine,exact],[mine,near],[mine,(i,t,j)=>+D[i].tr===+(t.n||j+1)&&!tracks.some(x=>near(i,x))],[free,exact],[free,near]].forEach(([L,ok])=>tracks.forEach((t,j)=>{if(res[j]>=0)return;const i=L.find(i=>!used.has(i)&&ok(i,t,j));if(i!==undefined){res[j]=i;used.add(i)}}));return res}
const keyEq=(a,b)=>!!a&&!!b&&(a==b||(a.length>=6&&b.length>=6&&(a.includes(b)||b.includes(a))));
const NOTE=ic('music-note',64,'#fbf7ff');
const covU=a=>a.cover?a.cover:a.rgid?'https://coverartarchive.org/release-group/'+a.rgid+'/front-250':'';
function msCalc(P){const own=songsOf(P.artist).filter(i=>!D[i].rn).map(i=>({i,k:skel(baseT(D[i].t))})),find=t=>own.find(o=>sameT(D[o.i].t,t));
 const AA=P.data.albums.concat((P.data.singles||[]).filter(x=>!P.data.albums.some(a=>nz(a.title)==nz(x.title))).map(x=>({title:x.title,tracks:[{n:1,title:x.title}],date:x.date,year:(x.date||'').slice(0,4),cover:x.cover})));P.alb=AA.map(a=>{const M=matchTracks(a.title,a.tracks,own.map(o=>o.i)),rows=a.tracks.map((t,j)=>{const o=M[j]>=0?{i:M[j]}:null;let st='miss';if(o){const al=(D[o.i].al||'').trim();st=al&&skel(al)==skel(a.title)?'in':(!al||/^unknown$/i.test(al)?'free':'other')}else if(pendHas(t.title,P.artist))st='pend';return{t,o:o?o.i:-1,st}});return{a,rows,created:rows.some(r=>r.st=='in')}});
 P.sing=[]}
function msRowH(n,title,col,right,attr,sel){return'<div class="tk'+(sel?' sel':'')+'"'+(attr?attr+' style="cursor:pointer"':'')+'><div class="nm" style="color:'+col+'">'+(sel?'<span data-ln="'+esc(title)+'" style="display:inline-flex;padding:8px;margin:-8px;color:var(--accent)"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1"/></svg></span>':(n||''))+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:16px;color:'+col+'">'+esc(title)+'</div></div>'+(right?'<span style="color:var(--muted);display:flex;padding-right:10px">'+right+'</span>':'')+'</div>'}
const msIco=(t,i,j,nm,sz)=>'<span data-m="'+t+':'+i+':'+j+'" style="display:flex;padding:12px;margin:-12px;cursor:pointer">'+ic(nm,sz)+'</span>';
const lsGet=k=>{try{return new Set(JSON.parse(localStorage.getItem(k)||'[]'))}catch(e){return new Set()}},lsPut=(k,v)=>{try{localStorage.setItem(k,JSON.stringify([...v]))}catch(e){}};
const alHid=lsGet('hidAl'),alView=new Map(),alPick=new Set(),alKey=(P,A)=>skel(P.artist)+'|'+nz(A.title);
function hidHtml(P){const L=P.alb.filter(X=>alHid.has(alKey(P,X.a)));return L.length?'<div style="margin-top:30px;font-size:13px;opacity:.4">Hidden albums (tap to unhide)</div>'+L.map(X=>'<div data-unhide="'+encodeURIComponent(alKey(P,X.a))+'" style="padding:14px 8px;opacity:.35;cursor:pointer">'+esc(X.a.title)+'</div>').join(''):''}
function hideBar(){let b=$('hdb');if(!alPick.size){if(b)b.remove();return}if(!b){b=document.createElement('div');b.id='hdb';b.style.cssText='position:fixed;left:0;right:0;bottom:0;z-index:41;display:flex;gap:10px;padding:12px 16px calc(12px + env(safe-area-inset-bottom,0px));background:var(--background)';document.body.appendChild(b)}
 b.innerHTML='<button class="bc" style="flex:1">Cancel</button><button class="bsv" style="flex:1">Hide ('+alPick.size+')</button>';const[c,h]=b.children;c.onclick=()=>{alPick.clear();rp()};h.onclick=()=>{alPick.forEach(i=>alHid.add(alKey(page,page.alb[i].a)));lsPut('hidAl',alHid);alPick.clear();page.sel.clear();page.selA.clear();rp()}}
let hT2=null,hXY=[0,0],hHeld=0;
pg.addEventListener('pointerdown',e=>{const c=e.target.closest('[data-alb]');if(!c||!page||page.k!='ms'||e.target.closest('[data-m^="rw"],[data-m^="col"]'))return;hXY=[e.clientX,e.clientY];hT2=setTimeout(()=>{hHeld=1;alPick.add(+c.dataset.alb);rp()},500)});
pg.addEventListener('pointermove',e=>{if(Math.hypot(e.clientX-hXY[0],e.clientY-hXY[1])>8)clearTimeout(hT2)});
['pointerup','pointercancel'].forEach(n=>document.addEventListener(n,()=>{clearTimeout(hT2);setTimeout(()=>hHeld=0,200)},true));
document.addEventListener('click',e=>{if(!page||page.k!='ms')return;const u=e.target.closest('[data-unhide]'),c=e.target.closest('[data-alb]');if(u){alHid.delete(decodeURIComponent(u.dataset.unhide));lsPut('hidAl',alHid);rp()}else if(c&&(hHeld||alPick.size)){if(!hHeld){const i=+c.dataset.alb;alPick.has(i)?alPick.delete(i):alPick.add(i);rp()}hHeld=0}else return;e.stopPropagation()},true);
function msCard(P,i){const X=P.alb[i],A=X.a,W='var(--downloaded)',G='var(--not-downloaded)',r=X.rows,by=s=>r.filter(x=>x.st==s).sort((x,y)=>x.t.n-y.t.n),inn=by('in'),fr=by('free'),ot=by('other'),ms=r.filter(x=>x.st=='miss'||x.st=='pend').sort((x,y)=>x.t.n-y.t.n),tt=x=>x.o>=0?baseT(D[x.o].t):x.t.title,up=x=>'<span data-m="up:'+i+':'+r.indexOf(x)+'" role="button" aria-label="Move into this album" style="display:flex;padding:8px;margin:-8px;cursor:pointer">'+ic('update-albums',22)+'</span>';
 const row=x=>{const j=r.indexOf(x),sl=P.sel.has('a:'+i+':'+j),pick=x.st!='in',c=sl||x.st=='in'||x.st=='free'?W:G,h=x.st=='miss'?msRowH(x.t.n,x.t.title,c,msIco('cl',i,j,'cloud',24),' data-m="rw:'+i+':'+j+'"',false):x.st=='pend'?msRowH(x.t.n,x.t.title,c,msIco('pd',i,j,'download',22),' data-m="rw:'+i+':'+j+'"',false):msRowH(x.t.n,tt(x),c,'',pick?' data-m="rw:'+i+':'+j+'"':'',false);return'<div'+(sl?' class="'+(x.st=='other'?'mr':'mf')+'"':P.selA.has(i)&&x.st=='in'?' class="mf"':'')+'>'+h+'</div>'};
 const vw=alView.get(alKey(P,A))||(X.created?'miss':'all'),rows=(vw=='shut'?[]:vw=='miss'?ms:[...inn,...fr,...ot].sort((x,y)=>x.t.n-y.t.n).concat(ms)).map(row).join('');
 const arrow='<span data-m="col:'+i+':0" role="button" aria-label="Collapse" style="position:absolute;left:4px;top:50%;margin-top:-20px;padding:10px;cursor:pointer;display:flex;transform:rotate('+(vw=='all'?90:-90)+'deg)">'+ic('go-back',20)+'</span>';
 const can=fr.length||ms.some(x=>x.st=='miss'),on=P.selA.has(i);
 return'<div data-alb="'+i+'" style="position:relative;margin-bottom:34px'+(alPick.has(i)?';outline:2px solid var(--accent);border-radius:18px':'')+'"><div'+(P.selA.has(i)||r.some((x,j)=>P.sel.has('a:'+i+':'+j))?' class="mf"':'')+'><div style="display:flex;justify-content:center;padding-top:6px"><div data-m="cv:'+i+':0" style="position:relative;width:168px;height:168px;border-radius:20px;background:#3a3a3a;display:flex;align-items:center;justify-content:center;overflow:hidden;cursor:pointer;opacity:'+(X.created?'1':'.42')+'">'+NOTE+(covU(A)?'<img src="'+esc(covU(A))+'" loading="lazy" onerror="this.remove()" style="position:absolute;left:0;top:0;width:100%;height:100%;object-fit:cover">':'')+(on?'<div style="position:absolute;inset:0;background:var(--highlight-strong)"></div>':'')+(can?'<div style="position:absolute;right:8px;top:8px;width:26px;height:26px;border-radius:50%;background:'+(on?'var(--accent)':'rgba(0,0,0,.5)')+';border:2px solid #fff;display:flex;align-items:center;justify-content:center;color:#fff">'+(on?ic('check',16):'')+'</div>':'')+'</div></div><div style="text-align:center;margin:12px 16px 2px;font-size:18px;font-weight:500;color:'+(!X.created&&!fr.length&&!ot.length?G:W)+'">'+esc(A.title)+'</div><div style="position:relative;text-align:center;font-size:14px;color:var(--muted);padding:0 40px 12px">'+arrow+esc(P.artist+(A.year?' | '+A.year:'')+' | '+A.tracks.length+(A.tracks.length==1?' song':' songs'))+'</div></div>'+rows+'</div>'}
function msSingle(P,j){const x=P.sing[j],s=x.s,col=x.own?'var(--downloaded)':'var(--not-downloaded)',sl=P.sel.has('s:'+j);return'<div class="dr'+(sl?' sel':'')+'"'+(x.own||x.pend?'':' data-m="rw2:'+j+':0" style="cursor:pointer"')+'><div class="art'+(sl?' on':'')+'">'+ic('music',22)+(s.cover?'<img loading="lazy" src="'+esc(s.cover)+'" onerror="this.remove()">':'')+(sl?'<span class="tk2">'+ic('check',26)+'</span>':'')+'</div><div style="min-width:0;flex:1"><div class="t" style="color:'+col+'">'+esc(s.title)+'</div><div class="s">'+esc(s.date||'')+'</div></div>'+(x.own?'':'<span data-m="'+(x.pend?'ps':'sg')+':'+j+':0" style="display:flex;padding:12px;margin:-12px 2px -12px -12px;color:var(--muted);cursor:pointer">'+ic(x.pend?'download':'cloud',x.pend?22:24)+'</span>')+'</div>'}
function msHtml(bk){const P=page;msCalc(P);const ent=P.alb.map((x,i)=>({t:x.a.title,d:x.a.date||x.a.year||'',k:'a',i})).concat(P.sing.map((x,j)=>({t:x.s.title,d:x.s.date||'',k:'s',i:j})));
 const L=P.m==0?ent.sort((x,y)=>(y.d||'').localeCompare(x.d||'')):ord(ent,P.m).filter(x=>!x.gap);
 return'<div class="hd">'+bk+'<div class="pt">'+esc(P.artist)+'</div></div><div class="srt"><button id="psb">'+ic('sort',16)+'<span id="psl">'+(P.m==0?'Release date':NM[P.m])+'</span></button><span style="margin-left:auto;color:var(--muted);font-size:13px">'+(P.sel.size?P.sel.size+' selected':'')+'</span></div><div class="pl" style="padding:0 10px;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none">'+(L.length?L.filter(x=>x.k!='a'||!alHid.has(alKey(P,P.alb[x.i].a))).map(x=>x.k=='a'?msCard(P,x.i):msSingle(P,x.i)).join('')+hidHtml(P):'<div style="padding:24px 12px;color:var(--muted);font-size:14px">Nothing was found online for this artist.</div>')+'<div style="height:100px"></div></div>'}
function msAct(x){const[t,a,b]=x.split(':'),P=page;
 if(t=='col'){const X=P.alb[+a],k=alKey(P,X.a),vw=alView.get(k)||(X.created?'miss':'all');alView.set(k,vw=='all'?'shut':'all');rp();return}
 if(t=='cv'){const X=P.alb[+a],keys=[];X.rows.forEach((r,j)=>{if(r.st=='miss'||r.st=='free'||r.st=='pend')keys.push('a:'+a+':'+j)});if(!keys.length){toast('Nothing to add to this album');return}if(P.selA.has(+a)){P.selA.delete(+a);X.rows.forEach((r,j)=>P.sel.delete('a:'+a+':'+j))}else{P.selA.add(+a);keys.forEach(k=>P.sel.add(k))}rp();return}
 if(t=='rw'||t=='rw2'){const k=(t=='rw'?'a:'+a+':'+b:'s:'+a);if(P.sel.has(k))P.sel.delete(k);else P.sel.add(k);rp();return}
 if(t=='cl'||t=='pd'){const X=P.alb[+a],tr=X.rows[+b].t;if(t=='cl')pendAdd({title:tr.title,artist:P.artist,album:X.a.title,track:tr.n,year:X.a.year});openGoogle(tr.title+' '+P.artist);rp();return}
 if(t=='up'){retag(P.alb[+a],+b);return}
 if(t=='sg'||t=='ps'){const s=P.sing[+a].s;if(t=='sg')pendAdd({title:s.title,artist:P.artist,album:'',track:0,year:(s.date||'').slice(0,4)});openGoogle(s.title+' '+P.artist);rp()}}
function showArtist(n,first){page=null;setTab(1);go({k:'ar',n,first});const made=first.filter(a=>D.some(d=>!d.rn&&d.al===a));
 if(made.length==1){go({k:'al',n:made[0]});return}
 if(made.length)requestAnimationFrame(()=>{const el=[...pg.querySelectorAll('[data-al]')].find(e=>made.includes(decodeURIComponent(e.dataset.al)));if(el)el.scrollIntoView({block:'center'})})}
async function msNext(){const P=page,W=[],L=[];
 P.alb.forEach((X,i)=>{X.rows.forEach((r,j)=>{if(!P.sel.has('a:'+i+':'+j))return;if(r.st=='miss'||r.st=='pend')W.push({title:r.t.title,artist:P.artist,album:X.a.title,track:r.t.n,year:X.a.year});else if(r.o>=0){const d=D[r.o];d.al=X.a.title;d.tr=String(r.t.n);if(X.a.year&&!d.y)d.y=X.a.year;L.push(d)}})});
 P.sing.forEach((x,j)=>{if(P.sel.has('s:'+j)&&!x.own&&!x.pend)W.push({title:x.s.title,artist:P.artist,album:'',track:0,year:(x.s.date||'').slice(0,4)})});
 if(!W.length&&!L.length){toast('Select a song first');return}
 if(L.length&&!await persist(L))return;
 P.sel.clear();P.selA.clear();showArtist(L.length?L[0].a:P.artist,[...new Set(L.map(d=>d.al).concat(W.map(w=>w.album)).filter(Boolean))]);
 if(W.length)dlWizard(W);else toast('Album updated')}
function dlWizard(list,i){i=i||0;if(i>=list.length){md.style.display='none';render();refreshView();return}const x=list[i];
 pop('<div style="font-size:13px;color:var(--muted)">'+(i+1)+' out of '+list.length+(list.length==1?' song':' songs')+'</div><div style="font-size:18px;font-weight:500;margin:10px 0 2px;word-break:break-word">'+esc(x.title)+'</div><div style="font-size:14px;color:var(--muted);margin-bottom:18px;word-break:break-word">'+esc(x.artist+(x.album?' | '+x.album:''))+'</div><div style="display:flex;gap:10px"><button class="bc" id="wzs" style="flex:1">Skip</button><button class="bsv" id="wzd" style="flex:1">Download</button></div>',()=>{$('wzs').onclick=()=>dlWizard(list,i+1);$('wzd').onclick=()=>{pendAdd({title:x.title,artist:x.artist,album:x.album,track:x.track,year:x.year});openGoogle(x.title+' '+x.artist);dlWizard(list,i+1)}})}
async function createAlb(Xs){const art=page&&page.artist||'',L=[];Xs.forEach(X=>X.rows.forEach(r=>{if(r.st=='free'){const d=D[r.o];d.al=X.a.title;d.tr=String(r.t.n);if(X.a.year&&!d.y)d.y=X.a.year;L.push(d)}}));if(!L.length){toast('You have no songs of this album that are free of an album');return}if(!await persist(L))return;if(page&&page.k=='ms'){page.selMode=false;page.sel.clear()}toast(Xs.length==1?'Album created':Xs.length+' albums created');showArtist(L[0].a,Xs.map(X=>X.a.title));const W=[];Xs.forEach(X=>X.rows.forEach(r=>{if(r.st=='miss'||r.st=='pend')W.push({title:r.t.title,artist:art,album:X.a.title,track:r.t.n,year:X.a.year})}));if(W.length)dlWizard(W)}
function retag(X,n){const r=X.rows[n];if(D[r.o])stgToggle(r.o,X.a.title,r.t.n,X.a.year)}
/* songs marked to move into an album: nothing is written until Save; leaving the screen drops the marks */
function stgToggle(i,al,tr,year){const d=D[i];if(!page||!d)return;const S=page.stg||(page.stg=new Map());S.has(d)?S.delete(d):S.set(d,{al,tr:String(tr||''),y:year});rp()}
function upRow(n,title,i,al,year){const on=!!(page.stg&&page.stg.has(D[i]));return'<div class="tk" data-up="'+i+'" data-al2="'+encodeURIComponent(al)+'" data-tr2="'+(n||'')+'" data-y2="'+esc(year||'')+'" role="button" aria-label="Move into this album" style="cursor:pointer'+(on?';outline:1.5px solid var(--accent);outline-offset:-3px;border-radius:14px':'')+'"><span style="display:flex;padding:8px 2px 8px 8px;cursor:pointer;color:'+(on?'var(--muted)':'var(--downloaded)')+'">'+ic('update-albums',22)+'</span><div class="nm" style="color:var(--downloaded);width:26px;margin-left:-8px">'+(n||'')+'</div><div style="flex:1;min-width:0"><div class="t" style="font-size:16px;color:var(--downloaded)">'+esc(title)+'</div></div></div>'}
function stgBar(){let b=$('stg');const n=page&&page.stg?page.stg.size:0;if(!n){if(b)b.style.display='none';return}
 if(!b){b=document.createElement('div');b.id='stg';b.style.cssText='position:fixed;left:0;right:0;bottom:0;z-index:40;display:flex;gap:10px;padding:12px 16px calc(12px + env(safe-area-inset-bottom,0px));background:var(--background);border-top:1px solid var(--separator)';b.innerHTML='<button class="bc" id="stgc" style="flex:1">Cancel</button><button class="bsv" id="stgs" style="flex:1">Save</button>';document.body.appendChild(b);
  $('stgc').onclick=()=>{page.stg.clear();rp()};$('stgs').onclick=stgSave}
 b.style.display='flex'}
async function stgSave(){const P=page,L=[...P.stg],old=L.map(([d])=>snap(d));L.forEach(([d,m])=>{d.al=m.al;d.tr=m.tr;if(m.y&&!d.y)d.y=m.y});P.stg=null;stgBar();if(!await persist(L.map(x=>x[0]))){L.forEach(([d],j)=>Object.assign(d,old[j]));rp();return}toast(L.length==1?'Song moved':L.length+' songs moved');render();rp()}
document.addEventListener('click',e=>{const u=e.target.closest('[data-up]');if(!u||!page)return;e.stopPropagation();stgToggle(+u.dataset.up,decodeURIComponent(u.dataset.al2),u.dataset.tr2,u.dataset.y2)},true);

/* ===== inside an album: the plus with the missing songs, and the update button ===== */
function albFull(){const own=D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===page.n),c=own.length&&DG[skel(D[own[0]].a||'')],ol=c&&(c.albums||[]).find(a=>nz(a.title)==nz(page.n));if(!ol||!ol.tracks)return false;const M=matchTracks(page.n,ol.tracks,own);return M.every(i=>i>=0)}
function albPlusHtml(){const o=page.plus;if(!o&&albFull())return'';return'<div style="display:flex;align-items:center;margin:36px 6px 10px"><div style="flex:1;border-top:1.5px solid var(--divider)"></div><div id="albplus" role="button" aria-label="'+(o?'Hide missing songs':'Show missing songs')+'" style="margin:0 10px;cursor:pointer;display:flex"><span style="display:flex;align-items:center;justify-content:center;width:36px;height:36px;border-radius:50%;background:var(--minus)">'+ic(o?'minus':'plus',20,'var(--background)')+'</span></div><div style="flex:1;border-top:1.5px solid var(--divider)"></div></div>'+(o?albMissHtml():'')}
function albMissHtml(){const ol=page.po,all=songsOf(page.pa).filter(i=>!D[i].rn),M=matchTracks(page.n,ol.tracks,all.filter(i=>D[i].al===page.n||(page.stg&&page.stg.has(D[i])))),rest=ol.tracks.filter((t,j)=>M[j]<0),M2=matchTracks(page.n,rest,all.filter(i=>D[i].al!==page.n&&!(page.stg&&page.stg.has(D[i])))),have=rest.map((t,j)=>({t,i:M2[j]})).filter(x=>x.i>=0),miss=rest.filter((t,j)=>M2[j]<0&&!pendHas(t.title,page.pa));const S=page.ms||new Set();
 const h=have.map(x=>upRow(x.t.n,baseT(D[x.i].t),x.i,page.n,ol.year)).join('')+miss.map(t=>msRowH(t.n,t.title,'var(--not-downloaded)',ic('cloud',24),' data-m2="'+t.n+'"',S.has(t.n))).join('');
 return h?h+(S.size?'<button class="bsv" data-dl="1" style="width:100%;margin-top:10px">Download selected ('+S.size+')</button>':''):'<div style="color:var(--muted);font-size:13px;padding:6px 14px">Nothing else is missing from this album.</div>'}
async function albPlus(){if(page.plus){page.plus=false;rp();return}
 const cnt={};D.forEach(d=>{if(!d.rn&&d.al===page.n)cnt[d.a]=(cnt[d.a]||0)+1});const art=Object.keys(cnt).sort((a,b)=>cnt[b]-cnt[a])[0]||'';if(!art){toast('This album has no artist');return}
 let r=await discGet(art,false);if(!r||!r.albums){const tk=++srchTok;srch('Looking for '+esc(page.n));r=await discGet2(art,true);if(tk!==srchTok)return;md.style.display='none'}
 if(!r||!r.albums){pop('<div style="word-break:break-word">'+esc((r&&r.error)||'Could not search online')+'</div>'+okb());return}
 const k=skel(page.n),ol=r.albums.find(a=>nz(a.title)==nz(page.n))||r.albums.find(a=>skel(a.title)==k)||r.albums.find(a=>keyEq(skel(a.title),k))||await albFind(art,page.n);
 if(!ol){toast('This album was not found online');return}
 page.pa=art;page.po=ol;page.plus=true;rp()}
const updBtn=on=>'<div id="updbtn" role="button" aria-label="Update album" style="margin-left:auto;margin-right:6px;width:40px;height:40px;border-radius:50%;box-sizing:border-box;display:flex;align-items:center;justify-content:center;cursor:pointer;'+(on?'background:var(--accent);color:#fff':'border:1.5px solid var(--not-downloaded);color:var(--not-downloaded)')+'">'+ic('update-albums',22)+'</div>';
const DGF={};
async function discGet2(art,online,fast){const k=skel(art);if(DG[k])return DG[k];const c=await api('/api/discog_cached',{artist:art});if(c&&c.albums){DG[k]=c;return c}if(!online)return c;if(DGF[k]&&Date.now()-DGF[k]<600000)return null;const o=await api('/api/discog',{artist:art,fast:fast?1:0});if(o&&o.albums){DG[k]=o;return o}DGF[k]=Date.now();return o}
let warmAB=false;
async function warmAlbums(){if(warmAB)return;warmAB=true;try{const seen=new Set();for(const a of albs()){const L=D.filter(d=>!d.rn&&d.al===a.n),cnt={};L.forEach(d=>{cnt[d.a]=(cnt[d.a]||0)+1});const art=Object.keys(cnt).sort((x,y)=>cnt[y]-cnt[x])[0];if(!art||seen.has(skel(art)))continue;seen.add(skel(art));await discGet2(art,true)}}catch(e){}warmAB=false;refreshView()}
async function albFind(artist,album){const x=await api('/api/album_find',{artist,album});return x&&x.tracks?x:null}
/* share of an artist's known songs that are on the phone (only for artists already looked up online) */
function ownedKeys(data,own){const S=new Set();(data.albums||[]).forEach(a=>{const T=a.tracks||[];matchTracks(a.title,T,own).forEach((i,j)=>{if(i>=0)S.add(skel(baseT(T[j].title)))})});return S}
function pctOf(a){const c=DG[skel(a)];if(!c||!c.albums)return'';if(PCT.has(a))return PCT.get(a);const T=new Map();c.albums.forEach(x=>(x.tracks||[]).forEach(t=>T.set(skel(t.title),t.title)));if(!T.size)return'';const own=songsOf(a).map(i=>D[i]);const got=ownedKeys(c,songsOf(a)),have=[...T.values()].filter(t=>got.has(skel(baseT(t)))||own.some(d=>sameT(d.t,t))).length;const v=' | '+Math.round(100*have/T.size)+'%';PCT.set(a,v);return v}
let pctDone=0;async function warmPct(){if(pctDone)return;pctDone=1;for(const a of artists())await discGet2(a.t,false);if(tab==1)render()}
/* suggestions: tap one to see it done, then Confirm or Cancel; hold one to select and remove for good */
async function suggestions(){const L=D.filter(d=>!d.rn),S=[],K=x=>nz(x).replace(/[^\p{L}\p{N}]/gu,''),A=artists().map(x=>x.t).filter(x=>x!=='Unknown'),used=new Set();
 const add=(k,t,run)=>S.push({k,t,run}),many=(k,w)=>k+(k==1?' song ':' songs ')+w;
 const G=[];A.filter(a=>!/[,&]/.test(a)).map(a=>({a,n:songsOf(a).length,k:K(a),s:skel(a)})).sort((x,y)=>y.n-x.n).forEach(x=>{const g=G.find(g=>g[0].k==x.k||keyEq(g[0].s,x.s));if(g)g.push(x);else G.push([x])});
 G.filter(g=>g.length>1).forEach(g=>{const N=g.map(x=>x.a);add('merge:'+g.map(x=>x.k).sort().join('+'),'Merge artists: '+N.join(' / '),()=>{go({k:'mg',mode:'merge',sel:new Set(N)});mergeNext()})});
 const O=[],AL=albs(),C=await Promise.all(AL.map(al=>albCand(al.n,false)));
 AL.forEach((al,i)=>{if(C[i].length)O.push({k:'album:'+K(al.n),n:al.n,t:'Add '+many(C[i].length,'to the album "'+al.n+'"'),m:C[i]})});
 /* albums to create: 4+ tracks and at least 35% of them on the phone without an album; shown like Auto create */
 const has=new Set(AL.map(x=>skel(x.n))),gone0=new Set(((await api('/api/sg',{}))||{}).off||[]);
 for(const a of A){await new Promise(k=>setTimeout(k));if(md.style.display=='none')break;const r=await discGet2(a,false);if(!r||!r.albums)continue;const free=songsOf(a).filter(i=>!D[i].rn&&/^(unknown)?$/i.test((D[i].al||'').trim()));if(!free.length)continue;
  const found=r.albums.filter(al=>{const n=(al.tracks||[]).length;if(n<4||has.has(skel(al.title))||gone0.has('new:'+K(al.title)))return false;return matchTracks(al.title,al.tracks,free).filter(i=>i>=0).length>=.35*n});
  if(!found.length)continue;found.forEach(al=>has.add(skel(al.title)));
  add('new:'+K(a)+':'+found.map(al=>K(al.title)).sort().join('+'),found.length==1?'Create the album "'+found[0].title+'" by '+a:'Create '+found.length+' albums by '+a,()=>albShow(a,found))}
 const M=AL.map(al=>({n:al.n,L:D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===al.n)})).sort((x,y)=>y.L.length-x.L.length),gone=new Set();
 M.forEach((big,i)=>M.slice(i+1).forEach(sm=>{if(gone.has(sm.n)||gone.has(big.n))return;const same=sm.L.filter(j=>big.L.some(q=>K(baseT(D[q].t))==K(baseT(D[j].t)))).length;if(!(keyEq(skel(big.n),skel(sm.n))||(same&&same==sm.L.length&&D[sm.L[0]].a===D[big.L[0]].a)))return;gone.add(sm.n);
  O.push({k:'join:'+K(sm.n)+'>'+K(big.n),n:big.n,t:'Move the album "'+sm.n+'" into "'+big.n+'"',m:sm.L.map((j,x)=>({i:j,n:big.L.length+x+1}))})}));
 O.forEach(o=>add(o.k,o.t,()=>albAsk([o,...O.filter(p=>p!==o&&p.m.some(x=>o.m.some(y=>y.i===x.i)))])));
 const T=new Map();L.forEach(d=>T.set(K(d.t),(T.get(K(d.t))||0)+1));if([...T.values()].some(v=>v>1))add('dups','Check for duplicate songs',()=>dupStart());
 const na=L.filter(d=>!d.a||d.a==='Unknown').length;if(na)add('noartist','Rename '+many(na,'with no artist'),()=>quick());
 const nd=L.filter(d=>badY(d.y)&&!d.dm).length;if(nd)add('nodate','Add dates to '+many(nd,'without one'),()=>dateScan());
 A.map(a=>[a,songsOf(a).length]).filter(x=>x[1]>=5).sort((x,y)=>y[1]-x[1]).slice(0,5).forEach(([a])=>add('miss:'+K(a),'See which songs by '+a+' you are missing',()=>discStart(a)));
 const off=new Set(((await api('/api/sg',{}))||{}).off||[]);return S.filter(x=>!off.has(x.k)).sort((x,y)=>sgRank(x.k)-sgRank(y.k))}
const SGG=[['merge','Merge artists'],['dups','Duplicates'],['spell','Spelling'],['noartist','Songs with no artist'],['join','Merge albums'],['add','Add to albums'],['new','Create albums'],['pl','Playlists'],['nodate','Missing dates'],['miss','Missing songs']],sgRank=k=>{const p=String(k).split(':')[0],j=SGG.findIndex(g=>p.startsWith(g[0]));return j<0?7:j};
let sgTok=0;
/* looks up the albums of the artist's songs that have none. A song on several albums gets tabs in the preview */
/* the Auto create layout, showing only the albums that are passed in */
function albShow(artist,albums){go({k:'ms',artist,data:{albums,singles:[]},m:0,sel:new Set(),selA:new Set(),selMode:false})}
async function findAlbums(a){pop('<div style="color:var(--muted)">Looking for albums…</div>');const c=await discGet2(a,true);if(!c||!c.albums){pop('<div>Could not load the albums of '+esc(a)+'. Check the internet and try again.</div>'+okb());return}
 const loose=songsOf(a),made=new Set(albs().map(x=>nz(x.n))),all=c.albums.concat((c.singles||[]).filter(x=>!c.albums.some(a=>nz(a.title)==nz(x.title))).map(x=>({title:x.title,tracks:[{n:1,title:x.title}],date:x.date,year:(x.date||'').slice(0,4),cover:x.cover}))),found=all.filter(al=>!made.has(nz(al.title))&&matchTracks(al.title,al.tracks||[],loose).some(i=>i>=0));
 if(!found.length){pop('<div>No new albums found.</div>'+okb());return}
 md.style.display='none';albShow(a,found)}
document.addEventListener('click',e=>{if(e.target.closest('[data-fa]')&&page&&page.k=='ar')findAlbums(page.n)});
/* full-screen preview of the album: added songs are highlighted, numbers and order can be changed, nothing is written until Save.
   When the same songs fit more than one album, the tabs at the top choose which one they go to */
document.head.insertAdjacentHTML('beforeend','<style>.bsv{border:1.5px solid var(--accent)}#nsd{border-color:#ff5c5c}</style>');
function albAsk(opts){const v=document.createElement('div');v.style.cssText='position:fixed;inset:0;z-index:60;display:flex;flex-direction:column;background:var(--background)';document.body.appendChild(v);let k=0,R;
 const load_=()=>{const o=opts[k],M=new Map(o.m.map(x=>[x.i,x]));R=D.map((d,i)=>i).filter(i=>!D[i].rn&&(D[i].al===o.n||M.has(i))).map(i=>{const x=M.get(i);return{d:D[i],tr:x?String(x.n):D[i].tr,y:x&&x.y,add:!!x}}).sort((p,q)=>(parseInt(p.tr)||999)-(parseInt(q.tr)||999))};
 const draw=()=>{const top=v.children[1]?v.children[1].scrollTop:0;v.innerHTML='<div style="padding:48px 16px 8px"><div style="display:flex;gap:8px;overflow-x:auto">'+opts.map((o,j)=>'<button class="bt" data-o="'+j+'" style="flex:'+(j==k?'1 0 auto':'0 0 90px')+';padding:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'+(j==k?'font-size:20px;outline:1px solid var(--accent)':'opacity:.55')+'">'+esc(o.n)+'</button>').join('')+'</div></div><div style="flex:1;overflow-y:auto;padding:0 10px">'+R.map((x,j)=>'<div class="r'+(x.add?' sel':'')+'" style="gap:8px;padding:8px"><input class="in" data-n="'+j+'" inputmode="numeric" value="'+esc(x.tr||'')+'" style="width:48px;flex:none;text-align:center;padding:6px"><div class="t" style="flex:1;min-width:0">'+esc(baseT(x.d.t))+'</div><button class="bt" data-mv="'+j+',-1" style="flex:none;padding:6px 12px">▲</button><button class="bt" data-mv="'+j+',1" style="flex:none;padding:6px 12px">▼</button></div>').join('')+'</div><div class="rb" style="display:flex;position:static"><button class="bc">Cancel</button><button class="bsv">Save</button></div>';v.children[1].scrollTop=top;
  v.querySelectorAll('[data-o]').forEach(b=>b.onclick=()=>{k=+b.dataset.o;load_();draw()});
  v.querySelectorAll('[data-n]').forEach(e=>e.oninput=()=>{R[+e.dataset.n].tr=e.value.replace(/\D/g,'')});
  v.querySelectorAll('[data-mv]').forEach(b=>b.onclick=()=>{const [j,by]=b.dataset.mv.split(',').map(Number),t=j+by;if(!R[t])return;const n=R[j].tr;R[j].tr=R[t].tr;R[t].tr=n;[R[j],R[t]]=[R[t],R[j]];draw()});
  v.querySelector('.bc').onclick=()=>v.remove();
  v.querySelector('.bsv').onclick=async()=>{v.remove();const o=opts[k],old=R.map(x=>snap(x.d));R.forEach(x=>{x.d.al=o.n;x.d.tr=x.tr;if(x.y&&!x.d.y)x.d.y=x.y});if(!await persist(R.map(x=>x.d))){R.forEach((x,j)=>Object.assign(x.d,old[j]));return}render();if(page)renderPage();toast('Album saved')}};
 load_();draw()}
async function suggestPop(){pop('<div style="font-size:18px;font-weight:500">Suggestions</div><div style="color:var(--muted);margin-top:12px">Looking through your songs…</div>');await new Promise(k=>setTimeout(k,60));const tk=++sgTok;let S=await suggestions();if(tk!==sgTok||md.style.display=='none')return;const sel=new Set();let held=false,t=null;
 const draw=()=>pop('<div style="font-size:18px;font-weight:500">Suggestions</div><div style="font-size:12px;color:var(--muted);margin:4px 0 10px">Tap to preview. Hold to select.</div><div style="max-height:55vh;overflow-y:auto">'+(S.map((x,k)=>(!k||sgRank(S[k-1].k)!=sgRank(x.k)?'<div style="font-size:13px;color:var(--muted);margin:10px 0 6px">'+(SGG[sgRank(x.k)]||['','Other'])[1]+'</div>':'')+'<button class="bt" data-sg="'+k+'" style="display:block;width:100%;padding:12px;margin-bottom:8px;text-align:left;user-select:none'+(sel.has(k)?';background:var(--highlight);outline:1px solid var(--accent)':'')+'">'+(sel.has(k)?'✓ ':'')+esc(x.t)+'</button>').join('')||'<div style="color:var(--muted);padding:12px 0">No suggestions right now.</div>')+'</div><div style="display:flex;gap:10px;margin-top:10px"><button class="bc" id="sgx" style="flex:1">Close</button>'+(sel.size?'<button class="bsv" id="sgr" style="flex:1">Remove ('+sel.size+')</button>':'')+'</div>',()=>{
  $('sgx').onclick=()=>{md.style.display='none'};
  if($('sgr'))$('sgr').onclick=async e=>{e.stopPropagation();await api('/api/sg',{add:[...sel].map(k=>S[k].k)});S=S.filter((x,k)=>!sel.has(k));sel.clear();draw()};
  document.querySelectorAll('[data-sg]').forEach(b=>{const k=+b.dataset.sg,flip=()=>{const on=!sel.has(k);on?sel.add(k):sel.delete(k);if(sel.size==(on?1:0))return draw();b.style.background=on?'var(--highlight)':'';b.style.outline=on?'1px solid var(--accent)':'';b.textContent=(on?'✓ ':'')+S[k].t;$('sgr').textContent='Remove ('+sel.size+')'},stop=()=>clearTimeout(t);
   b.onpointerdown=()=>{held=false;t=setTimeout(()=>{held=true;flip()},450)};b.onpointerup=b.onpointercancel=b.onpointerleave=stop;b.oncontextmenu=e=>e.preventDefault();
   b.onclick=e=>{e.stopPropagation();if(held){held=false;return}if(sel.size){flip();return}md.style.display='none';S[k].run()}})});
 draw()}
$('sgb').onclick=suggestPop;
async function albCand(name,online,renum){const L=D.filter(d=>!d.rn&&d.al===name);if(!L.length)return[];const cnt={};L.forEach(d=>{cnt[d.a]=(cnt[d.a]||0)+1});const art=Object.keys(cnt).sort((a,b)=>cnt[b]-cnt[a])[0];if(!art)return[];const r=await discGet2(art,online);if(!r||!r.albums)return[];const k=skel(name),ol=r.albums.find(a=>skel(a.title)==k)||r.albums.find(a=>keyEq(skel(a.title),k))||(online?await albFind(art,name):null);if(!ol)return[];const out=[];songsOf(art).forEach(i=>{const d=D[i];if(d.rn||((d.al||'').trim()&&!(renum&&d.al===name)))return;const t=ol.tracks.find(t=>sameT(d.t,t.title));if(t)out.push({i,n:t.n,y:ol.year})});return out}
async function updCheck(){const n=page&&page.k=='al'?page.n:null;if(n===null)return;const c=(await albCand(n,true,1)).filter(x=>D[x.i].al!==n||String(x.n)!==D[x.i].tr);if(!page||page.k!='al'||page.n!==n)return;page.cand=c;const b=$('updbtn');if(b){const on=c.length>0;b.style.background=on?'var(--accent)':'';b.style.color=on?'#fff':'var(--not-downloaded)';b.style.border=on?'none':'1.5px solid var(--not-downloaded)'}}
async function updApply(){const c=page.cand||[];if(!c.length){toast('Nothing to update in this album');return}const n=page.n;albPreview(c.map(x=>({d:D[x.i],k:0,opts:[{al:n,tr:String(x.n),y:x.y}]})))}
/* nothing is written until Save. New songs are highlighted whole, a changed number only on the number, new albums on the title */
function albPreview(C){const v=document.createElement('div');v.style.cssText='position:fixed;inset:0;z-index:60;display:flex;flex-direction:column;background:var(--background)';document.body.appendChild(v);
 const minus=a=>'<span '+a+' style="flex:none;width:24px;height:24px;border-radius:50%;background:#ff5c5c;display:inline-flex;align-items:center;justify-content:center"><span style="width:12px;height:3px;border-radius:2px;background:var(--background)"></span></span>',hl='background:var(--highlight);border-radius:8px';
 const draw=()=>{const top=v.firstChild?v.firstChild.scrollTop:0,G=new Map(),moving=new Set(C.map(c=>c.d));C.forEach(c=>{const n=c.opts[c.k].al;(G.get(n)||G.set(n,[]).get(n)).push(c)});
  v.innerHTML='<div style="flex:1;overflow-y:auto;padding:48px 12px 12px">'+([...G].map(([n,L])=>{const stay=D.filter(d=>!d.rn&&d.al===n&&!moving.has(d)),fresh=!D.some(d=>!d.rn&&d.al===n);
   const R=stay.map(d=>({d,tr:d.tr})).concat(L.map(c=>({d:c.d,tr:c.opts[c.k].tr,c}))).sort((x,y)=>(+x.tr||999)-(+y.tr||999));
   return'<div style="display:flex;gap:8px;align-items:center;padding:10px 8px;margin-top:18px;'+(fresh?hl:'')+'"><div class="t f-album" style="flex:1;min-width:0;white-space:normal;font-size:19px">'+esc(n)+(fresh?' <small>new</small>':'')+'</div>'+minus('data-xa="'+esc(n)+'"')+'</div>'+R.map(x=>{const c=x.c,j=c?C.indexOf(c):-1,added=c&&x.d.al!==n,num=c&&!added&&x.d.tr!==x.tr;
    return'<div style="display:flex;gap:8px;align-items:center;padding:9px 8px;'+(added?hl:'')+'">'+(c&&c.opts.length>1?'<span data-sw="'+j+'" style="flex:none;width:24px">'+ic('Update_Albums',22)+'</span>':'<span style="flex:none;width:24px"></span>')+'<span style="flex:none;width:28px;text-align:center;'+(num?hl+';outline:1px solid var(--accent)':'')+'">'+esc(x.tr||'-')+'</span><div class="t" style="flex:1;min-width:0">'+esc(baseT(x.d.t))+'</div>'+(c?minus('data-xs="'+j+'"'):'<span style="width:24px"></span>')+'</div>'}).join('')}).join('')||'<div style="color:var(--muted)">No changes left.</div>')+'</div><div style="display:flex;justify-content:space-between;gap:10px;padding:12px 16px calc(12px + env(safe-area-inset-bottom))"><button class="bc" style="flex:none;padding:10px 24px">Cancel</button><button class="bsv" style="flex:none;padding:10px 28px">Save</button></div>';
  v.firstChild.scrollTop=top;
  v.querySelectorAll('[data-xa]').forEach(b=>b.onclick=()=>{C=C.filter(c=>c.opts[c.k].al!==b.dataset.xa);draw()});
  v.querySelectorAll('[data-xs]').forEach(b=>b.onclick=()=>{C.splice(+b.dataset.xs,1);draw()});
  v.querySelectorAll('[data-sw]').forEach(b=>b.onclick=()=>{const c=C[+b.dataset.sw];c.k=(c.k+1)%c.opts.length;draw()});
  v.querySelector('.bc').onclick=()=>v.remove();
  v.querySelector('.bsv').onclick=async()=>{v.remove();if(!C.length)return;const L=C.map(c=>c.d),old=L.map(snap);C.forEach(c=>{const o=c.opts[c.k];c.d.al=o.al;c.d.tr=o.tr;if(o.y&&!c.d.y)c.d.y=o.y});if(!await persist(L)){L.forEach((d,j)=>Object.assign(d,old[j]));return}render();if(page)renderPage();toast('Albums saved')}};
 draw()}
/* what would change for one artist: loose songs get their album(s), songs already in one get its official number */
let lpT=null,lpHit=false;const lpStop=()=>clearTimeout(lpT);
document.addEventListener('pointerdown',e=>{lpHit=false;const c=e.target.closest('[data-m2]');if(!c||!page||page.k!='al'||e.target.closest('[data-ln]'))return;lpT=setTimeout(()=>{lpHit=true;const n=+c.dataset.m2,S=page.ms||(page.ms=new Set());S.has(n)?S.delete(n):S.add(n);rp()},450)},true);
['pointerup','pointercancel','scroll','touchmove'].forEach(n=>document.addEventListener(n,lpStop,true));
document.addEventListener('click',e=>{const stop=()=>{e.preventDefault();e.stopPropagation()},ln=e.target.closest('[data-ln]');
 if(ln){stop();linkPick(ln.dataset.ln,page.k=='al'?page.pa:page.k=='ms'?page.artist:page.n,page.k=='al'?page.n:'');return}
 if(!page||page.k!='al')return;const c=e.target.closest('[data-m2]'),dl=e.target.closest('[data-dl]');
 if(c&&(lpHit||(page.ms&&page.ms.size))){stop();if(!lpHit){const n=+c.dataset.m2;page.ms.has(n)?page.ms.delete(n):page.ms.add(n);rp()}lpHit=false;return}
 if(dl){stop();const L=page.po.tracks.filter(t=>page.ms.has(t.n));L.forEach(t=>pendAdd({title:t.title,artist:page.pa,album:page.n,track:t.n,year:page.po.year}));page.ms.clear();if(L[0])openGoogle(L[0].title+' '+page.pa);rp()}},true);
/* pick which of your songs a missing track really is */
function linkPick(title,artist,here){if(!artist)return;const v=document.createElement('div');v.id='lkv';v.style.cssText='position:fixed;inset:0;z-index:55;display:flex;flex-direction:column;background:var(--background)';document.body.appendChild(v);
 const row=(k,t)=>'<div data-k="'+k+'" class="t" style="padding:13px 10px;white-space:normal">'+esc(t)+'</div>';
 const songs=a=>{const L=songsOf(a).map(i=>D[i]).filter(d=>!d.rn).sort((x,y)=>x.t.localeCompare(y.t));v.innerHTML='<div class="hd ov"><div class="bk" role="button" aria-label="Back">'+ic('go-back',28)+'</div></div><div class="pl ov" style="overflow-y:auto;padding-left:10px;padding-right:10px"><div class="pt" style="padding:0 10px 14px">'+esc(a)+'</div>'+L.map((d,k)=>row(k,d.t)).join('')+'<div style="height:60px"></div></div>';v.querySelector('.bk').onclick=()=>v.remove();
  v.querySelectorAll('[data-k]').forEach(el=>el.onclick=()=>{const d=L[+el.dataset.k];pop('<div style="font-size:16px;line-height:1.5">Link <b>'+esc(d.t)+'</b> to <b>'+esc(title)+'</b>?</div><div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="lkx" style="flex:1">Cancel</button><button class="bsv" id="lko" style="flex:1">Confirm</button></div>',()=>{md.style.zIndex=70;$('lkx').onclick=()=>{md.style.display='none'};$('lko').onclick=async()=>{md.style.display='none';v.remove();const x=await api('/api/links',{title:nz(d.t),track:skel(baseT(title))});LINKS=x.links||LINKS;PCT.clear();
    const c=await discGet2(artist,true),opts=[];((c&&c.albums)||[]).forEach(al=>al.tracks.forEach((t,j)=>{if(skel(baseT(t.title))==skel(baseT(title))&&!opts.some(o=>o.al===al.title))opts.push({al:al.title,tr:String(t.n||j+1),y:al.year})}));
    if(here)opts.sort((p,q)=>(skel(q.al)==skel(here))-(skel(p.al)==skel(here)));render();if(page)renderPage();if(opts.length)albPreview([{d,k:0,opts}]);else toast('Linked')}})})};
 songs(artist)}
async function albumPlan(a){const c=await discGet2(a,true);if(!c||!c.albums)return null;const L=songsOf(a).map(i=>D[i]).filter(d=>!d.rn),have=albs().map(x=>x.n),name=t=>have.find(h=>skel(h)==skel(t))||t;
 const M=c.albums.map(al=>({al,hit:new Map()}));M.forEach(m=>L.forEach(d=>{const j=(m.al.tracks||[]).findIndex(t=>sameT(d.t,t.title));if(j>=0)m.hit.set(d,{al:name(m.al.title),tr:String(m.al.tracks[j].n||j+1),y:m.al.year})}));
 M.sort((x,y)=>(y.al.tracks.length>3)-(x.al.tracks.length>3)||y.hit.size-x.hit.size);
 const out=[];L.forEach(d=>{let o=M.filter(m=>m.hit.has(d)).map(m=>m.hit.get(d));o=o.filter((x,k)=>o.findIndex(y=>y.al===x.al)===k);
  if((d.al||'').trim()){o=o.filter(x=>skel(x.al)==skel(d.al)).slice(0,1).map(x=>({...x,al:d.al}));if(o[0]&&o[0].tr!==d.tr)out.push({d,k:0,opts:o})}else if(o.length)out.push({d,k:0,opts:o})});return out}
function autoAlbums(){const A=artists().map(x=>x.t).filter(x=>x!=='Unknown').sort((x,y)=>x.localeCompare(y)),sel=new Set();
 pop('<div style="font-size:18px;font-weight:500;margin-bottom:8px">Choose artists</div><div style="max-height:55vh;overflow-y:auto">'+A.map((a,k)=>'<div data-aa="'+k+'" class="t f-artist" style="padding:11px 8px">'+esc(a)+'</div>').join('')+'</div><div style="display:flex;gap:8px;margin-top:10px"><button class="bc" id="aax" style="flex:1">Cancel</button><button class="bc" id="aaa" style="flex:1">All</button><button class="bsv" id="aan" style="flex:1">Next</button></div>',()=>{
  const paint=el=>{const on=sel.has(+el.dataset.aa);el.style.background=on?'var(--highlight)':'';el.textContent=(on?'✓ ':'')+A[+el.dataset.aa]},rows=()=>document.querySelectorAll('[data-aa]');
  rows().forEach(el=>el.onclick=e=>{e.stopPropagation();const k=+el.dataset.aa;sel.has(k)?sel.delete(k):sel.add(k);paint(el)});
  $('aax').onclick=()=>{md.style.display='none'};
  $('aaa').onclick=e=>{e.stopPropagation();const all=sel.size<A.length;A.forEach((a,k)=>all?sel.add(k):sel.delete(k));rows().forEach(paint)};
  $('aan').onclick=async e=>{e.stopPropagation();if(!sel.size){toast('Choose at least one artist');return}const Q=[...sel].map(k=>A[k]),C=[],seen=new Set();let done=0,failed=0,stop=false;
   pop('<div id="aap" style="font-size:16px"></div><button class="bc" id="aas" style="width:100%;margin-top:12px">Cancel</button>',()=>{$('aas').onclick=()=>{stop=true;md.style.display='none'}});
   const work=async()=>{while(Q.length&&!stop&&md.style.display!=='none'){const P=await albumPlan(Q.shift()).catch(()=>null);if(P)P.forEach(c=>{if(!seen.has(c.d)){seen.add(c.d);C.push(c)}});else failed++;done++;if($('aap'))$('aap').textContent='Looking up albums… '+done+'/'+sel.size}};
   await Promise.all(Array.from({length:4},work));if(stop||done<sel.size)return;md.style.display='none';if(failed)toast(failed+(failed==1?' artist':' artists')+' could not be looked up');if(C.length)albPreview(C);else if(!failed)toast('Everything is already up to date')}})}
/* ===== Auto update date: songs with no year (or the fake 1970) get the real release year from the online albums ===== */
const badY=y=>{y=String(y||'').trim();return !/^\d{4}$/.test(y)||+y<1900||y==='1970'};
const goodY=y=>/^\d{4}$/.test(String(y||''))&&+y>=1900&&+y<=new Date().getFullYear()+1&&String(y)!=='1970';
function yearFor(d,data){if(!data||!data.albums)return'';const al=skel(d.al||''),own=al?data.albums.find(a=>skel(a.title)==al||keyEq(skel(a.title),al)):null;
 if(own&&goodY(own.year))return own.year;const ys=[];data.albums.forEach(a=>{if(goodY(a.year)&&(a.tracks||[]).some(t=>sameT(d.t,t.title)))ys.push(a.year)});(data.singles||[]).forEach(x=>{const y=String(x.date||'').slice(0,4);if(goodY(y)&&sameT(d.t,x.title))ys.push(y)});return ys.sort()[0]||''}
async function dateScan(){const sc=scopeSet(),idx=D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].p&&!D[i].dm&&badY(D[i].y)&&(!sc||sc.has(D[i].p)));if(!idx.length){toast(sc?'Every song you are looking at already has a date':'Every song already has a date');return}
 const tk=++srchTok,byA=new Map();idx.forEach(i=>{const d=D[i],t=String(d.t||''),j=t.lastIndexOf(' - '),a=(d.a&&d.a!=='Unknown'?d.a:(j>0?t.slice(j+3).split(', ')[0]:''))||'';const k=skel(a);if(!byA.has(k))byA.set(k,{a,L:[]});byA.get(k).L.push(i)});
 const res=new Map();let done=0;const apply=(g,data)=>g.L.forEach(i=>{const y=yearFor(D[i],data);if(y)res.set(i,y)});
 /* artists already looked up are filled in first, so the bar counts only real work */
 const A=[];await Promise.all([...byA.values()].map(async g=>{let c=null;if(g.a)try{c=await discGet2(g.a,false)}catch(e){}c?apply(g,c):A.push(g)}));if(tk!==srchTok)return;const pct=()=>A.length?Math.round(100*done/A.length):100;
 const show=()=>{pop('<div style="font-size:18px;font-weight:500">Looking for release dates</div><div style="margin-top:22px;font-size:13px;color:var(--muted);text-align:right">'+pct()+'%</div><div style="height:8px;background:var(--border);border-radius:4px;margin-top:6px"><div style="height:8px;width:'+pct()+'%;background:var(--accent);border-radius:4px"></div></div><div style="color:var(--muted);margin-top:12px;font-size:13px">'+idx.length+' songs without a date. Tap outside this box to cancel.</div>');srchOn=true};
 show();let n=0;const work=async()=>{while(n<A.length&&tk===srchTok){const g=A[n++];let data=null;if(g.a)try{data=await discGet2(g.a,true,1)}catch(e){}apply(g,data);done++;if(tk===srchTok)show()}};
 await Promise.race([Promise.all(Array.from({length:5},work)),new Promise(r=>{const w=setInterval(()=>{if(tk!==srchTok){clearInterval(w);r()}else if(done>=A.length)clearInterval(w)},100)})]);if(tk!==srchTok){srchOn=false;return}
 md.style.display='none';srchOn=false;
 const ch=[],un=[];idx.forEach(i=>{if(res.has(i))ch.push({i,y:res.get(i),old:D[i].y||''});else un.push({i})});dateSheet(ch.concat(un.map(x=>({i:x.i,y:''}))))}
async function dtApply(){const L=page.ch.map(x=>{const d=D[x.i];d.y=x.y;return d});page=null;renderPage();if(L.length&&!await persist(L))return;await dateMark(L);toast(L.length+(L.length==1?' song':' songs')+' updated');render()}
async function updList(){const tk=++srchTok;srch('Checking your albums');const out=[];for(const a of albs()){if(tk!==srchTok)return;const c=await albCand(a.n,true);if(c.length)out.push({n:a.n,p:a.p,k:c.length})}if(tk!==srchTok)return;md.style.display='none';go({k:'upl',list:out})}

/* ===== Download tab ===== */
let DQ='';
function renderDl(){ls.innerHTML='<div style="padding:16px 14px 0"><div style="display:flex;gap:8px;align-items:center"><input class="in" id="dq" placeholder="Song name and artist" autocomplete="off" value="'+esc(DQ)+'" style="flex:1;margin:0"><button class="bsv" id="dgo" style="flex:none;padding:0 18px;height:44px">Search</button></div><div id="dsg" style="margin-top:14px"></div></div>';dsug()}
function dsug(){const q=DQ.trim(),el=$('dsg');if(!el)return;if(!q){el.innerHTML='<div style="color:var(--muted);font-size:13px;line-height:1.45;padding:8px 2px">Type a song to see if you already have it. Greek and English spellings both work.</div>';return}
 const k=skel(q),m=D.filter(d=>!d.rn||true).filter(d=>skel(baseT(d.t)).includes(k)||skel(d.t+' '+(d.a||'')).includes(k)).slice(0,40);
 el.innerHTML='<div style="color:var(--muted);font-size:12px;margin:0 2px 6px">'+(m.length?m.length+(m.length==1?' song':' songs')+' like this on your phone':'Nothing like this on your phone')+'</div>'+m.map(d=>'<div class="dr" data-ds="'+D.indexOf(d)+'" style="cursor:pointer">'+tl(0,d.p||d.ap)+'<div style="min-width:0;flex:1"><div class="t">'+esc(baseT(d.t)||d.t)+'</div><div class="s">'+esc(d.a||'')+'</div></div></div>').join('')}
function dgoGo(){const q=DQ.trim();if(!q){toast('Type a song first');return}pendAdd({title:q,artist:'',album:'',track:0,year:'',loose:1});openGoogle(q)}
ls.addEventListener('input',e=>{if(e.target.id=='dq'){DQ=e.target.value;dsug()}});
let HLI=-1;
function hlClear(){if(HLI>=0){document.querySelectorAll('.sel[data-i="'+HLI+'"]').forEach(x=>x.classList.remove('sel'));HLI=-1}}
document.addEventListener('pointerdown',()=>{if(HLI>=0)setTimeout(hlClear,0)},true);
function dlOpen(i){const d=D[i];if(!d)return;const ar=(d.a||'').trim(),al=(d.al||'').trim();
 if(!ar||ar==='Unknown'){pick(i);return}
 goTab(1);go({k:'ar',n:ar});if(al)go({k:'al',n:al});
 const r=pg.querySelector('[data-i="'+i+'"]');if(r){HLI=i;r.classList.add('sel');r.scrollIntoView({block:'center'})}}
ls.addEventListener('click',e=>{if(e.target.closest('#dgo')){dgoGo();return}const x=e.target.closest('[data-ds]');if(x)dlOpen(+x.dataset.ds)});
ls.addEventListener('keydown',e=>{if(e.target.id=='dq'&&e.key=='Enter'){e.preventDefault();dgoGo()}});
function autoOrManual(){pop('<div style="font-size:18px;font-weight:500">Create new album</div><button class="bsv" id="am1" style="width:100%;margin:14px 0 10px;flex:none">Auto create</button><button class="bc" id="am2" style="width:100%;flex:none">Manual</button><div style="font-size:13px;color:var(--muted);margin-top:12px;line-height:1.45">Auto create builds the albums from songs you already have, using the album lists found online.</div>',()=>{$('am1').onclick=()=>{md.style.display='none';mergeArtists('auto')};$('am2').onclick=()=>{md.style.display='none';newAlbum()}})}
function artNameEdit(){const old=page.n;pop('<div style="font-size:18px;font-weight:500;margin-bottom:12px">Artist name</div><input id="aen" class="in" style="width:100%;box-sizing:border-box" value="'+esc(old).replace(/"/g,'&quot;')+'"><div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="aec">Cancel</button><button class="bsv" id="aes" style="flex:1">Save</button></div>',()=>{const el=$('aen');el.focus();el.select();$('aec').onclick=()=>md.style.display='none';const sv=async()=>{const nn=el.value.trim();if(!nn||nn===old){md.style.display='none';return}const L=D.filter(d=>!d.rn&&(d.a||'Unknown')===old),had=D.some(d=>!d.rn&&d.a===nn&&!L.includes(d));L.forEach(d=>{d.a=nn});md.style.display='none';if(!await persist(L)){L.forEach(d=>{d.a=d._o.a});return}page.n=nn;render();renderPage();toast(had?'Merged into '+nn:'Renamed to '+nn)};$('aes').onclick=sv;el.onkeydown=ev=>{if(ev.key=='Enter')sv()}})}
function mergeArtists(mode){if((mode=='miss'||mode=='auto')&&page&&page.k=='ar'&&page.n!=='Unknown'){discStart(page.n);return}go({k:'mg',mode:mode||'merge',sel:new Set(page&&page.k=='ar'&&page.n!=='Unknown'?[page.n]:[])})}
function mergeNext(){const sel=[...page.sel];if(sel.length<2){toast('Select at least two artists');return}
pop('<div style="font-size:18px;font-weight:500">Merge '+sel.length+' artists</div><div style="font-size:13px;color:var(--muted);margin:12px 0 6px">Name for the merged artist (tap one to use it)</div><div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px">'+sel.map(n=>'<span class="mgc" data-n="'+encodeURIComponent(n)+'" style="background:var(--tile);border-radius:12px;padding:4px 10px;font-size:13px;cursor:pointer">'+esc(n)+'</span>').join('')+'</div><input class="in" id="mgn" autocomplete="off"><div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="mgx">Cancel</button><button class="bsv" id="mgs">Merge</button></div>',()=>{const i=$('mgn');cd.querySelectorAll('.mgc').forEach(c=>c.onclick=()=>{i.value=decodeURIComponent(c.dataset.n)});$('mgx').onclick=()=>{md.style.display='none'};$('mgs').onclick=()=>{const v=i.value.trim();if(!v){toast('Write the new artist name');return}md.style.display='none';mergeDo(new Set(sel),v)}})}
async function mergeDo(sel,name){const S=new Set([...sel].map(nz)),L=[];D.forEach(d=>{if(d.rn||!d.p)return;const t=String(d.t||''),i=t.lastIndexOf(' - ');let hit=0;
if(i>0){const tr=t.slice(i+3).split(', ').map(x=>x.trim()).filter(Boolean),out=[];tr.forEach(x=>{if(S.has(nz(x))){hit=1;if(!out.some(y=>nz(y)==nz(name)))out.push(name)}else if(!out.some(y=>nz(y)==nz(x)))out.push(x)});if(hit){d.t=t.slice(0,i)+' - '+out.join(', ');d.a=out[0]}}
if(!hit&&S.has(nz(d.a||''))){setArtist(d,name);hit=1}
if(hit)L.push(d)});
if(!L.length){toast('No songs to change');return}
{let lc=[];[...sel].forEach(o=>{if(nz(o)!==nz(name)){lc=lc.concat(relink(o,name));LNK[nz(o)]=name}});lnkSave();if(lc.length)snack(lc.length+(lc.length==1?' song in the renaming list now uses':' songs in the renaming list now use')+' "'+name+'"',()=>{lc.forEach(c=>{c.d.t=c.was.t;c.d.a=c.was.a;if(c.was.ed)c.d.ed=c.was.ed;else delete c.d.ed});[...sel].forEach(o=>delete LNK[nz(o)]);lnkSave();if(page&&page.k=='rn')rp()})}
if(!await persist(L))return;const n=L.length;goTab(1);go({k:'ar',n:name});toast(n+(n==1?' song':' songs')+' now '+(n==1?'belongs':'belong')+' to '+name)}
function addArtist(){const inPa=page&&page.k=='pa';pop('<div style="font-size:18px;font-weight:500">Add new artist</div><div style="font-size:13px;color:var(--muted);margin-top:14px">Artist name</div><input class="in" id="nm" autocomplete="off"><div id="er" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 8px"></div><div style="display:flex;gap:10px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">'+(inPa?'Save':'Next')+'</button></div>',()=>{const i=$('nm'),er=$('er');i.focus();i.oninput=()=>er.textContent='';$('ac').onclick=()=>{md.style.display='none'};$('ax').onclick=()=>{const v=i.value.trim();if(!v){er.textContent='Enter an artist name';return}if(D.some(d=>(d.a||'').toLowerCase()==v.toLowerCase())){er.textContent='That artist already exists';return}md.style.display='none';if(inPa)finish(page.src||page.prev,v);else go(np({k:'pk',mode:'new',target:v}))}})}
function smoothBar(){const t0=performance.now();let v=0,fin=0,stop=0,res=null,last=-1,done=0;
 const end=()=>{done=1;if(res)res()};
 const upd=()=>{const pc=$('pc'),pb=$('pb');if(!pc||!pb)return false;const n=Math.round(v);if(n!==last){last=n;pc.textContent=n+'%'}pb.style.width=v.toFixed(2)+'%';return true};
 const step=now=>{if(stop){done=1;return}const tg=fin?100:90*(1-Math.exp(-(now-t0)/9000));v+=(tg-v)*(fin?.16:.05);if(v>99.6)v=100;if(!upd()){end();return}if(fin&&v>=100){end();return}requestAnimationFrame(step)};
 requestAnimationFrame(step);
 return{stop:()=>{stop=1},finish:()=>new Promise(r=>{if(done){r();return}res=r;fin=1})}}
const scopeSet=()=>{if(tab!=0||page)return null;if(msOn&&msel.size)return new Set([...msel].map(i=>D[i]&&D[i].p).filter(Boolean));if((q||'').trim()||vf||tagQ())return new Set(items().filter(x=>x.i!==undefined&&D[x.i]&&D[x.i].p).map(x=>D[x.i].p));return null};   /* when the screen shows only some songs (selection, search, filter), an action works on those songs only */
async function quick(only){UG=null;const scope=only?null:scopeSet(),lim=only||scope;SK=[];ps.clear();let p=0;pop('<div style="font-size:18px;font-weight:500">Renaming songs</div><div style="margin-top:22px;font-size:13px;color:var(--muted);text-align:right" id="pc">0%</div><div style="height:8px;background:var(--border);border-radius:4px;margin-top:6px"><div id="pb" style="height:8px;width:0;background:var(--accent);border-radius:4px;will-change:width"></div></div><div style="color:var(--muted);margin-top:12px;font-size:13px">Checking your songs…</div>');
const SB=smoothBar();
/* tapping outside the box cancels; leaving the app for a while and coming back asks again (the first answer may never arrive) */
const Q=window.__qk={on:true,hid:0,cancelled:false,cancel(){if(!Q.on)return;Q.on=false;Q.cancelled=true;SB.stop();document.removeEventListener('visibilitychange',Q.vis);md.style.display='none';toast('Rename canceled')},
  vis(){if(document.visibilityState==='hidden'){Q.hid=Q.hid||Date.now()}else{const away=Q.hid?Date.now()-Q.hid:0;Q.hid=0;if(Q.on&&away>4000&&Q.again)Q.again()}}};
document.addEventListener('visibilitychange',Q.vis);
const r=await new Promise(res=>{api('/api/rename_plan',{web:false}).then(res);Q.again=()=>{Q.again=null;api('/api/rename_plan',{web:false}).then(res)}});
document.removeEventListener('visibilitychange',Q.vis);
if(Q.cancelled)return;Q.on=false;
if(lim&&!r.error){r.items=(r.items||[]).filter(it=>lim.has(it.src));r.rev=(r.rev||[]).filter(x=>lim.has(x.path));r.todo=r.rev.length?r.todo:0}
if(r.error)SB.stop();
const none=!lim&&(r.error?/^There are no songs to rename/.test(r.error):!(r.items||[]).length&&!(r.rev||[]).length&&!D.some(d=>!d.rn&&d.ma=='review'));
if(none){SB.stop();md.style.display='none';await review(true,r.error||'No songs need renaming.');return}
if(r.error){pop('<div style="word-break:break-word;white-space:pre-wrap">'+esc(r.error)+'</div>'+okb());return}
if(only&&!(r.items||[]).length&&!(r.rev||[]).length){SB.stop();md.style.display='none';await api('/api/mark_review',{paths:[...only]});await load();toast('These songs could not be renamed. They are in To review');return}
if(scope&&!(r.items||[]).length&&!(r.rev||[]).length){SB.stop();md.style.display='none';toast('Nothing to rename in the songs you are looking at');return}
if(!lim)skSave(new Set());
await SB.finish();await new Promise(s=>setTimeout(s,250));if(Q.cancelled)return;
D=D.filter(d=>!d.rn);D=r.items.map(it=>({t:it.title,a:it.artist,al:it.album||'',g:it.genre||'',y:it.year||'',tr:it.track||'',len:it.len||'',f:FM[it.format]||it.format,sz:it.size||'',p:'',ap:it.src||'',old:stem(it.old),of:it.old,new:it.new,rc:it.recheck?1:0,rn:1})).concat(D);
md.style.display='none';pend={};sync();pn.style.display='none';cur=-1;page=null;D.forEach(lnkApply);go({k:'rn',rev:r.rev||[],rt:0,retry:only?[...only]:null,scope:!!lim});render();webStart(r);}
/* ===== step 2 of renaming: the songs it could not place are searched for online in the background ===== */
const WS={on:false,id:0,since:0,done:0,total:0,found:0,tm:null,el:null};
function wsBar(){let e=WS.el;if(!e){e=WS.el=document.createElement('div');e.className='wsb';e.innerHTML='<div class="wt"><span id="wst">Searching online for the rest of the songs</span><span id="wsp">0%</span></div><div class="wl"><i id="wsi"></i></div><button class="bc" id="wsk" style="margin-top:10px;width:100%;flex:none;padding:8px">Skip</button>';document.body.appendChild(e);$('wsk').onclick=webSkip}
 const show=(WS.on||WS.fin)&&page&&page.k=='rn';e.style.display=show?'block':'none';if(!show)return;
 const pc=WS.total?Math.round(100*WS.done/WS.total):0;$('wsp').textContent=(WS.on?pc:100)+'%';$('wsi').style.width=(WS.on?pc:100)+'%';$('wsk').style.display=WS.on?'block':'none';$('wst').textContent=WS.on?'Searching online for the rest of the songs ('+WS.found+' found)':'Online search finished: '+WS.found+' found'}
let apTok=0;
async function artProgFill(){const e=$('aprog');if(!e||!page||page.k!='ar'||!page.n||page.n==='Unknown')return;const name=page.n,tok=++apTok;
 const data=await discGet2(name,true);if(tok!==apTok||!page||page.k!='ar'||page.n!==name||!$('aprog')||!data||!data.albums)return;
 const keys=new Map(),add=t=>{const k=skel(baseT(t));if(k&&!keys.has(k))keys.set(k,t)};(data.albums||[]).forEach(a=>(a.tracks||[]).forEach(t=>add(t.title)));(data.singles||[]).forEach(x=>add(x.title));
 const own=songsOf(name),got=ownedKeys(data,own);let have=0;keys.forEach((v,k)=>{if(got.has(k)||own.some(i=>sameT(D[i].t,v)))have++});const tot=keys.size;if(!tot)return;const pc=Math.round(100*have/tot);
 $('aprog').innerHTML='<div style="height:7px;border-radius:4px;background:var(--border,#3a3f55);overflow:hidden"><div id="aprb" style="height:100%;width:0;background:#3ecf6e;border-radius:4px;transition:width .7s ease-out"></div></div><div style="font-size:12px;color:var(--muted);margin-top:6px">'+have+' of '+tot+' songs ('+pc+'%)</div><button class="bt" data-fa="1" style="width:100%;padding:11px;margin-top:10px">Find albums</button>';requestAnimationFrame(()=>requestAnimationFrame(()=>{const b=$('aprb');if(b)b.style.width=pc+'%'}))}
/* a page or a list that is drawn again (skip, remove, a song found online, ...) stays where you were; it only goes back to the top when it is a different page, tab, search or sort */
const rpg0=renderPage;let rpgPg=null,rpgKey=null;
renderPage=function(){const pl=pg.querySelector('.pl,#pkl'),key=page?page.k+'|'+page.rt+'|'+(page.dtt||''):null,keep=page&&page===rpgPg&&key===rpgKey&&pl?pl.scrollTop:0;rpg0.apply(this,arguments);rpgPg=page;rpgKey=key;if(keep>0){const n=pg.querySelector('.pl,#pkl');if(n)n.scrollTop=keep}wsBar();artProgFill()};
const rnd0=render;let rndKey=null;
render=function(){const key=tab+'|'+q+'|'+m+'|'+vf+'|'+tagF+'|'+ALBV,st=ls.scrollTop,same=key===rndKey;rnd0.apply(this,arguments);rndKey=key;if(same&&st>0&&ls.scrollTop!==st)ls.scrollTop=st};
function mkRn(it){return{t:it.title,a:it.artist,al:it.album||'',g:it.genre||'',y:it.year||'',tr:it.track||'',len:it.len||'',f:FM[it.format]||it.format,sz:it.size||'',p:'',ap:it.src||'',old:stem(it.old),of:it.old,new:it.new,rc:0,rn:1,web:1}}
async function wsPoll(){if(!WS.on)return;const id=WS.id,r=await api('/api/rename_web_status',{since:WS.since});if(!WS.on||id!==WS.id||!r||r.error)return;
 if(r.id!==undefined&&WS.srv!==undefined&&r.id!==WS.srv)return;
 WS.since=r.n;WS.done=r.done;WS.total=r.total||WS.total;
 if(r.found&&r.found.length){const gone=new Set();r.found.forEach(it=>{const x=mkRn(it);lnkApply(x);D.push(x);gone.add(it.src);WS.found++});if(page&&page.k=='rn'){page.rev=(page.rev||[]).filter(x=>!gone.has(x.path))}}
 if(!r.running){WS.on=false;WS.fin=true;clearInterval(WS.tm);WS.tm=null;if(page&&page.k=='rn')rp();else wsBar();toast(WS.found?WS.found+(WS.found==1?' song':' songs')+' found online':'No more songs found online');setTimeout(()=>{WS.fin=false;wsBar()},4000);return}
 if(page&&page.k=='rn'&&r.found&&r.found.length&&!ps.size&&!open())rp();else wsBar()}
async function webStart(r){webStop();if(!r||!r.todo||!(r.rev||[]).length)return;const x=await api('/api/rename_web',{rev:r.rev});if(!x||!x.total)return;
 WS.on=true;WS.fin=false;WS.srv=x.id;WS.id++;WS.since=0;WS.done=0;WS.total=x.total;WS.found=0;wsBar();clearInterval(WS.tm);WS.tm=setInterval(wsPoll,1500)}
async function webSkip(){if(!WS.on)return;await wsPoll();const n=WS.found,left=Math.max(0,WS.total-WS.found);WS.on=false;WS.fin=false;clearInterval(WS.tm);WS.tm=null;await api('/api/rename_web_cancel',{});wsBar();if(page&&page.k=='rn')rp();
 pop('<div style="font-size:18px;font-weight:500">Stopped searching for songs</div><div style="color:var(--muted);margin-top:12px;font-size:14px;line-height:1.5">'+n+(n==1?' song was':' songs were')+' found online and stay in the list. The other '+left+(left==1?' song is':' songs are')+' in the "To review" list.</div>'+okb())}
function webStop(){if(WS.on){WS.on=false;api('/api/rename_web_cancel',{})}WS.fin=false;clearInterval(WS.tm);WS.tm=null;wsBar()}
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&WS.on)wsPoll()});
$('pkc').onclick=()=>{ps.clear();renderPage()};
const skLoad=()=>{try{return new Set(JSON.parse(localStorage.getItem('retag_skipped')||'[]'))}catch(e){return new Set()}};
const skSave=x=>{try{localStorage.setItem('retag_skipped',JSON.stringify([...x]))}catch(e){}};
function skipIdx(ix){const c=skLoad(),un=[];ix=[...new Set(ix)].sort((a,b)=>b-a);ix.forEach(i=>{const d=D[i];if(d.rn){SK.push(d.of);if(d.ap)c.add(d.ap);D.splice(i,1)}else{SK.push(d.p.split('/').pop());c.add(d.p);un.push(d.p);d.ma='';delete d.dr;if(d.tv){Object.assign(d,d._o);d.tv=0}page.rev=(page.rev||[]).filter(x=>x.path!==d.p)}});if(un.length)api('/api/review_skip',{paths:un});skSave(c);ps.clear();cur=-1;renderPage();render();return ix.length}
$('pks').onclick=()=>{const n=skipIdx([...ps]);toast(n+(n==1?' song':' songs')+' left unchanged')}
/* "Skip all below": every song under the chosen one (in the order on screen) is left alone; they are remembered and come up again next time */
$('pka').onclick=()=>{if(ps.size!=1)return;const me=[...ps][0],order=[...document.querySelectorAll('#pkl .r[data-i]')].map(e=>+e.dataset.i),at=order.indexOf(me);if(at<0)return;const below=order.slice(at+1);if(!below.length){toast('There is no song below this one');return}const n=skipIdx(below);toast(n+(n==1?' song':' songs')+' skipped. They will come up next time')};
function dropRn(){D=D.filter(d=>!d.rn)}
function keepDrafts(){D.forEach(d=>{if(!d.dr)return;if(d.rn)d.ed={...(d.ed||{}),...d.dr};else d.tv=1;Object.assign(d,d.dr);delete d.dr})}
$('rs').onclick=async()=>{webStop();discard();pn.style.display='none';cur=-1;const drs=D.filter(d=>d.dr);
if(drs.length&&!(page&&page.chk)){const n=drs.length;pop('<div style="text-align:center"><div style="font-size:18px;font-weight:500">Some changes are not saved</div><div style="font-size:14px;color:var(--muted);margin:12px 0 4px;line-height:1.45">'+n+(n==1?' song that you changed is':' songs that you changed are')+' not saved.</div><div style="font-size:14px;color:var(--muted);margin:0 0 16px;line-height:1.45">How would you like to proceed?</div><button class="bsv" id="dk1" style="width:100%;margin-bottom:10px;flex:none">Keep changes</button><button class="bc" id="dk2" style="width:100%;margin-bottom:10px;flex:none">Review changes</button><button class="bc" id="dk3" style="width:100%;flex:none">Revert to original</button></div>',()=>{$('dk1').onclick=()=>{md.style.display='none';keepDrafts();$('rs').click()};$('dk2').onclick=()=>{md.style.display='none';page.chk=1;rp();toast('Make sure you like these changes. Open each highlighted song and press Save or Cancel')};$('dk3').onclick=()=>{md.style.display='none';D.forEach(d=>{delete d.dr});$('rs').click()}});return}
if(drs.length)keepDrafts();
const R=D.filter(d=>d.rn),skips=[...SK,...R.filter(d=>d.rv&&!d.rc).map(d=>d.of)],K={t:'title',a:'artist',al:'album',g:'genre',y:'year',tr:'track'},tg=d=>{const t={};Object.keys(d.ed||{}).forEach(k=>t[K[k]]=d.ed[k]);return t},edits=R.filter(d=>d.ed&&!d.rv&&!d.rc).map(d=>({new:d.new,src:d.ap,tags:tg(d)})),rechecks=R.filter(d=>d.rc&&!d.rv).map(d=>({path:d.ap,new:d.new,title:d.t,artist:d.a,tags:tg(d)}));
const moves=R.filter(d=>!d.rc&&!d.rv&&d.ap&&!(d.nm&&!(d.ed&&d.ed.t))).map(d=>({src:d.ap,new:d.new})),only=page&&page.scope?[...R.filter(d=>!d.rc&&d.of).map(d=>d.of),...(page.rev||[]).map(x=>String(x.path||'').split('/').pop())]:undefined,names=R.filter(d=>!d.rc&&!d.rv&&d.new).map(d=>stem(d.new));try{localStorage.setItem('retag_apply_names',JSON.stringify(names))}catch(e){}await runApply({edits,skips,rechecks,moves,only},R,names)};
/* the rename, with a percentage bar; in the list behind it each finished song is swept away */
async function runApply(P,R,names){APPLYING=true;if(page&&page.k=='rn'){page.rt=0;renderPage()}
 const want=new Set([...P.moves.map(x=>x.src),...P.rechecks.map(x=>x.path)]),seen=new Set(),queue=[];let shown=0,busy=false;
 pop('<div style="display:flex;justify-content:space-between;gap:10px;font-size:18px;font-weight:500"><span id="pgt">Renaming songs</span><span id="pgp">0%</span></div><div style="height:8px;border-radius:4px;background:var(--border);overflow:hidden;margin-top:14px"><i id="pgb" style="display:block;height:100%;width:0;background:var(--accent);transition:width .2s linear"></i></div><div id="pgc" style="color:var(--muted);font-size:13px;margin-top:10px">'+(want.size?'0 of '+want.size:'Working…')+'</div>');md.classList.add('prog');
 const bar=pc=>{if($('pgp')){$('pgp').textContent=pc+'%';$('pgb').style.width=pc+'%'}};
 const add=l=>l.forEach(p=>{if(want.has(p)&&!seen.has(p)){seen.add(p);queue.push(p)}});
 const sweep=()=>{if(!queue.length)return;const now=new Set(queue.splice(0,Math.ceil(queue.length/12)));shown+=now.size;document.querySelectorAll('#pkl .r[data-i]').forEach(el=>{const d=D[+el.dataset.i];if(d&&now.has(d.ap)){el.classList.add('sweep');setTimeout(()=>el.remove(),320)}});bar(Math.min(99,Math.round(100*shown/want.size)));if($('pgc'))$('pgc').textContent=shown+' of '+want.size};
 const tick=setInterval(sweep,60),poll=setInterval(async()=>{if(busy)return;busy=true;const x=await api('/api/rename_progress',{});if(x&&x.done)add(x.done);busy=false},300);
 let r=await api('/api/rename_apply',P);if(r&&r.error&&/could not reach/.test(r.error))r=await applyWait();clearInterval(poll);
 if(r&&r.cancelled){clearInterval(tick);if(r.undo)await api('/api/undo_apply',{});api('/api/rename_last_clear',{});try{localStorage.removeItem('retag_apply_names')}catch(e){}md.classList.remove('prog');md.style.display='none';APPLYING=false;UG=null;if(SNAP){D=SNAP.D.map(cpSong);if(page)page.rt=SNAP.rt}cur=-1;renderPage();toast('Renaming canceled. Your changes are kept');return}
 if(r&&!r.error){const bad=new Set((r.fl||[]).map(x=>x.path));add([...want].filter(p=>!bad.has(p)));while(queue.length)await new Promise(k=>setTimeout(k,80));bar(100);if($('pgt')){$('pgt').textContent=bad.size?'Renaming finished':'100% renamed';if(!bad.size)$('pgp').textContent=''}if($('pgc'))$('pgc').textContent=shown+' of '+want.size;await new Promise(k=>setTimeout(k,900))}
 clearInterval(tick);md.classList.remove('prog');APPLYING=false;await applyDone(r,R,names)}
/* the result is also kept by the app's server: if the phone was in the background and the answer did not arrive, it is fetched when you come back, so the list of failed songs is never skipped */
let APPLYING=false;
async function applyWait(){for(let n=0;n<240;n++){const x=await api('/api/rename_last');if(x&&!x.error){if(x.res)return x.res;if(!x.running)break}await new Promise(k=>setTimeout(k,2500))}return{error:'The renaming result could not be read. Your songs are renamed as far as it got: pull down to refresh the list.'}}
async function applyRecover(){if(APPLYING||page)return;const x=await api('/api/rename_last');if(!x||x.error||x.running||!x.res)return;let names=[];try{names=JSON.parse(localStorage.getItem('retag_apply_names')||'[]')}catch(e){}await applyDone(x.res,[],names)}
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')setTimeout(applyRecover,400)});
async function applyDone(r,R,names){api('/api/rename_last_clear',{});try{localStorage.removeItem('retag_apply_names')}catch(e){}if(UG)undoStep(UG);dropRn();page=null;renderPage();ps.clear();md.style.display='none';
if(!r||r.error){UG=null;pop('<div style="word-break:break-word;white-space:pre-wrap">'+esc((r&&r.error)||'Something went wrong')+'</div>'+okb());await load();return}
setTab(0);m=0;vf=0;await load();ls.scrollTop=0;const sg=n=>n+(n==1?' song':' songs'),done=(r.ok||0)+(r.updated||0),msgs=[];msgs.push(sg(done)+(done==1?' was':' were')+' renamed successfully');warmDisc(R.map(d=>d.a));if(r.dups)msgs.push(r.dups+(r.dups==1?' duplicate':' duplicates')+' moved to the Trash');if(r.playlists&&r.playlists.length){plNeed=1;msgs.push(r.playlists.length+(r.playlists.length==1?' playlist':' playlists')+' updated')}window.__after=()=>autoFill(names);if(r.fl&&r.fl.length){retryList(r.fl,R,done)}else{await toasts(msgs);await review()}}
$('rc').onclick=()=>pop('<div style="text-align:center"><div style="font-size:18px;font-weight:500">Cancel renaming?</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.5">Nothing will be renamed and the changes you made in this list will be lost.</div><button class="bsv" id="cr1" style="width:100%;margin-bottom:10px;flex:none">Keep going</button><button class="bc" id="cr2" style="width:100%;flex:none">Cancel renaming</button></div>',()=>{$('cr1').onclick=()=>{md.style.display='none'};$('cr2').onclick=()=>{md.style.display='none';rnCancel()}});
const rsBase=$('rs').onclick;
let SNAP=null;const cpSong=d=>({...d,ed:d.ed&&{...d.ed},dr:d.dr&&{...d.dr},_o:d._o&&{...d._o}});
let saving=0;
$('rs').onclick=async()=>{if(!page||page.k!='rn')return rsBase();if(saving)return;saving=1;try{if(!page.chk&&!D.some(d=>d.dr)){pop('<div id="svw" style="font-size:18px;font-weight:500">Renaming songs…</div>');await new Promise(k=>requestAnimationFrame(()=>setTimeout(k,30)))}await rsMain()}finally{saving=0;if($('svw'))md.style.display='none'}};
const rsMain=async()=>{SNAP={D:D.map(cpSong),rt:page.rt};if(!UG)UG=undoId();if(page.chk){keepDrafts();page.chk=0;chkSync()}else if(D.some(d=>d.dr)){discard();if(D.some(d=>d.dr))return rsBase()}const g=revRows(),T=[...g.fail,...g.tg].map(i=>D[i]),ch=T.filter(d=>d.tv);
 const both=async()=>{md.style.display='none';pn.style.display='none';cur=-1;if(!await persist(T))return;for(const d of T){d.tv=0;await toRenamed(d,{},true)}await rsBase()};
 if(T.length&&page.rt==1)return both();
 if(!ch.length)return rsBase();
 pop('<div style="font-size:18px;font-weight:500">Apply both lists?</div><div style="font-size:14px;color:var(--muted);margin:10px 0 16px;line-height:1.45">You changed songs in To review. Both also marks every song there as renamed.</div><button class="bsv" id="ab1" style="width:100%;margin-bottom:10px;flex:none">Yes, both</button><button class="bc" id="ab2" style="width:100%;margin-bottom:10px;flex:none">Just the renamed</button><button class="bc" id="ab3" style="width:100%;flex:none">Cancel</button>',()=>{$('ab1').onclick=both;$('ab2').onclick=async()=>{md.style.display='none';ch.forEach(d=>{Object.assign(d,d._o);d.tv=0});await rsBase()};$('ab3').onclick=()=>{md.style.display='none'}})};
function rnCancel(){UG=null;if(D.some(d=>d.tv))setTimeout(load,300);D.forEach(d=>{delete d.dr});if(page&&page.retry)api('/api/mark_review',{paths:page.retry});webStop();discard();pn.style.display='none';cur=-1;ps.clear();dropRn();page=null;renderPage();render();toast('Rename canceled')}
/* after renaming: the songs that could not be renamed come back as a list like the quick rename list (Cancel / Try again); only these songs are in it */
let dupC=null;const dupX=()=>dupC&&page&&page.k=='du'?dupC:null;
function cpOld(t){const a=document.createElement('textarea');a.value=t;a.style.cssText='position:fixed;opacity:0;top:0';document.body.appendChild(a);a.select();try{document.execCommand('copy')}catch(e){}a.remove()}
function copyTxt(t){try{if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).catch(()=>cpOld(t));return}}catch(e){}cpOld(t)}
async function openTrash(){const r=await api('/api/trash_list',{});go({k:'tr',items:(r&&r.items)||[],sel:new Set()})}
async function trRecover(){const names=[...page.sel];if(!names.length)return;const r=await api('/api/trash_recover',{names});page=null;renderPage();await load();toast((r&&r.ok||0)+((r&&r.ok)==1?' song is back. It will show up in the rename list':' songs are back. They will show up in the rename list'))}
async function dupStart(){const sc=scopeSet(),L=D.filter(d=>!d.rn&&d.p&&(!sc||sc.has(d.p)));if(!L.length){toast('There are no songs to check');return}
 const run=async()=>{const tk=++srchTok;pop('<div style="font-size:18px;font-weight:500">Looking for duplicates</div><div style="color:var(--muted);margin-top:12px;font-size:14px;line-height:1.45">Comparing titles and artists… Tap anywhere outside this box to cancel.</div>');srchOn=true;const st=await api('/api/dup_start',{only:sc?[...sc]:null});if(tk!==srchTok)return;if(!st||st.error){srchOn=false;md.style.display='none';pop('<div style="word-break:break-word">'+esc((st&&st.error)||'Something went wrong')+'</div>'+okb());return}window.srchX=()=>api('/api/dup_cancel',{id:st.id});let r=null;for(;;){const x=await api('/api/dup_status',{});if(tk!==srchTok)return;if(x&&!x.error&&x.id===st.id&&!x.running){r=x.res||{error:'The search stopped'};break}if(x&&!x.error&&x.id!==st.id){r={error:'The search was replaced by another one'};break}await new Promise(z=>setTimeout(z,600))}srchOn=false;window.srchX=null;md.style.display='none';if(r.cancelled)return;if(!r||r.error){pop('<div style="word-break:break-word;white-space:pre-wrap">'+esc((r&&r.error)||'Something went wrong')+'</div>'+okb());return}const by=pmap(),gr=[];(r.groups||[]).forEach(g=>{const m_=by.get(g.main),o=(g.others||[]).map(x=>by.get(x)).filter(x=>x!==undefined);if(m_!==undefined&&o.length)gr.push({m:m_,o,skip:new Set(),cv:g.cv||'',rel:g.rel?1:0})});if(!gr.length){toast('No duplicates found');return}go({k:'du',gr,sel:new Set()})};
 if(!tagQ()&&L.some(d=>d.ma!='1')){pop('<div style="font-size:18px;font-weight:500">Delete duplicates</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.5">This works best for songs that have already been renamed. It still checks every song you are looking at, renamed or not, and treats each one as if it had a title and an artist.</div><div style="display:flex;gap:10px"><button class="bc" id="dp1">Cancel</button><button class="bsv" id="dp2">Continue</button></div>',()=>{$('dp1').onclick=()=>{md.style.display='none'};$('dp2').onclick=()=>{md.style.display='none';run()}})}else run()}
function dupMerge(){const G=page.gr,n=G.length,t=G.reduce((a,g)=>a+g.o.length,0);pop('<div style="text-align:center"><div style="font-size:18px;font-weight:500">Merge '+n+(n==1?' pair':' pairs')+'?</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.5">The top song of each pair keeps its tags and gets the ones it lacks. '+t+(t==1?' extra copy goes':' extra copies go')+' to the Trash, where you can find '+(t==1?'it':'them')+' for 15 days.</div><button class="bsv" id="dm1" style="width:100%;margin-bottom:10px;flex:none">Merge</button><button class="bc" id="dm2" style="width:100%;flex:none">Cancel</button></div>',()=>{$('dm2').onclick=()=>{md.style.display='none'};$('dm1').onclick=async()=>{pn.style.display='none';cur=-1;pend={};const gs=G.map(g=>({main:D[g.m].p,others:g.o.map(i=>D[i].p),skip:[...g.skip]}));md.style.display='none';pop('<div style="font-size:18px;font-weight:500">Merging</div><div style="color:var(--muted);margin-top:12px;font-size:14px">Moving the extra copies to the Trash…</div>');const r=await api('/api/dup_merge',{groups:gs});md.style.display='none';page=null;renderPage();await load();toast(r&&r.error?r.error:(r.trashed||0)+((r.trashed||0)==1?' extra copy moved':' extra copies moved')+' to the Trash')}})}
function pgDupClick(e){if(page.k=='tr'){const r=e.target.closest('[data-tr]');if(!r)return false;const n=decodeURIComponent(r.dataset.tr);page.sel.has(n)?page.sel.delete(n):page.sel.add(n);rp();return true}
 const gs=e.target.closest('[data-gs]');if(gs){const n=+gs.dataset.gs;page.sel.has(n)?page.sel.delete(n):page.sel.add(n);rp();return true}
 if(e.target.closest('#dxr')){page.gr=page.gr.filter((_,n)=>!page.sel.has(n));page.sel.clear();rp();return true}
 const dm=e.target.closest('[data-dm]');if(dm){dupC={g:+dm.dataset.dm,role:'main'};cur=-1;openP(+dm.dataset.dmi);return true}
 const dO=e.target.closest('[data-do]');if(dO){const [n,i]=dO.dataset.do.split(':');dupC={g:+n,role:'sec'};cur=-1;openP(+i);return true}
 return false}
function dupPanel(i){const c=dupX();if(!c)return;const g=page.gr[c.g];
 if(c.role=='sec'){pn.querySelectorAll('[data-e]').forEach(x=>x.removeAttribute('data-e'));const rn=$('rnT');if(rn){rn.style.cursor='default';rn.id=''}const pi=$('pimg');if(pi)pi.insertAdjacentHTML('afterend','<div class="k" style="text-align:center;margin-top:12px">An extra copy. You can look at it: tap a value to copy it.</div>');return}
 if(!g||g.m!==i)return;
 ['a','al','g','y','tr'].forEach(f=>{if(g.skip.has(f))return;const el=pn.querySelector('[data-f="'+f+'"]');if(!el||String(get(i,f)||'').trim())return;const v=g.o.map(o=>D[o][f]).find(x=>x&&String(x).trim());if(!v)return;el.textContent=v;el.classList.add('inh');const k=el.previousElementSibling;if(k)k.insertAdjacentHTML('beforeend','<span class="dmn" data-dmn="'+f+'" role="button" aria-label="Do not copy this">'+ic('minus',14)+'</span>')});
 if(g.cv&&!g.skip.has('cover')){const pi=$('pimg');if(pi){pi.insertAdjacentHTML('beforeend',img(g.cv));pi.insertAdjacentHTML('beforeend','<span class="dmn" data-dmn="cover" role="button" aria-label="Do not copy the photo" style="position:absolute;right:10px;bottom:10px;float:none;z-index:3;width:28px;height:28px">'+ic('minus',16)+'</span>')}}}
/* the songs that could not be renamed: a quick list, nothing else. Cancel / Try again; hold down on a song to skip it */
function retryList(fl,R,done){let L=(fl||[]).filter(x=>x&&x.path).map(x=>({p:x.path,n:x.name||String(x.path).split('/').pop(),why:x.why||''}));if(!L.length)return;const sel=new Set();
 const leave=async l=>{await api('/api/review_skip',{paths:l.map(x=>x.p)});await load()};
 /* back to a rename list with only these songs; what you had typed for them is kept */
 const again=async()=>{await leave(L);const by=new Map((R||[]).filter(d=>d.ap).map(d=>[d.ap,d])),at=pmap();
  const items=L.map(x=>{const o=by.get(x.p);if(o){const c={...o,rn:1};delete c.dr;return c}const i=at.get(x.p),d=i!==undefined?D[i]:{},f=x.p.split('/').pop();return{t:d.t||stem(f),a:d.a||'',al:d.al||'',g:d.g||'',y:d.y||'',tr:d.tr||'',len:d.len||'',f:d.f||'',sz:d.sz||'',p:'',ap:x.p,old:stem(f),of:f,new:f,rc:0,rn:1,nm:1}});
  SK=[];ps.clear();cur=-1;page=null;D=items.concat(D.filter(d=>!d.rn));go({k:'rn',rev:[],rt:0,scope:true});render()};
 const draw=()=>{const old=$('rpl'),sc=old?old.scrollTop:0,nS=sel.size,at=pmap();
  pop('<div style="font-size:18px;font-weight:500">'+L.length+(L.length==1?' song was':' songs were')+' not renamed</div><div style="font-size:13px;color:var(--muted);margin:6px 0 10px;line-height:1.4">'+(done?done+' renamed successfully. ':'')+(nS?'Tap the songs you want to leave alone.':'Hold down on a song to skip it.')+'</div><div id="rpl" style="max-height:40vh;overflow:auto;margin:0 -6px">'+L.map((x,k)=>{const i=at.get(x.p),d=i!==undefined?D[i]:null;return'<div class="r'+(sel.has(k)?' sel':'')+'" data-k="'+k+'" style="gap:10px;padding:6px">'+(d?tl(0,d.p):'')+'<div style="min-width:0;flex:1"><div class="t f-song">'+esc(d?d.t:x.n)+'</div><div class="s" style="white-space:normal">'+esc(x.why)+'</div></div></div>'}).join('')+'</div>'+(nS?'<div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="rp1">Back</button><button class="bsv" id="rp3">Skip these ('+nS+')</button></div>':'<button class="bsv" id="rp2" style="width:100%;margin-top:14px;flex:none">Try again</button><button class="bc" id="rp4" style="width:100%;margin-top:10px;flex:none">Change tags</button><button class="bc" id="rp1" style="width:100%;margin-top:10px;flex:none">Cancel</button>'),()=>{
   const lst=$('rpl');lst.scrollTop=sc;
   lst.querySelectorAll('.r').forEach(r=>{let t=null,lp=false;const k=+r.dataset.k;r.addEventListener('pointerdown',()=>{lp=false;clearTimeout(t);t=setTimeout(()=>{lp=true;sel.has(k)?sel.delete(k):sel.add(k);draw()},450)});['pointerup','pointercancel','pointerleave'].forEach(ev=>r.addEventListener(ev,()=>clearTimeout(t)));r.addEventListener('click',()=>{if(lp){lp=false;return}if(sel.size){sel.has(k)?sel.delete(k):sel.add(k);draw()}})});
   $('rp1').onclick=async()=>{if(sel.size){sel.clear();draw();return}md.style.display='none';await leave(L);await review()};
   if($('rp3'))$('rp3').onclick=async()=>{const gone=L.filter((_,k)=>sel.has(k));L=L.filter((_,k)=>!sel.has(k));sel.clear();await leave(gone);if(!L.length){md.style.display='none';toast('Left unchanged');await review();return}draw()};
   if($('rp2'))$('rp2').onclick=async()=>{md.style.display='none';await again();await $('rs').onclick()};
   if($('rp4'))$('rp4').onclick=async()=>{md.style.display='none';await again();toast('Tap a song to change it, then press Save')}})};
 draw()}
async function retryListOld(fl){const P=new Set(fl.map(x=>x.path));await api('/api/unmark_songs',{paths:[...P]});await load();quick(P)}
async function review(all,msg){const after=()=>{const f=window.__after;window.__after=null;if(f)f()};
const r=await api('/api/review_list',{all:!!all});if(r.error){after();pop('<div>Review list failed: '+esc(r.error)+'</div>'+okb());return}const REV=r.items||[];if(!REV.length){UG=null;after();if(msg)pop('<div style="white-space:pre-wrap;word-break:break-word">'+esc(msg)+'</div>'+okb());else plAfterAsk();return}
let ri=0;const C={},look=i=>REV[i]&&(C[i]=C[i]||api('/api/review_lookup',{path:REV[i].path}).catch(e=>({error:String(e)})));
let stop=false;(async()=>{for(let i=0;i<REV.length&&!stop;i++){if(i>=ri)await look(i)}})();
const end=async()=>{stop=true;await api('/api/review_done',{});UG=null;md.style.display='none';await load();toast('Review finished');after();plNeed=1;plAfterAsk()};
const next=()=>{ri++;if(ri>=REV.length)end();else show()};
const head=it=>'<div style="font-size:18px;font-weight:500">Review now ('+(ri+1)+'/'+REV.length+')</div><div style="display:flex;gap:12px;align-items:center;margin:12px 0">'+tl(0,it.path)+'<div class="t" style="flex:1;min-width:0;white-space:normal;word-break:break-word">'+esc(it.file.replace(/\.[^.]+$/,''))+'</div></div>';
const btn=(id,t,extra)=>'<button class="bt" id="'+id+'" style="display:block;width:100%;padding:11px;margin-top:8px;word-break:break-word'+(extra||'')+'">'+t+'</button>';
async function show(){const it=REV[ri],k=ri;pop(head(it)+'<div style="color:var(--muted)">Looking it up online…</div>');const x=await look(k);if(k!==ri)return;
 if(!x||x.drop||x.error){next();return}
 const two=x.y!==x.n;
 pop(head(it)+(two?btn('by','<small>Yes, with brackets</small><br><span class="t" style="white-space:normal">'+esc(x.y)+'</span>')+btn('bn','<small>No, without</small><br><span class="t" style="white-space:normal">'+esc(x.n)+'</span>'):btn('by','<small>Yes</small><br><span class="t" style="white-space:normal">'+esc(x.y)+'</span>'))+btn('be','Edit')+btn('bs','Skip')+btn('ba','Skip all'),()=>{
  const ans=async text=>{const z=await api('/api/review_answer',{file:it.file,path:it.path,ans:'t',text,dir:'now'});if(z.error){toast(z.error);return}next()};
  $('by').onclick=e=>{e.stopPropagation();ans(x.y)};if($('bn'))$('bn').onclick=e=>{e.stopPropagation();ans(x.n)};
  $('be').onclick=e=>{e.stopPropagation();edit(it,x)};
  $('bs').onclick=async e=>{e.stopPropagation();await api('/api/review_skip',{paths:[it.path]});next()};
  $('ba').onclick=async e=>{e.stopPropagation();stop=true;await api('/api/review_skip',{paths:REV.slice(ri).map(q=>q.path)});end()}})}
function edit(it,x){const t=x.tags||{},F=[['title','Title'],['artist','Artist'],['album','Album'],['genre','Genre'],['year','Year'],['track','Track']],was={...t,title:it.file.replace(/\.[^.]+$/,'')};
 pop(head(it)+'<div style="max-height:45vh;overflow-y:auto">'+F.map(([f,l])=>'<div class="k">'+l+'</div><input class="in" id="ed_'+f+'" value="'+esc(was[f]||'')+'" style="width:100%;margin-bottom:8px">'+(f=='artist'?'<div id="edsg" style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px"></div>':'')).join('')+'</div><div style="display:flex;gap:10px;margin-top:10px"><button class="bc" id="edc" style="flex:1">Back</button><button class="bsv" id="eds" style="flex:1">Save</button></div>',()=>{
  $('edc').onclick=e=>{e.stopPropagation();show()};
  const ti=$('ed_title'),ar=$('ed_artist'),sg=$('edsg'),names=v=>v.split(',').map(a=>a.trim()).filter(Boolean);
  const split=()=>{const k=ti.value.lastIndexOf(' - ');return k<0?[ti.value.trim(),[]]:[ti.value.slice(0,k).trim(),names(ti.value.slice(k+3))]};
  let others=split()[1].slice(1);
  const fromTitle=()=>{const L=split()[1];others=L.slice(1);if(L.length)ar.value=L[0]};
  const fromArtist=()=>{const h=split()[0],A=names(ar.value),L=A.length>1?A:A.concat(others.filter(o=>!A.length||nz(o)!=nz(A[0])));ti.value=A.length?h+' - '+L.join(', '):h};
  const suggest=()=>{const q=nz(ar.value.split(',').pop().trim());const hit=q?artists().map(a=>a.t).filter(a=>a!=='Unknown'&&nz(a).includes(q)&&nz(a)!==q).slice(0,5):[];
   sg.innerHTML=hit.map(a=>'<button class="bt" style="flex:none;padding:6px 12px">'+esc(a)+'</button>').join('');
   [...sg.children].forEach((b,j)=>b.onclick=e=>{e.stopPropagation();const p=ar.value.split(',');p[p.length-1]=(p.length>1?' ':'')+hit[j];ar.value=p.join(',');sg.innerHTML='';fromArtist()})};
  ti.oninput=fromTitle;ar.oninput=()=>{fromArtist();suggest()};ar.onfocus=suggest;
  if(!ar.value)fromTitle();
  $('eds').onclick=async e=>{e.stopPropagation();const tags={};F.forEach(([f])=>tags[f]=$('ed_'+f).value.trim());if(!tags.title){toast('Write a title');return}tags.artist=(tags.artist||'').split(',')[0].trim();tags.albumartist=tags.album?tags.artist:'';
   const z=await api('/api/tags_bulk',{items:[{path:it.path,tags}]});if(z.error){toast(z.error);return}await api('/api/mark',{path:(z.moved||{})[it.path]||it.path,state:'1'});next()}})}
show()}
const ft=$('ft'),ix=$('ix'),bb=$('bb'),hw=$('hw'),ptr=$('ptr'),pti=$('ptri');let sT=0,lastS=0,hT,drag=false,y0=0,s0=0,lastT=0,busy=0,py0=null,pd=0,curL='',ixOn=false,ixT=null,raf=0,ixDom=null,ixKey='',lmap=null;
const LAT='ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split(''),GRK='ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ'.split('');
function baseL(c){return String(c||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toUpperCase()}
const pkScr=()=>page&&((page.k=='pk'&&!page.open)||page.k=='pa'||page.k=='mg'||page.k=='el'||page.k=='pll'||(page.k=='rn'&&!page.rt))?$('pkl'):null,SC=()=>pkScr()||ls,SM=()=>(pkScr()?page.m:m)%3;
function alpha(){return SM()==2?GRK.concat(LAT):LAT.concat(GRK)}
function hasIx(){return SM()!=0&&(!!pkScr()||(!page&&(tab<3||tab==4)))}
function ftPos(){if(page&&!pkScr()){ft.style.opacity=0;ixOn=false;ix.style.display='none';bb.style.display='none';return false}if(!hasIx()&&ixOn){ixOn=false;ix.style.display='none';bb.style.display='none'}const h=SC().clientHeight,sh=SC().scrollHeight;if(sh<=h+4){ft.style.opacity=0;return false}const th=Math.max(40,h*h/sh),top=SC().getBoundingClientRect().top;ft.style.height=th+'px';ft.style.top=(top+(SC().scrollTop/(sh-h))*(h-th))+'px';return true}
function hideLater(){clearTimeout(hT);hT=setTimeout(()=>{ft.style.opacity=0;sT=0},3000)}
function buildMap(){const L=alpha(),sc=SC(),lt=sc.getBoundingClientRect().top,seen={},ent=[];sc.querySelectorAll('.r,.ab2').forEach(r=>{if(r.closest('#dym'))return;const te=r.querySelector('.t')||r.querySelector('.an');if(!te)return;const c=baseL((te.textContent.trim()[0]||'')),i=L.indexOf(c);if(i<0||seen[c])return;seen[c]=1;ent.push({i,top:r.getBoundingClientRect().top-lt+sc.scrollTop})});ent.sort((x,y)=>x.i-y.i);lmap=ent}
function posNow(){const L=alpha();if(!lmap)buildMap();if(!lmap.length)return{pos:0,cur:L[0]};const s=SC().scrollTop+4;let k=0;for(let j=0;j<lmap.length;j++)if(lmap[j].top<=s)k=j;const e=lmap[k],n=lmap[k+1];let pos=e.i;if(n&&n.top>e.top)pos=e.i+Math.max(0,Math.min(1,(s-e.top)/(n.top-e.top)))*(n.i-e.i);pos=Math.max(0,Math.min(L.length-1,pos));return{pos,cur:L[Math.round(pos)]||L[e.i]}}
function buildIx(){const L=alpha(),key=L.join('');if(ixKey===key&&ixDom)return;ixKey=key;ix.innerHTML='';ixDom=L.map(c=>{const d=document.createElement('div');d.textContent=c;d.style.cssText='position:absolute;left:0;right:0;top:0;text-align:center;will-change:transform';ix.appendChild(d);return d})}
function drawIx(){if(!hasIx()||!ixOn){ix.style.display='none';return}buildIx();const L=alpha(),STEP=24,hh=SC().clientHeight,N=Math.max(5,Math.min(L.length,Math.floor((hh*.8)/STEP))),H=N*STEP,P=posNow(),pos=P.pos;curL=P.cur;
const c=Math.max(0,Math.floor(N/2)-3),off=Math.max(0,Math.min(L.length-N,pos-c)),lt=SC().getBoundingClientRect().top;
ix.style.height=H+'px';ix.style.top=(lt+(hh-H)/2)+'px';ix.style.display='block';
ixDom.forEach((d,i)=>{const s=i-off;if(s<-1||s>N){d.style.display='none';return}d.style.display='block';const tf=off>.01?Math.min(1,Math.max(0,s)/2):1,bf=off<L.length-N-.01?Math.min(1,Math.max(0,N-1-s)/2):1,f=Math.min(tf,bf),near=Math.max(0,1-Math.abs(i-pos));
d.style.height=STEP+'px';d.style.lineHeight=STEP+'px';d.style.fontSize='15px';d.style.transform='translateY('+(s*STEP)+'px) scale('+((.6+.4*f)*(1+.25*near))+')';d.style.opacity=(.3+.7*f);d.style.color=near>.5?'var(--accent)':'var(--outline)';d.style.fontWeight=near>.5?600:400})}
function bubPos(){if(drag&&hasIx()&&ixOn){bb.textContent=curL;bb.style.display='flex';bb.style.top=Math.max(SC().getBoundingClientRect().top,parseFloat(ft.style.top)-8)+'px'}else bb.style.display='none'}
function ixShow(){ixOn=true;clearTimeout(ixT);cancelAnimationFrame(raf);const step=()=>{if(!ixOn)return;ftPos();drawIx();bubPos();raf=requestAnimationFrame(step)};step()}
function ixKeep(){clearTimeout(ixT);ixT=setTimeout(()=>{if(!drag){ixOn=false;ix.style.display='none';bb.style.display='none'}},700)}
window.thDrag=()=>drag||Date.now()-(window.thUp||0)<300;
ls.addEventListener('scroll',()=>{if(ixOn&&!drag)ixKeep();if(!ftPos()||drag)return;const n=Date.now();if(!sT||n-lastS>250)sT=n;lastS=n;if(n-sT>=700)ft.style.opacity=1;hideLater()});
/* ===== the top bar (tabs + search) FOLLOWS YOUR FINGER: scroll down slowly and it hides slowly, scroll up fast and it
   comes back fast. When you stop with the bar half-way: more than half visible = it opens fully, less = it hides.
   (Numbers: theme/animations.js > topbar.  Look: animations.css > TOP BAR.) ===== */
(function(){
const TB=(k,d)=>{const a=window.ANIM&&ANIM.topbar;return a&&a[k]!=null?a[k]:d};
const animOn=()=>{try{return THEME.anim()}catch(e){return true}};
const tp=$('top'),root=document.documentElement;
let barAnim=false,H=0,off=0,last=0,touching=false,snapping=false,tm=0,sn=0,fresh=false;   /* fresh: a tab was just opened - its saved scroll position must not hide the bar */
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const measure=()=>{let h=0;for(const c of hw.children){const cs=getComputedStyle(c);if(cs.display==='none')continue;h+=c.offsetHeight+(parseFloat(cs.marginTop)||0)+(parseFloat(cs.marginBottom)||0)}return Math.ceil(h)};
function apply(o){off=clamp(o,0,H);hw.style.maxHeight=(H-off)+'px';hw.style.opacity=H?clamp(1.5*(1-off/H),0,1):1;
  const tr=off?'translate3d(0,'+(-off)+'px,0)':'';for(const c of hw.children)c.style.transform=tr;
  /* the theme gives the bar a minimum height (a part of the screen); it shrinks together with the bar */
  const noSearch=$('sr0').style.display==='none';
  if(barAnim)return;
  tp.style.minHeight=(H&&!root.hasAttribute('data-compact'))?(noSearch?'0px':'calc(var(--top-size,20) * 1% * '+(1-off/H).toFixed(4)+')'):''}
function size(){const n=measure();if(n>20&&n!==H){H=n;apply(off)}else if(H===0&&n>0){H=n;apply(0)}}
function snapTo(target){clearTimeout(tm);if(Math.abs(off-target)<.5){apply(target);return}
  snapping=true;const ms=animOn()?TB('snapMs',220):110;tp.style.setProperty('--hw-snap',ms+'ms');tp.classList.add('snap');
  /* the bar opening / closing must not move the songs: the list is nudged back by exactly as much as its top edge moved */
  let pt=ls.getBoundingClientRect().top;const t0=Date.now(),hold=()=>{const nt=ls.getBoundingClientRect().top;if(nt!==pt){ls.scrollTop+=nt-pt;pt=ls.getBoundingClientRect().top}if(Date.now()-t0<ms+60)requestAnimationFrame(hold)};
  apply(target);requestAnimationFrame(hold);
  clearTimeout(sn);sn=setTimeout(()=>{tp.classList.remove('snap');snapping=false;last=ls.scrollTop},ms+40)}
function settle(){if(touching||snapping||off<=0||off>=H)return;snapTo((1-off/H)>=TB('showIfVisible',.5)?0:H)}
function grab(){if(!snapping)return;   /* a finger touches the bar while it is still moving: freeze it where it is */
  const cur=H-(parseFloat(getComputedStyle(hw).maxHeight)||0);clearTimeout(sn);tp.classList.remove('snap');snapping=false;apply(cur);last=ls.scrollTop}
size();addEventListener('load',size);addEventListener('resize',size);
if(window.ResizeObserver){let rq=0;const ro=new ResizeObserver(()=>{if(rq)return;rq=requestAnimationFrame(()=>{rq=0;size()})});[...hw.children].forEach(c=>ro.observe(c))}
if(document.fonts&&document.fonts.ready)document.fonts.ready.then(size);
last=ls.scrollTop;
let topH=tp.offsetHeight;if(window.ResizeObserver)new ResizeObserver(()=>{requestAnimationFrame(()=>{if(!tp.style.height)topH=tp.offsetHeight})}).observe(tp);
let pre=0,preGrow=false;
/* called when the page starts sliding: the bar already starts easing from its old size to the new one, together with the slide (not after it) */
window.barPre=function(i,slideMs){if(off||!animOn()||root.hasAttribute('data-compact'))return;
  const ss=[$('srt'),$('sr0')],old=ss.map(e=>e.style.display),h0=tp.offsetHeight;
  clearTimeout(sn);tp.classList.remove('snap');tp.style.transition='none';tp.style.height='';
  ss.forEach(e=>e.style.display=(i==3||i==5)?'none':'');apply(0);const h1=tp.offsetHeight;
  ss.forEach((e,k)=>e.style.display=old[k]);barAnim=false;apply(0);
  if(Math.abs(h1-h0)<3){tp.style.transition='';pre=0;return}
  const ms=Math.max(TB('tabBarMs',450),(slideMs||0)+110);
  pre=1;preGrow=h1>h0;barAnim=true;tp.style.minHeight='0px';tp.style.height=h0+'px';tp.style.overflow='hidden';void tp.offsetHeight;
  tp.style.transition='height '+ms+'ms cubic-bezier(.45,0,.2,1)';tp.style.height=h1+'px';
  sn=setTimeout(()=>{pre=0;barAnim=false;tp.style.transition='none';tp.style.height='';tp.style.overflow='';apply(0);topH=tp.offsetHeight;void tp.offsetHeight;tp.style.transition=''},ms+40)};
new MutationObserver(()=>{fresh=true;if(off){snapTo(0);return}
  if(pre){pre=0;if(preGrow)for(const e of [$('srt'),$('sr0')]){e.classList.remove('sfade');void e.offsetWidth;e.classList.add('sfade')}return}
  /* switching to a tab with / without a search bar: the whole bar slowly grows or shrinks (the titles stay where they are), the search bar fades in */
  const h0=topH;barAnim=false;clearTimeout(sn);tp.classList.remove('snap');tp.style.transition='none';tp.style.height='';apply(0);
  const h1=tp.offsetHeight,ms=TB('tabBarMs',380);
  if(!animOn()||root.hasAttribute('data-compact')||Math.abs(h1-h0)<3){tp.style.transition='';return}
  barAnim=true;tp.style.minHeight='0px';tp.style.height=h0+'px';tp.style.overflow='hidden';void tp.offsetHeight;
  tp.style.transition='height '+ms+'ms cubic-bezier(.33,.0,.2,1)';tp.style.height=h1+'px';
  if(h1>h0)for(const e of [$('srt'),$('sr0')]){e.classList.remove('sfade');void e.offsetWidth;e.classList.add('sfade')}
  sn=setTimeout(()=>{barAnim=false;tp.style.transition='none';tp.style.height='';tp.style.overflow='';apply(0);topH=tp.offsetHeight;void tp.offsetHeight;tp.style.transition=''},ms+40)}).observe(ls,{attributes:true,attributeFilter:['data-tab']});
ls.addEventListener('touchstart',()=>{touching=true;fresh=false;clearTimeout(tm);grab()},{passive:true});
const end=()=>{touching=false;clearTimeout(tm);tm=setTimeout(settle,TB('settleMs',110))};
ls.addEventListener('touchend',end,{passive:true});ls.addEventListener('touchcancel',end,{passive:true});
ls.addEventListener('scroll',()=>{const t=ls.scrollTop;
  if(snapping||(fresh&&!touching)){last=t;return}
  if(window.thDrag&&thDrag()){last=t;clearTimeout(tm);return}   /* dragging the scroll bar on the right: the top bar stays exactly as it is */
  const d=t-last;last=t;if(!d||!H)return;
  if(t<=0){if(off)snapTo(0);return}
  apply(off+d*TB('follow',1));last=ls.scrollTop;   /* read back: the list getting taller must not count as the finger moving */
  clearTimeout(tm);if(!touching)tm=setTimeout(settle,TB('settleMs',110))},{passive:true});
})();
/* ===== swiping between tabs: the pages follow the finger, the tab names change color/size with them,
   and the refresh bubble only appears for a downward drag. (The numbers are in theme/animations.js.) ===== */
(function(){
const O=[4,0,1,2,5,3],tbE=$('tb'),root=document.documentElement,body=document.body;
const K=(k,d)=>{const a=window.ANIM&&ANIM.swipe;return a&&a[k]!=null?a[k]:d};
const KR=(k,d)=>{const a=window.ANIM&&ANIM.rows;return a&&a[k]!=null?a[k]:d};
const animOn=()=>{try{return THEME.anim()}catch(e){return true}};
const width=()=>ls.clientWidth||window.innerWidth;
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
let st=null,S=null,ghost=null,pbusy=false,raf=0,sA=26,sI=19,inP=false,clickBlock=0;
/* how a page looks when it is "off" away from the middle (0 = in the middle, 1 = completely out) */
function look(off){const s=K('startAt',.8),k=clamp((off-s)/Math.max(.001,1-s),0,1);return{sc:1-(1-K('scale',.95))*k,op:1-(1-K('opacity',.8))*k}}
/* tab names: the one the pages are moving towards slowly turns white and big, the other slowly turns grey and small (opacity never changes) */
const R=.73;   /* size of a tab name that is not selected (compared with the selected one) */
function measure(){}
/* The names are all the same real size and are only SCALED, from their bottom-middle, so nothing in the row ever changes height or jumps.
   The neighbours are pulled in by the amount the name shrank, so the spacing looks like before. */
function titles(pos){const sp=[...tbE.children];pos=clamp(pos,0,sp.length-1);const sc=[];
  sp.forEach((el,i)=>{const w=Math.max(0,1-Math.abs(i-pos)),k=R+(1-R)*w,ow=el.offsetWidth;sc.push(k);
    el.style.transform='translateX('+(-ow*(1-k)/2).toFixed(2)+'px) scale('+k.toFixed(4)+')';
    if(i<sp.length-1)el.style.marginRight=(-ow*(1-k)).toFixed(2)+'px';
    el.style.color='color-mix(in srgb,var(--active) '+(w*100).toFixed(1)+'%,var(--tabs))'});
  const f=Math.floor(pos),c=Math.min(sp.length-1,f+1),fr=pos-f,mid=i=>sp[i].offsetLeft+sp[i].offsetWidth*sc[i]/2;
  tbE.scrollLeft=mid(f)*(1-fr)+mid(c)*fr-tbE.clientWidth/2;root.style.setProperty('--tab-i',pos.toFixed(3))}
function curPos(){const i=[...tbE.children].findIndex(x=>x.classList.contains('on'));return i<0?0:i}
function clearTitles(){titles(curPos())}
new MutationObserver(()=>{if(S)return;titles(curPos())}).observe(tbE,{attributes:true,subtree:true,attributeFilter:['class']});
titles(curPos());addEventListener('load',()=>titles(curPos()));addEventListener('resize',()=>{if(!S)titles(curPos())});if(document.fonts&&document.fonts.ready)document.fonts.ready.then(()=>{if(!S)titles(curPos())});
/* the page that arrives: the same list, drawn for the other tab, placed next to the real one */
function makeGhost(t,side){const g=document.createElement('div');g.className='ls pager-ghost';g.setAttribute('aria-hidden','true');
  g.style.left=ls.offsetLeft+'px';g.style.top=ls.offsetTop+'px';g.style.width=ls.offsetWidth+'px';g.style.height=ls.offsetHeight+'px';
  g.dataset.tab=t;g.style.transform='translate3d('+(side>0?width():-width())+'px,0,0)';ls.parentNode.insertBefore(g,ls.nextSibling);
  const real=ls,tabKeep=tab,rt=restoreT,keep=['plv','fc','cnt','sl'].map(id=>{const e=$(id);return[e,e.style.cssText,e.innerHTML]});
  ls=g;tab=t;restoreT=null;ghostMax=(scrollPos[t]||0)<500?40:0;
  try{render()}catch(e){}finally{ghostMax=0;ls=real;tab=tabKeep;restoreT=rt;keep.forEach(x=>{x[0].style.cssText=x[1];x[0].innerHTML=x[2]})}
  g.scrollTop=scrollPos[t]||0;try{ftPos()}catch(e){}return g}
function dropGhost(){if(ghost){ghost.remove();ghost=null}}
function begin(t,side){S={k0:O.indexOf(tab),k1:O.indexOf(t),side,t};clearTitles();measure();ghost=makeGhost(t,side)}
function frame(eff){const w=width();
  if(!S){ls.style.transform='translate3d('+eff*K('edgeResistance',.3)+'px,0,0)';return}
  const p=clamp(Math.abs(eff)/w,0,1),a=look(p);
  ls.style.transform='translate3d('+eff+'px,0,0) scale('+a.sc+')';ls.style.opacity=a.op;
  if(ghost){ghost.style.top=ls.offsetTop+'px';ghost.style.height=ls.offsetHeight+'px';const b=look(1-p);ghost.style.transform='translate3d('+((S.side>0?w:-w)+eff)+'px,0,0) scale('+b.sc+')';ghost.style.opacity=b.op}
  titles(S.k0+(S.k1-S.k0)*p)}
let pc=false;
/* a new touch / tap while the last page is still settling: finish that one at once, so you can keep swiping quickly */
function finish(){if(!pbusy)return;cancelAnimationFrame(raf);done(pc)}
function settle(eff0,target,commit){pbusy=true;pc=commit;
  const w=width(),fast=!animOn(),base=fast?K('settleFastMs',150):K('settleMs',340),dur=Math.max(fast?70:110,base*Math.abs(target-eff0)/w),t0=performance.now();
  if(commit&&S&&window.barPre)try{barPre(S.t,dur)}catch(e){}
  const tap=eff0===0&&target!==0;   /* a tap on a tab name starts from standing still: gentle start AND end. A finger release is already moving: only a gentle end */
  const step=now=>{const u=clamp((now-t0)/dur,0,1),e=tap?(u<.5?4*u*u*u:1-Math.pow(-2*u+2,3)/2):1-Math.pow(1-u,3);frame(eff0+(target-eff0)*e);
    if(u<1)raf=requestAnimationFrame(step);
    else done(commit)};   /* let the last frame be shown BEFORE the heavy list drawing starts (that hitch was the jump) */
  raf=requestAnimationFrame(step)}
function done(commit){cancelAnimationFrame(raf);const t=S&&S.t;
  ls.style.transform='';ls.style.opacity='';ls.style.willChange='';ls.style.pointerEvents='';
  clearTitles();dropGhost();S=null;body.classList.remove('pg-drag');pbusy=false;
  if(commit&&t!=null){inP=true;try{goTab(t,1)}finally{inP=false}enterRows(true)}}
function pagerGo(t){if(pbusy)finish();
  if(st||t===tab||page||msOn||O.indexOf(t)<0||O.indexOf(tab)<0){goTab(t,1);return}
  const side=O.indexOf(t)>O.indexOf(tab)?1:-1;body.classList.add('pg-drag');ls.style.willChange='transform,opacity';begin(t,side);settle(0,-side*width(),true)}
window.pagerGo=pagerGo;
/* ---- the songs slide in (only when Animations is on): every song, during the first seconds after a tab switch ---- */
let io=null,mo=null,endT=0;
function endEnter(){clearTimeout(endT);if(io){io.disconnect();io=null}if(mo){mo.disconnect();mo=null}ls.classList.remove('enter');
  ls.querySelectorAll(':scope>.in,:scope>.seen').forEach(el=>{el.classList.remove('in','seen');el.style.removeProperty('--d')})}
function enterRows(skipSeen){endEnter();if(!animOn()||!window.IntersectionObserver)return;
  const kids=()=>[...ls.children].filter(n=>n.classList&&(n.classList.contains('r')||n.classList.contains('ab2')));
  if(!kids().length)return;const lr=ls.getBoundingClientRect();ls.classList.add('enter');
  if(skipSeen)kids().forEach(el=>{const r=el.getBoundingClientRect();if(r.bottom>lr.top&&r.top<lr.bottom)el.classList.add('seen')});
  io=new IntersectionObserver(es=>{let n=0;es.filter(e=>e.isIntersecting).sort((a,b)=>a.boundingClientRect.top-b.boundingClientRect.top).forEach(e=>{const el=e.target;if(io)io.unobserve(el);
    if(el.classList.contains('seen')||el.classList.contains('in'))return;el.style.setProperty('--d',Math.min(KR('maxDelayMs',420),n*KR('staggerMs',28))+'ms');el.classList.add('in');n++})},{root:ls,threshold:0});
  const watch=()=>kids().forEach(el=>{if(!el._w){el._w=1;if(!el.classList.contains('seen'))io.observe(el)}});
  watch();mo=new MutationObserver(()=>{if(io)watch()});mo.observe(ls,{childList:true});endT=setTimeout(endEnter,KR('windowMs',1500))}
const goTab0=goTab;goTab=function(t,h){const was=tab,r=goTab0(t,h);if(!inP&&t!==was)enterRows(false);return r};
/* ---- the finger ---- */
function abort(){if(st&&st.drag){const s=st;st=null;settle(s.eff,0,false)}else st=null;ptr.style.display='none';ptr.style.transform='translateY(-50px)'}
ls.addEventListener('touchstart',e=>{if(pbusy)finish();if(e.touches.length>1){abort();return}const t=e.touches[0];
  st={x:t.clientX,y:t.clientY,axis:null,lock:0,eff:0,drag:false,samples:[[t.clientX,e.timeStamp||performance.now()]],pd:0,swipeOK:!msOn&&!page,ptrOK:ls.scrollTop<=0&&(tab<3||tab==4)}},{passive:true});
ls.addEventListener('touchmove',e=>{if(!st||pbusy)return;if(e.touches.length>1||DS.on){abort();return}
  const t=e.touches[0],dx=t.clientX-st.x,dy=t.clientY-st.y;
  if(st.axis===null){if(Math.hypot(dx,dy)<K('lockDistance',10))return;
    st.axis=Math.abs(dx)>Math.abs(dy)?'x':'y';
    if(st.axis==='x'){if(!st.swipeOK){st=null;return}st.lock=dx;st.drag=true;body.classList.add('pg-drag');ls.style.willChange='transform,opacity'}}
  if(st.axis==='x'){if(msOn||page){abort();return}
    const now=e.timeStamp||performance.now(),sm=st.samples;sm.push([t.clientX,now]);while(sm.length>2&&now-sm[0][1]>100)sm.shift();
    const eff=dx-st.lock;st.eff=eff;const side=eff<0?1:eff>0?-1:0,k=O.indexOf(tab)+side,has=side!==0&&k>=0&&k<O.length;
    if(has){if(!S||S.side!==side){dropGhost();begin(O[k],side)}}
    else if(S){dropGhost();S=null;clearTitles();ls.style.opacity=''}
    frame(eff);return}
  /* a downward drag: the refresh bubble (never for a sideways drag) */
  if(!st.ptrOK)return;st.pd=Math.max(0,dy);
  if(st.pd>0){ptr.style.display='flex';ptr.style.transform='translateY('+(Math.min(st.pd*.5,70)-10)+'px)';pti.style.transform='rotate('+st.pd*3+'deg)'}},{passive:true});
ls.addEventListener('touchend',async e=>{const s=st;st=null;if(!s||pbusy)return;
  if(s.axis==='x'){clickBlock=Date.now()+350;if(!s.drag)return;
    const w=width(),sm=s.samples,a=sm[0],b=sm[sm.length-1],v=(e.timeStamp||performance.now())-b[1]>80?0:b[1]>a[1]?(b[0]-a[0])/(b[1]-a[1]):0,p=Math.abs(s.eff)/w;
    const commit=!!S&&(p>K('commitAt',.33)||(Math.abs(v)>K('flickSpeed',.45)&&Math.sign(v)===Math.sign(s.eff)&&Math.abs(s.eff)>20));
    settle(s.eff,commit?-S.side*w:0,commit);return}
  if(!s.ptrOK||s.axis!=='y')return;const g=s.pd>110;
  if(g){ptr.style.transform='translateY(50px)';pti.style.transform='';pti.style.animation='sp .65s linear infinite';const t0=Date.now();await load();const w0=1000-(Date.now()-t0);if(w0>0)await new Promise(r=>setTimeout(r,w0));if(tab==4)plSync();warmAlbums();ptr.style.display='none';ptr.style.transform='translateY(-50px)';pti.style.animation='';pti.style.transform='';toast('Songs updated')}
  else{ptr.style.display='none';ptr.style.transform='translateY(-50px)'}});
ls.addEventListener('touchcancel',()=>{const s=st;if(s&&s.drag){abort()}else{st=null;ptr.style.display='none';ptr.style.transform='translateY(-50px)'}},{passive:true});
ls.addEventListener('click',e=>{if(Date.now()<clickBlock){e.stopPropagation();e.preventDefault()}},true);
})();
/* ===== switching from one open song to another: the old song scrolls away and the new one scrolls in behind it
   (blurred, very quick). Next song in the list = goes up, earlier song = goes down. Only when Animations is on.
   (Numbers: theme/animations.js > songSwitch.  Look: animations.css > SONG SWITCH.) ===== */
(function(){
const SW=(k,d)=>{const a=window.ANIM&&ANIM.songSwitch;return a&&a[k]!=null?a[k]:d};
const fxOn=()=>{try{return THEME.anim()}catch(e){return true}};
let gh=null,tm=0,fxl=null;
function clean(){clearTimeout(tm);if(gh){gh.remove();gh=null}if(fxl){fxl.remove();fxl=null}pn.classList.remove('sw-go','sw-up','sw-dn')}
const rowOf=i=>{const q='.r[data-i="'+i+'"],.tk[data-i="'+i+'"]';return(page&&pg.querySelector(q))||ls.querySelector(q)};
const openP0=openP;
openP=function(i){
  const from=cur;
  if(!(SW('on',true)&&open()&&from>=0&&from!==i&&fxOn())){clean();return openP0(i)}
  clean();
  const r=pn.getBoundingClientRect(),a=rowOf(from),b=rowOf(i);
  const down=a&&b?!!(a.compareDocumentPosition(b)&Node.DOCUMENT_POSITION_FOLLOWING):i>from;
  const ms=SW('ms',300),d=Math.round(r.height*SW('travel',1)),dir=down?'sw-up':'sw-dn';
  const root=document.documentElement.style;
  root.setProperty('--sw-ms',ms+'ms');root.setProperty('--sw-blur',SW('blur',6)+'px');root.setProperty('--sw-d',d+'px');
  gh=pn.cloneNode(true);gh.removeAttribute('id');gh.removeAttribute('style');gh.querySelectorAll('[id]').forEach(e=>e.removeAttribute('id'));
  gh.className='sw-ghost '+dir;
  gh.style.cssText='left:'+r.left+'px;top:'+r.top+'px;width:'+r.width+'px;height:'+r.height+'px';
  pn.parentNode.insertBefore(gh,pn.nextSibling);gh.scrollTop=pn.scrollTop;
  pn.classList.add('sw-go',dir);
  /* speed lines: thin streaks racing in the direction of the movement */
  const nl=SW('lines',9);fxl&&fxl.remove();fxl=null;
  if(nl>0){fxl=document.createElement('div');fxl.className='sw-lines '+dir;
    fxl.style.cssText='left:'+r.left+'px;top:'+r.top+'px;width:'+r.width+'px;height:'+r.height+'px;--sw-lo:'+SW('lineOpacity',.5);
    for(let k=0;k<nl;k++){const l=document.createElement('i'),len=Math.round(r.height*(.12+Math.random()*.22));
      l.style.cssText='left:'+(4+Math.random()*92).toFixed(1)+'%;height:'+len+'px;top:'+Math.round(Math.random()*(r.height-len*.5))+'px;animation-delay:'+Math.round(Math.random()*ms*.25)+'ms;width:'+(1+Math.random()*1.6).toFixed(1)+'px';
      fxl.appendChild(l)}
    pn.parentNode.insertBefore(fxl,pn.nextSibling)}
  const res=openP0(i);
  tm=setTimeout(clean,ms+80);
  return res};
})();
/* ===== opening / switching songs only updates the two rows that change (before, the whole list was drawn again:
   slow, and the covers in the list flickered when you switched quickly) ===== */
(function(){
const pick0=pick;
function lightRender(){
  const rows=x=>[...document.querySelectorAll('.r[data-i="'+x+'"],.tk[data-i="'+x+'"]')].filter(e=>!e.closest('.pager-ghost'));
  const keep=new Set([cur,lightFrom]);
  keep.forEach(x=>{if(x<0||x==null)return;const on=(open()&&x===cur)||(msOn&&msel.has(x))||ps.has(x)||asel.has(x);
    rows(x).forEach(e=>{e.classList.toggle('sel',on);
      if(e.classList.contains('r')&&!e.closest('#pg')){const t=e.querySelector('.t'),a=e.querySelector('.s');if(t)t.textContent=get(x,'t');if(a&&D[x])a.textContent=D[x].rc?'Was: '+D[x].old:D[x].a}})})}
let lightFrom=-1;
pick=function(i){
  if(open()&&i===cur)return pick0(i);
  lightFrom=open()?cur:-1;const r0=render;render=lightRender;
  try{return pick0(i)}finally{render=r0;lightFrom=-1}};
})();
ft.onpointerdown=e=>{drag=true;ft.setPointerCapture(e.pointerId);y0=e.clientY;s0=SC().scrollTop;ft.style.opacity=1;clearTimeout(hT);if(hasIx())ixShow();e.preventDefault()};
ft.onpointermove=e=>{if(!drag)return;const h=SC().clientHeight,sh=SC().scrollHeight,th=ft.offsetHeight;SC().scrollTop=s0+(e.clientY-y0)*(sh-h)/(h-th);ftPos()};
pg.addEventListener('scroll',e=>{if(!pkScr()||e.target!==pkScr())return;if(ixOn&&!drag)ixKeep();if(!ftPos()||drag)return;const n=Date.now();if(!sT||n-lastS>250)sT=n;lastS=n;if(n-sT>=700)ft.style.opacity=1;hideLater()},true);
ft.onpointerup=ft.onpointercancel=()=>{drag=false;window.thUp=Date.now();hideLater();if(ixOn)ixKeep()};
async function load(){const[r,st0]=await Promise.all([api('/api/songs'+(vf?'?f=dest':'')),api('/api/settings')]);ST=Object.assign(ST,st0);if(r.error||!Array.isArray(r)){D=[];render();pop('<div style="word-break:break-word">'+esc(r.error||'Could not read the songs')+'</div>'+okb());return}
const picked=msOn?new Set([...msel].map(i=>D[i]&&D[i].p)):null;D=r.map(s=>{const d={p:s.path,t:s.title,a:s.artist,al:s.album,g:s.genre,y:(String(s.year||'').match(/^\d{4}/)||[''])[0],tr:/^\d+$/.test(s.track||'')?s.track:'',len:s.len,f:FM[s.format]||s.format,sz:s.size,added:s.added,ma:s.ma||'',dm:!!s.dm};d._o=snap(d);return d}).sort((a,b)=>b.added-a.added);mergeAlbs();artV=Date.now();cur=-1;if(picked){msel.clear();D.forEach((d,i)=>{if(picked.has(d.p))msel.add(i)});if(msel.size)cntMs();else{msOn=false;mb.style.display='none';fabU()}}render();if(page)renderPage()}
/* ================= playlists ================= */
let PL=[],SYN=false,_pm=null,_pmD=null,plPoll=null,plNeed=0,dmv=0,elt=null,ep0=[0,0],_mi=null,_miD=null;
const SYNB='<div style="display:flex;align-items:center;gap:10px;padding:8px 8px 4px;color:var(--muted);font-size:13px"><span class="spn"></span>Syncing playlists…</div>';
const PLEMPTY='<div style="padding:30px 12px;color:var(--muted);font-size:14px;line-height:1.5">No playlists yet.<br><br>Tap + to create one, or import a .m3u file. Playlists you export from Samsung Music into the playlists folder show up here by themselves.</div>';
const PLM=()=>!!page&&(page.mode=='plnew'||page.mode=='pladd');
const pmap=()=>{if(_pmD!==D||!_pm){_pmD=D;_pm=new Map();D.forEach((d,i)=>{if(d.p)_pm.set(d.p,i)})}return _pm};
const plFind=n=>PL.find(x=>x.name===n);
const entIdx=e=>{if(!e||e[0]=='?')return -1;const i=pmap().get(e);return i===undefined?-1:i};
const entName=e=>stem(String(e||'').replace(/^\?/,'').split('/').pop());
const plIds=p=>p.songs.map(entIdx).filter(i=>i>=0);
const plCover=p=>{if(p.photo)return p.photo;const i=plIds(p)[0];return i===undefined?'':(D[i].p||'')};
const lastArtist=t=>{const i=String(t).lastIndexOf(' - ');return i>0?String(t).slice(i+3).split(', ')[0].trim():''};
const simpleHd=(bk,t)=>'<div class="hd">'+bk+'<div class="pt">'+t+'</div></div>'+SR(page.q,'pq')+'<div class="srt"><button id="psb">'+ic('sort',16)+'<span id="psl">'+NM[page.m]+'</span></button><span style="margin-left:auto" id="pc2"></span></div><div class="pl" id="pkl" style="padding:0 10px"></div>';
function fillSimple(){const l=$('pkl'),st=l.scrollTop,k=page.k;let a,cnt;
 if(k=='pa'||k=='mg'){a=artists().filter(x=>k=='pa'||x.t!=='Unknown');cnt=' artists'}else if(k=='el'){a=albs().map(o=>({t:o.n,s:o.s,p:o.p}));cnt=' albums'}else{a=plRows();cnt=' playlists'}
 a=ord(flt(a,page.q),page.m).filter(x=>!x.gap||x.head);
 const nHead=a.filter(x=>x.head).length;l.innerHTML=(k=='pll'&&page.mode=='export'?'<div class="nt" style="margin:0 8px 10px">Tap a playlist to download it. Hold to select several.</div>':'')+(a.length?a.map(x=>{if(x.head)return dHead(x);const on=(k=='pll'&&page.mode=='export'&&page.psel.has(x.t))||(k=='mg'&&page.sel.has(x.t)),at=k=='pa'?'data-ar':k=='mg'?'data-mg':k=='el'?'data-al':'data-pll';return'<div class="r'+(on?' sel':'')+'" '+at+'="'+encodeURIComponent(x.t)+'">'+tl(on,x.p)+'<div style="min-width:0"><div class="t'+(k=='pa'?'':' wrap')+'">'+esc(x.t)+'</div><div class="s">'+esc(x.s)+'</div></div></div>'}).join(''):'<div style="padding:24px 12px;color:var(--muted);font-size:14px">'+(page.q?'No results':'Nothing here yet')+'</div>')+'<div style="height:100px"></div>';
 l.scrollTop=st;lmap=null;$('pc2').textContent=a.length-nHead+cnt}
function plRows(){return PL.map(p=>{const n=p.songs.length;return{t:p.name,p:plCover(p),s:n+(n==1?' song':' songs')+(p.file&&p.dirty?' | file outdated':'')}})}
const togSel=(set,key,tok)=>{if(set.has(key)){set.delete(key);page.ord=page.ord.filter(x=>x!==tok)}else{set.add(key);page.ord.push(tok)}};
const plRenum=p=>p.rows.forEach((r,i)=>{if(!r.typed)r.num=String(i+1)});
const plTogD=k=>{const s=page.dsel;s.has(k)?s.delete(k):s.add(k)};
const plCoverRows=p=>{if(p.photo)return p.photo;const r=p.rows.find(x=>x.i>=0);return r?(D[r.i].p||''):''};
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
  return'<div class="hd ov">'+bk+(asel.size?'<div id="rmv" role="button" aria-label="Remove from playlist" style="margin-left:auto;width:40px;height:40px;border-radius:50%;background:#ff5c5c;display:flex;align-items:center;justify-content:center;color:var(--background);cursor:pointer">'+ic('minus',22)+'</div>':'')+'</div><div class="pl ov"><div class="cv">'+ic('add-playlist',56)+img(plCover(p))+'</div><div class="an">'+esc(p.name)+'</div><div class="aa">'+n+(n==1?' song':' songs')+(tot?' | '+fmt(tot):'')+'</div>'+(p.file&&p.dirty?'<div class="aa" style="font-size:12px;color:var(--muted)">File outdated</div>':'')+'<div style="height:14px"></div>'+p.songs.map((e,pos)=>ptrk(e,pos)).join('')+'<div style="height:90px"></div></div>'}
 $('xn').textContent='Save';const T=page,ds=T.dsel;
 return'<div class="pl" style="padding:14px 18px 0;position:relative"><div id="pdots" role="button" aria-label="More" style="position:absolute;right:6px;top:8px;padding:12px;display:flex;flex-direction:column;gap:4px;cursor:pointer"><i style="width:5px;height:5px;border-radius:50%;background:var(--muted);display:block"></i><i style="width:5px;height:5px;border-radius:50%;background:var(--muted);display:block"></i><i style="width:5px;height:5px;border-radius:50%;background:var(--muted);display:block"></i></div><div class="cv">'+ic('add-playlist',56)+img(plCoverRows(T))+'</div><div class="v tl" style="text-align:center;font-size:22px" data-ed="name" data-ph="Playlist name">'+esc(T.name)+'</div>'
 +(ds.size?'<div style="position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:10px;background:var(--background);padding:12px 0 8px;margin-top:14px"><span style="color:var(--muted);font-size:14px">'+ds.size+' selected</span><span style="flex:1"></span><button class="bt" id="dcan" style="flex:none;padding:8px 14px">Cancel</button><button class="bsv" id="ddel" style="flex:none;padding:8px 14px;background:#ff5c5c">Delete</button></div>':'')
 +'<div class="k" style="margin-top:22px">Songs</div><div style="display:flex;padding:8px 0;font-size:12px;color:var(--muted)"><div class="nm" style="width:48px;font-size:12px">No</div><div>Title</div></div><div id="rows">'
 +T.rows.map(r=>'<div class="er'+(ds.has(r.k)?' sel':'')+'" data-k="'+r.k+'" style="display:flex;align-items:center;gap:6px;padding:8px 0;border-radius:10px"><div class="v nm" style="width:48px;font-size:15px" data-ed="n'+r.k+'">'+esc(r.num)+'</div><div class="v" style="flex:1;cursor:pointer;'+(r.i<0?'opacity:.5;':'')+'" data-open="'+r.i+'">'+esc(r.t)+'</div></div>').join('')
 +'</div><div style="display:flex;justify-content:center;padding:14px"><div id="addS" role="button" aria-label="Add songs" style="width:44px;height:44px;border-radius:50%;background:var(--tile);display:flex;align-items:center;justify-content:center;color:var(--icons);cursor:pointer">'+ic('plus',24)+'</div></div>'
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
  else if(k=='r')all.filter(i=>artistNames(D[i]).some(x=>x[0]===skel(v))).sort((x,y)=>(D[x].al||'').localeCompare(D[y].al||'')||byTr(x,y)).forEach(add);
  else if(k=='p'){const p=plFind(v);if(p)plIds(p).forEach(add)}});return out}
function plRowsFor(p){return p.songs.map((e,pos)=>{const i=entIdx(e);return i>=0?Object.assign(mk(i,String(pos+1)),{ent:e}):{k:++kid,i:-1,ent:e,t:entName(e),num:String(pos+1),typed:0}})}
function openPlEd(n){const p=plFind(n);if(!p)return;go({k:'ped',isNew:0,orig:n,name:n,photo:p.photo||'',dsel:new Set(),tags:{},rows:plRowsFor(p)})}
function openNewPl(name,ids,x){go(Object.assign({k:'ped',isNew:1,orig:null,name,dsel:new Set(),tags:{},rows:ids.map((i,p)=>mk(i,String(p+1)))},x||{}))}
async function savePlEd(){const p=page,name=(p.name||'').trim();
 if(!name){toast('Give the playlist a name');return}
 if(PL.some(x=>x.name.toLowerCase()==name.toLowerCase()&&x.name!==p.orig)){toast('A playlist with that name already exists');return}
 const L=[];p.rows.forEach(r=>{if(r.i>=0&&r.edited&&r.t!==D[r.i].t){const d=D[r.i];d.t=r.t;const a=lastArtist(r.t);if(a)d.a=a;L.push(d)}});
 if(L.length&&!await persist(L))return;
 const songs=p.rows.map(r=>r.i>=0?D[r.i].p:r.ent),old=p.isNew?null:plFind(p.orig),changed=!old||old.name!==name||(old.photo||'')!==(p.photo||'')||JSON.stringify(old.songs)!==JSON.stringify(songs);
 const r=await api('/api/pl_save',{orig:p.isNew?null:p.orig,name,songs,photo:p.photo||''});
 if(r.gone){await plLoad();pop('<div>This playlist was deleted in Samsung Music, so these changes can\'t be saved.</div>'+okb());page=null;renderPage();setTab(4);render();return}
 if(r.error){pop('<div style="word-break:break-word">'+esc(r.error)+'</div>'+okb());return}
 await plLoad();toast(r.file_error?'Saved, but the playlist file could not be written':'Playlist saved');
 if(p.isNew){page=null;renderPage();setTab(4);render();go({k:'pl',n:name})}else{page=p.prev;if(page&&page.k=='pl')page.n=name;renderPage();render()}}
async function removeFromPl(){const p=plFind(page.n);if(!p)return;const rm=new Set([...asel].map(i=>D[i].p));asel.clear();mb.style.display='none';
 const songs=p.songs.filter(e=>!rm.has(e)),r=await api('/api/pl_save',{orig:p.name,name:p.name,songs});await plLoad();
 toast(rm.size+(rm.size==1?' song':' songs')+' removed from the playlist');fabU();if(page)rp();render();}
function plDeleteAsk(p){pop('<div style="font-size:18px;font-weight:500">Delete this playlist?</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.4">"'+esc(p.orig)+'" is removed from the app, together with its file in the playlists folder. The songs stay on your phone.</div><div style="display:flex;gap:10px"><button class="bc" id="dn">Cancel</button><button class="bsv" id="dy" style="background:#ff5c5c">Delete</button></div>',()=>{$('dn').onclick=()=>{md.style.display='none'};$('dy').onclick=async()=>{md.style.display='none';await api('/api/pl_delete',{name:p.orig});await plLoad();page=null;renderPage();setTab(4);render();toast('Playlist deleted')}})}

/* ---- the file in the playlists folder ---- */
function plAskFiles(names){if(!names.length)return;const one=names.length==1;
 pop('<div style="font-size:18px;font-weight:500">Update the playlist file'+(one?'':'s')+'?</div><div style="font-size:14px;color:var(--muted);margin:12px 0 16px;line-height:1.4">'+(one?'"'+esc(names[0])+'" has changed':names.length+' playlists have changed')+'. Replace the old file'+(one?'':'s')+' in your playlists folder, then import '+(one?'it':'them')+' in Samsung Music.</div><div style="display:flex;flex-direction:column;gap:10px"><button class="bsv" id="w1" style="flex:none">Replace file'+(one?'':'s')+'</button><button class="bt" id="w2" style="flex:none">Download instead</button><button class="bc" id="w3" style="flex:none;border-color:transparent">Not now</button></div>',()=>{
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
 $('i1').onclick=async()=>{pop('<div style="font-size:18px">Opening the folder picker…</div><div style="color:var(--muted);margin-top:10px;font-size:14px">Choose the folder with your exported playlists, then tap Use this folder.</div>');const r=await api('/api/pl_pick',{});
  if(r.error||!r.files){pop('<div style="word-break:break-word">'+esc(r.error||'No folder chosen')+'</div><button class="bsv" style="width:100%;margin-top:14px;flex:none" id="i4">Choose a file in the browser</button><button class="bc" style="width:100%;margin-top:10px;flex:none;border-color:transparent" id="i5">Cancel</button>',()=>{$('i4').onclick=()=>{md.style.display='none';plImportBrowser()};$('i5').onclick=()=>{md.style.display='none'}});return}
  if(!r.files.length){pop('<div>No playlist files (.m3u) found in that folder.</div>'+okb());return}
  plPickFiles(r)}})}
async function exportNames(){const L=ord(D.map((d,i)=>({t:d.t,i})).filter(x=>!D[x.i].rn),m).filter(x=>!x.gap&&x.t).map(x=>x.t),txt=L.join('\n');if(!L.length){toast('No songs to export');return}
 let ok=false;try{if(window.Android&&Android.copyText)ok=!!Android.copyText(txt)}catch(e){}if(!ok)try{await navigator.clipboard.writeText(txt);ok=true}catch(e){try{const ta=document.createElement('textarea');ta.value=txt;ta.style.cssText='position:fixed;left:-999px;top:0';document.body.appendChild(ta);ta.select();ok=document.execCommand('copy');ta.remove()}catch(e2){}}
 if(ok){toast(L.length+(L.length==1?' song name copied':' song names copied'));return}
 if(window.Android&&Android.saveText){Android.saveText('Song names.txt',txt);toast('Saved to your Downloads folder');return}const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([txt],{type:'text/plain'}));a.download='Song names.txt';document.body.appendChild(a);a.click();a.remove();toast('Could not copy, so it was downloaded as a file')}

/* ---- creating: pick, find similar, paste ---- */
function plAsk(cb,title,val){pop('<div style="font-size:18px;font-weight:500">'+(title||'Create new playlist')+'</div><div style="font-size:13px;color:var(--muted);margin-top:14px">Playlist name</div><input class="in" id="nm" autocomplete="off" value="'+esc(val||'')+'"><div id="er" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 8px"></div><div style="display:flex;gap:10px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Next</button></div>',()=>{
 const i=$('nm'),er=$('er');i.focus();i.oninput=()=>er.textContent='';$('ac').onclick=()=>{md.style.display='none'};
 $('ax').onclick=()=>{const v=i.value.trim();if(!v){er.textContent='Enter a playlist name';return}if(PL.some(x=>x.name.toLowerCase()==v.toLowerCase())){er.textContent='That playlist already exists';return}md.style.display='none';cb(v)}})}
function createPl(){pop('<div style="font-size:18px;font-weight:500">Create new playlist</div><div style="display:flex;flex-direction:column;gap:10px;margin-top:16px"><button class="bt" id="c1" style="flex:none">Pick songs</button><button class="bt" id="c2" style="flex:none">Find similar songs</button><button class="bt" id="c3" style="flex:none">Paste an AI list</button><button class="bc" id="c4" style="flex:none;border-color:transparent">Cancel</button></div>',()=>{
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
 const tk=++srchTok;pop('<div style="font-size:18px;font-weight:500">Searching…</div><div style="display:flex;align-items:center;gap:10px;margin-top:16px;color:var(--muted);font-size:14px"><span class="spn"></span>Asking music websites for similar songs</div><div style="color:var(--muted);margin-top:12px;font-size:13px">Tap anywhere outside this box to cancel.</div>');srchOn=true;
 const r=await api('/api/pl_similar',{title,artist});if(tk!==srchTok)return;srchOn=false;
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
function plInfo(title,text,names,rmTitle){pop('<div style="font-size:18px;font-weight:500">'+esc(title)+'</div><div style="font-size:14px;color:var(--muted);margin:10px 0 14px;line-height:1.45">'+esc(text)+'</div>'+(names.length?'<div id="rm1" role="button" style="color:var(--accent);font-size:15px;cursor:pointer;display:inline-block;margin-bottom:16px">Read more</div>':'')+'<div style="display:flex;justify-content:flex-end"><button class="bsv" id="ok1" style="flex:none;padding:10px 28px">OK</button></div>',()=>{$('ok1').onclick=()=>{md.style.display='none'};if($('rm1'))$('rm1').onclick=()=>plReadMore(names,rmTitle)})}
function plNotFound(miss,n){plInfo(n?miss.length+(miss.length==1?' song was':' songs were')+' not found':'None of the songs were found',n?'The other '+n+(n==1?' song is':' songs are')+' in your playlist. Put them in the order you want, then save.':'None of the names you pasted match a song on this phone.',miss,'Not found')}
function pasteAi(){pop('<div style="font-size:18px;font-weight:500">Paste an AI list</div><div class="nt">Your song names are copied. Paste them into your AI and ask for a playlist, then paste its answer here, one song per line.</div><textarea class="in" id="pt" rows="9" style="resize:none"></textarea><div style="display:flex;gap:10px;margin-top:12px"><button class="bc" id="ac">Cancel</button><button class="bsv" id="ax">Next</button></div>',()=>{
 $('ac').onclick=()=>{md.style.display='none'};
 $('ax').onclick=()=>{const L=$('pt').value.split(/\r?\n/).map(cleanLine).filter(Boolean);if(!L.length){toast('Paste a list first');return}
  const ids=[],seen=new Set(),miss=[];L.forEach(x=>{const i=matchSong(x);if(i<0)miss.push(x);else if(!seen.has(i)){seen.add(i);ids.push(i)}});
  md.style.display='none';
  if(ids.length)openNewPl(plUniq('AI playlist'),ids,{dl:1});
  if(miss.length)setTimeout(()=>plNotFound(miss,ids.length),150)}})}

/* ---- long press to select in the export list; hold-to-select reset ---- */
pg.addEventListener('pointerdown',e=>{const r=e.target.closest('[data-pll]');if(!r||!page||page.k!='pll'||page.mode!='export')return;ep0=[e.clientX,e.clientY];elt=setTimeout(()=>{elt=null;plong=1;const n=decodeURIComponent(r.dataset.pll);const off=page.psel.has(n);off?page.psel.delete(n):page.psel.add(n);rp();dsPage(page.psel,'[data-pll]',x=>decodeURIComponent(x.dataset.pll),n,off)},350)});
pg.addEventListener('pointermove',e=>{if(elt&&Math.hypot(e.clientX-ep0[0],e.clientY-ep0[1])>8){clearTimeout(elt);elt=null}});
['pointerup','pointercancel'].forEach(n=>pg.addEventListener(n,()=>{clearTimeout(elt);elt=null;setTimeout(()=>{plong=0},150)}));
$('ebc').onclick=()=>{page.psel.clear();rp()};
$('ebs').onclick=()=>{const n=[...page.psel];page.psel.clear();rp();plDownload(n)};
ls.addEventListener('change',e=>{if(e.target.id=='lfk'){ST.lastfm=e.target.value.trim();api('/api/settings',{lastfm:ST.lastfm}).then(()=>toast('Saved'))}});

/* ================= v3 additions ================= */
const alIds=n=>D.map((d,i)=>i).filter(i=>!D[i].rn&&D[i].al===n).sort((x,y)=>(+D[x].tr||99)-(+D[y].tr||99));
const arIds=n=>songsOf(n);
const allSel=L=>L.length>0&&L.every(i=>page.sel.has(i));
function togAll(L){const all=allSel(L);L.filter(i=>all||!page.sel.has(i)).forEach(i=>togSel(page.sel,i,'s:'+i))}
const pkSong=i=>{const on=page.sel.has(i);return'<div class="tk'+(on?' sel':'')+'" data-p="'+i+'"><div class="nm" style="width:34px">-</div><div style="flex:1;min-width:0"><div class="t" style="font-size:16px">'+esc(D[i].t)+'</div></div>'+(on?'<span style="color:var(--accent);display:flex;padding-right:6px">'+ic('check',20)+'</span>':'')+'</div>'};
function albBlock(n,L){const on=allSel(L),art=[...new Set(L.map(i=>D[i].a))].join(', ');
 return'<div class="ab2"'+(on?' style="background:var(--highlight);border-radius:18px"':'')+'><div class="r'+(on?' sel':'')+'" data-pall="'+L.join(',')+'" style="flex-direction:column;align-items:center;justify-content:center;gap:0;padding:12px 10px"><div class="art xl'+(on?' on':'')+'">'+ic('music',36)+img(firstP(L))+(on?'<span class="tk2">'+ic('check',32)+'</span>':'')+'</div><div class="an" style="padding:8px 0 0;font-size:18px;text-align:center">'+esc(n||'Unknown album')+'</div><div class="aa" style="margin:2px 0 0;font-size:12px;text-align:center">'+esc(art)+'</div></div>'+L.map(pkSong).join('')+'</div>'}
function pkDetail(){const o=page.open;let h='';
 if(o.k=='al')h=albBlock(o.n,alIds(o.n));
 else{const L=arIds(o.n),by=(x,y)=>(+D[x].tr||99)-(+D[y].tr||99),als=[...new Set(L.map(i=>D[i].al).filter(Boolean))],single=L.filter(i=>!D[i].al);
  h='<div class="pt" style="text-align:center;padding:0 16px 8px">'+esc(o.n)+'</div>'+als.map(a=>albBlock(a,L.filter(i=>D[i].al===a).sort(by))).join('<div style="height:18px"></div>')+(single.length?'<div class="aa" style="margin:'+(als.length?'22px':'4px')+' 0 6px">Songs</div>'+single.map(pkSong).join(''):'')}
 return h+'<div style="height:110px"></div>'}
function fillDetail(){const l=$('pkl');if(!l)return;const st=l.scrollTop;l.innerHTML=pkDetail();l.scrollTop=st}
pg.addEventListener('contextmenu',e=>{if(e.target.closest('.er')&&!e.target.isContentEditable)e.preventDefault()});

/* ---- advanced settings: the folders every stage of the app uses ---- */
const ADV=[['dest','Music folder (all your songs)'],['playlists','Playlists folder'],['covers','Album covers folder (pictures)']];
/* top bar as a pane of glass: see-through tint, a light reflection across it and a bright edge */
document.head.insertAdjacentHTML('beforeend','<style>html .top{background-color:color-mix(in srgb,var(--top) 92%,transparent);background-image:linear-gradient(158deg,rgba(255,255,255,.035),rgba(255,255,255,.01) 32%,rgba(255,255,255,0) 33%,rgba(255,255,255,0) 68%,rgba(255,255,255,.016)),var(--top-img,none);background-size:100% 100%,var(--top-fit,cover);border:1px solid rgba(255,255,255,.035);border-top:0;box-shadow:inset 0 1px 0 rgba(255,255,255,.04),inset 0 -2px 1px rgba(255,255,255,.025),inset 0 -14px 24px rgba(255,255,255,.01),0 8px 22px rgba(0,0,0,.3);-webkit-backdrop-filter:blur(16px) saturate(180%);backdrop-filter:blur(16px) saturate(180%)}</style>');
/* the automatic update check stays silent when it fails; say why once, so a missing pop-up is not a mystery */
window.addEventListener('load',()=>setTimeout(async()=>{if(!(window.Android&&window.Android.installApk))return;let repo='';try{repo=(localStorage.getItem('updRepo')||'').trim()}catch(e){}
 const r=await api('/api/update_check',{repo,token:''});if(r&&r.error&&!r.offline)toast('Update check failed: '+r.error);else if(r&&r.latest!==undefined&&!r.known)toast('Update check: the newest build has no version number')},4000));
async function advSet(){const s=await api('/api/settings');if(s&&s.eff)ST=Object.assign(ST,s);const updInfo=await UPDATER.info();
 pop('<div style="font-size:18px;font-weight:500">Advanced settings</div><div class="sh" style="margin-top:14px">Folders the app uses</div>'+ADV.map(x=>'<div class="r" data-adv="'+x[0]+'" style="margin-top:8px;padding:10px 12px;background:var(--background)"><div style="min-width:0"><div class="t">'+x[1]+'</div><div class="s" style="word-break:break-all;white-space:normal">'+esc((ST.eff||{})[x[0]]||'')+'</div></div></div>').join('')+'<div class="nt">App folder (the app and its settings live here): '+esc((ST.eff||{}).app||'')+'</div><div class="sh" style="margin-top:18px">File types that count as songs</div><div style="display:flex;flex-wrap:wrap;gap:8px">'+ST.all.map(k=>{const on=ST.types.includes(k);return'<div class="ck'+(on?' on':'')+'" data-ty="'+k+'"><div class="bx">'+(on?CHK:'')+'</div>'+k.toUpperCase()+'</div>'}).join('')+'</div><div class="sh" style="margin-top:18px">When renaming</div><div style="display:flex;flex-wrap:wrap;gap:8px">'+[['date','Add the date automatically',ST.auto_date!==0],['album','Add the album automatically',ST.auto_album!==0]].map(x=>'<div class="ck'+(x[2]?' on':'')+'" data-au="'+x[0]+'"><div class="bx">'+(x[2]?CHK:'')+'</div>'+x[1]+'</div>').join('')+'</div><div class="nt">After a rename the app looks up the release date and the album of the renamed songs online, only where they are empty.</div><div class="sh" style="margin-top:18px">Tags</div><div style="display:flex;flex-direction:column;gap:8px">'+TAGS.map((t,j)=>{const n=D.filter(d=>!d.rn&&t[2](d)).length;return'<div class="ck'+(n?' on':'')+'" data-tag="'+j+'"><div class="bx">'+(n?CHK:'')+'</div>'+t[1]+' ('+n+')</div>'}).join('')+'</div><div class="sh" style="margin-top:18px">Last.fm key (optional)</div><input class="in" id="lfk2" autocomplete="off" placeholder="Helps Find similar songs" value="'+esc(ST.lastfm||'')+'"><div class="nt">A free key gives better similar-song results. <a href="https://www.last.fm/api/account/create" target="_blank" style="color:var(--accent)">Get one at last.fm</a>: sign in, give the app any name, and paste the API key here.</div><div class="sh" style="margin-top:18px">Spotify keys (optional)</div><input class="in" id="spi" autocomplete="off" placeholder="Client ID" value="'+esc(ST.sp_id||'')+'"><input class="in" id="sps" autocomplete="off" placeholder="Client secret" style="margin-top:8px" value="'+esc(ST.sp_secret||'')+'"><div class="nt">With these, Missing songs by artist also uses Spotify, which has the most complete list. No login needed. <a href="https://developer.spotify.com/dashboard" target="_blank" style="color:var(--accent)">Open the Spotify developer page</a>, create an app (any name, any redirect address such as https://example.com), then paste its Client ID and Client secret here.</div>'+UPDATER.section(updInfo)+'<div style="display:flex;justify-content:center;margin-top:16px"><button class="bsv" id="advc" style="flex:none;padding:10px 36px">Close</button></div>',()=>{
  $('advc').onclick=()=>{md.style.display='none'};UPDATER.bind(cd);cd.querySelectorAll('[data-adv]').forEach(r=>r.onclick=()=>advEdit(r.dataset.adv));
  cd.querySelectorAll('[data-tag]').forEach(c=>c.onclick=()=>tagSheet(TAGS[+c.dataset.tag]));
  cd.querySelectorAll('[data-au]').forEach(c=>c.onclick=()=>{const k='auto_'+c.dataset.au;ST[k]=ST[k]===0?1:0;api('/api/settings',{[k]:ST[k]});advSet()});
  cd.querySelectorAll('[data-ty]').forEach(c=>c.onclick=()=>{const k=c.dataset.ty;if(ST.types.includes(k)&&ST.types.length==1){toast('Keep at least one file type');return}ST.types=ST.types.includes(k)?ST.types.filter(x=>x!=k):[...ST.types,k];api('/api/settings',{types:ST.types}).then(()=>load());advSet()});
  $('lfk2').onchange=e=>{ST.lastfm=e.target.value.trim();api('/api/settings',{lastfm:ST.lastfm}).then(()=>toast('Saved'))};$('spi').onchange=e=>{ST.sp_id=e.target.value.trim();api('/api/settings',{sp_id:ST.sp_id}).then(()=>toast('Saved'))};$('sps').onchange=e=>{ST.sp_secret=e.target.value.trim();api('/api/settings',{sp_secret:ST.sp_secret}).then(()=>toast('Saved'))}})}
/* one-time catch-up: renamed songs whose file name is not their title; the list is shown before anything changes */
async function nameFix(){let nid;pop('<div style="color:var(--muted)">Checking your songs…</div>');const x=await api('/api/name_check',{});if(!x||x.error){pop('<div>'+esc((x&&x.error)||'Could not check')+'</div>'+okb());return}const L=x.items||[],off=new Set();
 if(!L.length){md.style.display='none';toast('All file names already match');return}
 pop('<div style="font-size:18px;font-weight:500">'+L.length+' file names to change</div><div style="font-size:12px;color:var(--muted);margin:4px 0 10px">Tap a song to leave it as it is.</div><div style="max-height:50vh;overflow-y:auto">'+L.map((f,k)=>'<div data-nf="'+k+'" style="padding:8px 0;border-bottom:.5px solid var(--separator);word-break:break-word"><div style="font-size:12px;color:var(--muted)">'+esc(f.old)+'</div><div>'+esc(f.new)+'</div></div>').join('')+'</div><div style="display:flex;gap:10px;margin-top:12px"><button class="bc" id="nfc" style="flex:1">Cancel</button><button class="bsv" id="nfs" style="flex:1">Rename files</button></div>',()=>{
  document.querySelectorAll('[data-nf]').forEach(el=>el.onclick=e=>{e.stopPropagation();const k=+el.dataset.nf;off.has(k)?off.delete(k):off.add(k);el.style.opacity=off.has(k)?'.35':'1'});
  $('nfc').onclick=()=>{md.style.display='none'};
  $('nfs').onclick=async()=>{pop('<div style="color:var(--muted)">Renaming files…</div>');const y=await api('/api/name_fix',{paths:L.filter((f,k)=>!off.has(k)).map(f=>f.path),_undo:(nid=undoId())});if(y&&y.undo)undoStep(nid);md.style.display='none';await load();const lf=y.left||[];if(y.error||!lf.length){toast(y.error||y.ok+' renamed'+(y.dups?', '+y.dups+(y.dups==1?' duplicate':' duplicates')+' moved to the Trash':''));return}
   pop('<div style="font-size:18px;font-weight:500">'+y.ok+' renamed, '+lf.length+' left as before</div><div style="max-height:50vh;overflow-y:auto;margin-top:8px">'+lf.map(f=>'<div style="padding:8px 0;border-bottom:.5px solid var(--separator);word-break:break-word"><div>'+esc(f.name)+'</div><div style="font-size:12px;color:var(--muted)">'+esc(f.why)+'</div></div>').join('')+'</div><div style="display:flex;margin-top:12px"><button class="bc" id="nfcl" style="flex:1">Close</button></div>',()=>{$('nfcl').onclick=()=>{md.style.display='none'}})}})}
async function untagRenamed(){const n=D.filter(d=>!d.rn&&d.ma=='1').length;if(!n){toast('No song has the tag');return}
 pop('<div style="font-size:18px;font-weight:500">Removing the tag</div><div style="color:var(--muted);margin-top:12px;font-size:14px">Taking the "renamed" tag off '+n+(n==1?' song':' songs')+'…</div>');
 const r=await api('/api/unmark_renamed',{});md.style.display='none';await load();if(tab==3)renderSet();toast(r&&r.error?r.error:'Tag removed from '+((r&&r.ok)||0)+' songs')}
function advEdit(k){const lab=ADV.find(x=>x[0]==k)[1],cur=(ST.eff||{})[k]||'';
 pop('<div style="font-size:18px;font-weight:500">'+lab+' folder</div><div class="k">Full path. Change the last part to rename the folder.</div><input class="in" id="ap" autocomplete="off" value="'+esc(cur)+'"><div id="aer" style="font-size:13px;color:#ff9a9a;min-height:18px;margin:4px 0 6px"></div><button class="bt" id="ab" style="width:100%;flex:none">Choose another folder</button>'+(k=='dest'?'':'<button class="bt" id="ad" style="width:100%;margin-top:8px;flex:none">Use the default</button>')+'<div style="display:flex;gap:10px;margin-top:14px"><button class="bc" id="ax1">Back</button><button class="bsv" id="ax2">Save</button></div>',()=>{
  $('ax1').onclick=advSet;$('ab').onclick=()=>chooseFolder(k);
  if($('ad'))$('ad').onclick=async()=>{const r=await api('/api/setdir',{which:k,path:''});if(r.error){$('aer').textContent=r.error;return}await advSet()};
  $('ax2').onclick=async()=>{const v=$('ap').value.trim();if(!v){$('aer').textContent='Enter a folder path';return}const r=await api('/api/setdir',{which:k,path:v,move:1});if(r.error){$('aer').textContent=r.error;return}toast('Saved');await load();await advSet()}})}
ls.addEventListener('click',e=>{if(e.target.closest('#adv'))advSet();if(e.target.closest('#nfx'))nameFix();if(e.target.closest('#rnset'))setupAsk(1);if(e.target.closest('#trs'))openTrash();if(e.target.closest('#rntag'))untagRenamed()});
(function(){function show(m){try{if(window.Android&&Android.logError)Android.logError(m)}catch(e){}try{fetch('/api/log',{method:'POST',body:JSON.stringify({msg:m})})}catch(e){}let b=document.getElementById('crashbox');if(!b){b=document.createElement('div');b.id='crashbox';b.style.cssText='position:fixed;left:8px;right:8px;top:8px;z-index:99999;background:#5a1620;color:#fff;border-radius:12px;padding:12px;font:12px/1.35 monospace;max-height:50vh;overflow:auto;white-space:pre-wrap;word-break:break-word';document.body.appendChild(b)}b.textContent='Something went wrong (saved to the log file). Tap to close.\n\n'+m;b.onclick=()=>b.remove()}window.__crash=show;window.addEventListener('error',e=>{if(/ResizeObserver loop/.test(e.message||'')){e.stopImmediatePropagation();return}show((e.message||'error')+' at line '+(e.lineno||'?'))});window.addEventListener('unhandledrejection',e=>show('Promise error: '+((e.reason&&e.reason.message)||e.reason)));window.androidBack=function(){try{if(md.style.display=='flex'){md.style.display='none';return true}if(page&&page.prev){page=page.prev;mn.style.display='none';renderPage();return true}}catch(e){}return false}})();
function albumFor(d,data){if(!data||!data.albums)return'';let best='',by=1e9;data.albums.forEach(a=>{if((a.tracks||[]).some(t=>sameT(d.t,t.title))){const y=+a.year||9999;if(!best||y<by){by=y;best=a.title}}});if(!best)(data.singles||[]).forEach(x=>{if(!best&&sameT(d.t,x.title))best=x.title});return best||''}
/* after renaming: the album and the release date of the songs that were just renamed are looked up online (only where empty; both can be switched off in the advanced settings) */
/* albums written almost the same (capitals, accents, extra spaces) are shown as one, under the most common spelling */
function mergeAlbs(){api('/api/links',{}).then(x=>{LINKS=x.links||{};PCT.clear()});PCT.clear();const k=x=>nz(x).replace(/\s+/g,' ').trim(),C=new Map();D.forEach(d=>{if(!d.al)return;const m=C.get(k(d.al))||new Map();m.set(d.al,(m.get(d.al)||0)+1);C.set(k(d.al),m)});D.forEach(d=>{if(!d.al)return;d.al=[...C.get(k(d.al))].sort((a,b)=>b[1]-a[1])[0][0];d._o.al=d.al})}
async function dateMark(L){const M=L.filter(d=>d.p&&goodY(d.y));if(!M.length)return;await api('/api/date_mark',{paths:M.map(d=>d.p)});M.forEach(d=>d.dm=true)}
async function autoFill(names){const wy=ST.auto_date!==0,wa=ST.auto_album!==0;if(!wy&&!wa)return;const set=new Set(names||[]);if(!set.size)return;
 await dateMark(D.filter(d=>!d.rn&&d.ma=='1'&&d.p&&set.has(stem(d.p.split('/').pop()))));
 const idx=D.map((d,i)=>i).filter(i=>{const d=D[i];return!d.rn&&d.ma=='1'&&d.p&&set.has(stem(d.p.split('/').pop()))&&((wy&&badY(d.y))||(wa&&!String(d.al||'').trim()))});if(!idx.length)return;
 const byA=new Map();idx.forEach(i=>{const d=D[i],t=String(d.t||''),j=t.lastIndexOf(' - '),a=(d.a&&d.a!=='Unknown'?d.a:(j>0?t.slice(j+3).split(', ')[0]:''))||'';const k=skel(a);if(!byA.has(k))byA.set(k,{a,L:[]});byA.get(k).L.push(i)});
 const A=[...byA.values()],L=[];let n=0;const work=async()=>{while(n<A.length){const g=A[n++];let data=null;if(g.a)try{data=await discGet2(g.a,true,1)}catch(e){}g.L.forEach(i=>{const d=D[i];let ch=false;if(wy&&badY(d.y)){const y=yearFor(d,data);if(y){d.y=y;ch=true}}if(wa&&!String(d.al||'').trim()){const al=albumFor(d,data);if(al){d.al=al;ch=true}}if(ch)L.push(d)})}};
 await Promise.all([work(),work(),work()]);const R=D.filter(d=>!d.rn&&d.ma=='1'&&d.p&&set.has(stem(d.p.split('/').pop())));if(!L.length){await dateMark(R);return}if(await persist(L,true)){await dateMark(R);render();toast('Album or date added to '+L.length+(L.length==1?' song':' songs'))}}
function revRows(){const by=pmap(),seen=new Set(),fail=[],tg=[];(page.rev||[]).forEach(x=>{const i=by.get(x.path);if(i!==undefined&&!seen.has(i)){seen.add(i);fail.push(i)}});D.forEach((d,i)=>{if(!d.rn&&d.ma=='review'&&!seen.has(i)){seen.add(i);tg.push(i)}});return{fail,tg}}
function rnReview(){const g=revRows(),rowR=i=>'<div class="r'+((open()&&i===cur)||ps.has(i)?' sel':'')+(page.chk&&D[i].dr?' dv':'')+'" data-i="'+i+'">'+tl(0,D[i].p)+'<div style="min-width:0"><div class="t">'+esc(get(i,'t'))+'</div><div class="s">'+esc(get(i,'a'))+'</div></div></div>';
 if(!g.fail.length&&!g.tg.length)return'<div style="padding:24px 12px;color:var(--muted);font-size:14px;line-height:1.5">No songs to review.</div>';
 let h='';
 if(g.fail.length)h+='<div class="gh"><b>Failed to rename ('+g.fail.length+')</b><span>These songs could not be renamed. They are marked to review when you save.</span></div>'+g.fail.map(rowR).join('');
 if(g.fail.length&&g.tg.length)h+='<div style="height:44px"></div><div style="border-top:1px solid var(--separator);margin:0 6px"></div><div style="height:28px"></div>';
 h+=g.tg.map(rowR).join('');
 return h}
async function rnRetry(){const ps_=D.filter(d=>!d.rn&&d.ma=='review').map(d=>d.p);if(!ps_.length)return;await api('/api/review_retry',{paths:ps_});dropRn();page=null;await load();quick()}
let sdSel=null;
function setupAsk(fromSet){
 sdSel=null;let on=!!(fromSet&&ST.move);if(on&&ST.dest)sdSel={path:ST.dest};
 const shortP=p=>String(p||'').replace('/storage/emulated/0','Internal storage');
 pop('<div style="font-size:18px;font-weight:500">After renaming</div><div style="font-size:14px;color:var(--muted);margin:10px 0 14px;line-height:1.45">By default, renamed songs stay where they are.</div><div class="ck'+(on?' on':'')+'" id="smv" style="align-items:flex-start"><div class="bx" style="margin-top:2px;flex:none">'+(on?CHK:'')+'</div><div>Move songs to a dedicated folder after renaming them</div></div><div id="sfl" style="display:'+(on?'block':'none')+';margin-top:14px"><div class="nt" id="sfp" style="margin:0 0 10px;word-break:break-all">'+(sdSel?esc(shortP(sdSel.path)):'No folder chosen yet')+'</div><div style="display:flex;gap:10px"><button class="bt" id="sfn">Create a new folder</button><button class="bt" id="sfc">Choose a folder</button></div><div id="sfm" style="display:none;margin-top:12px"><div style="font-size:13px;color:var(--muted)">Folder name (it is created inside Music)</div><input class="in" id="sfi" autocomplete="off" value="Renamed songs"><button class="bsv" id="sfk" style="width:100%;margin-top:10px;flex:none">Use this name</button></div></div><div id="sfe" style="font-size:13px;color:#ff9a9a;min-height:18px;margin-top:10px"></div><div style="display:flex;gap:10px;margin-top:6px">'+(fromSet?'<button class="bc" id="sfx">Cancel</button>':'')+'<button class="bsv" id="sgo">Continue</button></div>',()=>{
  const er=t=>{$('sfe').textContent=t||''};
  $('smv').onclick=()=>{on=!on;$('smv').classList.toggle('on',on);$('smv').querySelector('.bx').innerHTML=on?CHK:'';$('sfl').style.display=on?'block':'none';er('')};
  $('sfn').onclick=()=>{$('sfm').style.display='block';$('sfi').focus();er('')};
  $('sfk').onclick=()=>{const nm=$('sfi').value.replace(/[\\\/:*?"<>|]/g,'').trim();if(!nm){er('Enter a folder name');return}sdSel={name:nm};$('sfp').textContent='New folder: Music/'+nm;$('sfm').style.display='none';er('')};
  $('sfc').onclick=async()=>{er('');const r=await api('/api/pick_path',{});if(r&&r.path){sdSel={path:r.path};$('sfp').textContent=shortP(r.path);$('sfm').style.display='none'}else er((r&&r.error)||'No folder chosen')};
  if($('sfx'))$('sfx').onclick=()=>{md.style.display='none'};
  $('sgo').onclick=async()=>{if(on&&!sdSel){er('Choose or create a folder first');return}const r=await api('/api/setup',{move:on?1:0,path:(sdSel&&sdSel.path)||'',name:(sdSel&&sdSel.name)||''});if(!r||r.error){er((r&&r.error)||'Could not save');return}md.style.display='none';await load();toast(on?'Renamed songs will be moved to '+String(r.path||'').split('/').pop():'Renamed songs will stay where they are')};
 })}
window.androidBack=function(){try{
 if($('askp')){$('askp').remove();return true}
 if($('cvr')&&!open()&&md.style.display!='flex'){cvClose();return true}
 if($('fp').style.display=='flex'){$('fp').style.display='none';return true}
 const dlg=x=>{if(x.style.display!='flex')return false;const bs=[...x.querySelectorAll('button')],c=bs.find(b=>/^cancel$/i.test(b.textContent.trim()))||bs.find(b=>/^(ok|close)$/i.test(b.textContent.trim()));if(c)c.click();return true};
 if(dlg($('md2'))||dlg(md))return true;
 if($('lkv')){$('lkv').remove();return true}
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
/* ===== first-open welcome: centred pop-up, 1 second quiet, 2 seconds of confetti, then it drops away. Only once per install. ===== */
function showWelcome(){const WL=(window.ANIM&&ANIM.welcome)||{};let seen=false;try{seen=localStorage.getItem('welcomed')=='1'}catch(e){}if(seen&&!WL.alwaysShow)return;try{localStorage.setItem('welcomed','1')}catch(e){}
 const ov=document.createElement('div');ov.className='wl-ov';
 const card=document.createElement('div');card.className='wl-card';
 card.innerHTML='<div class="wl-icon"></div><div class="wl-title">Welcome to Re-tag</div><div class="wl-sub">Your music, all in one place</div>';
 const cv=document.createElement('canvas');cv.style.cssText='position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none';
 ov.appendChild(card);ov.appendChild(cv);document.body.appendChild(ov);
 const W=cv.width=window.innerWidth,H=cv.height=window.innerHeight,cx=cv.getContext('2d'),cols=['var(--accent)','#ff5c8a','#ffd34d','#5cd68a','#b47cff','#ff9a3c'],P=[];let closed=false,t0=0,raf=0;
 requestAnimationFrame(()=>{card.style.transform='scale(1)';card.style.opacity='1'});
 const burst=()=>{for(let k=0;k<140;k++){const left=k%2==0,a=(left?-1:1)*(Math.PI/2-0.25-Math.random()*0.7)-Math.PI/2;const sp=H*(0.011+Math.random()*0.014);P.push({x:left?0:W,y:H*0.95,vx:Math.sin(-a*(left?-1:1))*sp*(left?1:-1)*-1*(left?-1:1)*(left?1:1),vy:-sp*(0.8+Math.random()*0.5),w:6+Math.random()*6,h:3+Math.random()*5,r:Math.random()*6,vr:(Math.random()-0.5)*0.4,c:cols[k%cols.length]})}for(const p of P){p.vx=(p.x==0?1:-1)*(1+Math.random()*(W*0.012))}};
 const frame=ts=>{if(closed)return;if(!t0)t0=ts;cx.clearRect(0,0,W,H);for(const p of P){p.vy+=0.28;p.vx*=0.992;p.vy*=0.992;p.x+=p.vx;p.y+=p.vy;p.r+=p.vr;cx.save();cx.translate(p.x,p.y);cx.rotate(p.r);cx.fillStyle=p.c;cx.globalAlpha=Math.max(0,Math.min(1,(H*1.1-p.y)/(H*0.3)));cx.fillRect(-p.w/2,-p.h/2,p.w,p.h);cx.restore()}raf=requestAnimationFrame(frame)};
 const t1=WL.confetti===false?0:setTimeout(()=>{burst();raf=requestAnimationFrame(frame)},WL.confettiAtMs!=null?WL.confettiAtMs:1000);
 const close=()=>{if(closed)return;closed=true;clearTimeout(t1);clearTimeout(t2);cancelAnimationFrame(raf);card.style.transform='translateY(110vh)';card.style.opacity='0.4';ov.style.background='rgba(0,0,0,0)';setTimeout(()=>ov.remove(),520)};
 const t2=setTimeout(close,WL.closeAtMs!=null?WL.closeAtMs:3000);
 ov.addEventListener('click',e=>{if(!card.contains(e.target))close()});
}
showWelcome();
fabU();load().then(async()=>{warmAlbums();await plLoad();plSync()});
api('/api/settings').then(s=>{if(s&&!s.error&&!s.setup)setupAsk(0)});
/* the on-screen keyboard: the bottom bars (progress, Cancel / Save) stay where they are and the keyboard simply covers them */
(function(){let mh=innerHeight,mw=innerWidth;const f=()=>{if(innerWidth!==mw){mw=innerWidth;mh=innerHeight}if(innerHeight>mh)mh=innerHeight;const k=mh-innerHeight;document.documentElement.style.setProperty('--kb',(k>120?k:0)+'px')};addEventListener('resize',f);f()})();
</script></body></html>
"""

CLEANER_B64 = """
IiIiCk11c2ljIGNsZWFuZXIgdjYgZm9yIFRlcm11eCAoQW5kcm9pZCkuCgpGaW5hbCBuYW1lIGFuZCB0YWdzOiAgIFRpdGxlIC0gQXJ0aXN0MSwgQXJ0aXN0
MgoKICBweXRob24gbXVzaWNfY2xlYW5lci5weSAgICAgICAgICBEUlkgUlVOOiBzaG93cyB0aGUgcGxhbiwgY2hhbmdlcyBub3RoaW5nCiAgcHl0aG9uIG11
c2ljX2NsZWFuZXIucHkgLS1nbyAgICAgcmVhbCBydW4sIHRoZW4gYXNrcyBhYm91dCBzb25ncyBpbiAiUmV2aWV3IE5vdyIKICBweXRob24gbXVzaWNfY2xl
YW5lci5weSAtLWFzayAgICBvbmx5IGFzayBhYm91dCB0aGUgc29uZ3MgYWxyZWFkeSBpbiAiUmV2aWV3IE5vdyIKICBweXRob24gbXVzaWNfY2xlYW5lci5w
eSAtLWNoZWNrICBsb29rIGZvciBicm9rZW4gZmlsZXMgaW4gRG9uZSAvIFJldmlldyBOb3cgLyBUbyByZXZpZXcKICBweXRob24gbXVzaWNfY2xlYW5lci5w
eSAtLXJlZG8gICBydW4gdGhlIGJhdGNoIGFnYWluIG9uIHRoZSBzb25ncyBpbiAiVG8gcmV2aWV3IiAoYWRkIC0tZ28gZm9yIHJlYWwpCgpOZXZlciBkZWxl
dGVzIGFueXRoaW5nLgogIERvbmUgICAgICAgICAgZmluaXNoZWQgc29uZ3MKICBSZXZpZXcgTm93ICAgIG5hbWVzIHdpdGggKGJyYWNrZXRzKSBvciAicXVv
dGVzIjogeW91IGFuc3dlciBZIC8gTiAvIFMgZm9yIGVhY2gKICBUbyByZXZpZXcgICAgIGNhbid0IHRlbGwgd2hlcmUgdGhlIGFydGlzdCBlbmRzCiIiIgpp
bXBvcnQgaHRtbAppbXBvcnQganNvbgppbXBvcnQgb3MKaW1wb3J0IGRpZmZsaWIsIHVuaWNvZGVkYXRhCmltcG9ydCByZQppbXBvcnQgc2h1dGlsCmltcG9y
dCBzdWJwcm9jZXNzCmltcG9ydCBzeXMKaW1wb3J0IHVuaWNvZGVkYXRhCmZyb20gY29sbGVjdGlvbnMgaW1wb3J0IENvdW50ZXIKZnJvbSBkaWZmbGliIGlt
cG9ydCBTZXF1ZW5jZU1hdGNoZXIKCmltcG9ydCBtdXRhZ2VuCmltcG9ydCBtdXRhZ2VuLm1wMwpmcm9tIG11dGFnZW4uaWQzIGltcG9ydCBJRDMsIElEM05v
SGVhZGVyRXJyb3IsIFRJVDIsIFRQRTEsIFRQRTIKCkJBU0UgPSAiL3N0b3JhZ2UvZW11bGF0ZWQvMCIKRE9XTkxPQURTID0gQkFTRSArICIvRG93bmxvYWQv
VGVzdCIKTVVTSUMgPSBCQVNFICsgIi9Eb3dubG9hZC9Eb25lIgpSRVZJRVcgPSBCQVNFICsgIi9Eb3dubG9hZC9UbyByZXZpZXciClJFVklFV19OT1cgPSBC
QVNFICsgIi9Eb3dubG9hZC9SZXZpZXcgTm93IgojIEZvbGRlcnMgc2Nhbm5lZCB0byBsZWFybiBob3cgeW91ciBhcnRpc3RzIGFyZSBzcGVsbGVkCkxJQl9E
SVJTID0gW0JBU0UgKyAiL011c2ljIiwgQkFTRSArICIvRG93bmxvYWQiXQoKU09VUkNFID0gUkVWSUVXIGlmICItLXJlZG8iIGluIHN5cy5hcmd2IGVsc2Ug
RE9XTkxPQURTICAjIHdoaWNoIGZvbGRlciB0aGUgYmF0Y2ggcmVhZHMKQVJUSVNUU19GSUxFID0gb3MucGF0aC5leHBhbmR1c2VyKCJ+L2FydGlzdHMudHh0
IikKQ0FDSEVfRklMRSA9IG9zLnBhdGguZXhwYW5kdXNlcigifi8ubXVzaWNfY2xlYW5lcl9jYWNoZS5qc29uIikKR08gPSAiLS1nbyIgaW4gc3lzLmFyZ3YK
QVNLX09OTFkgPSAiLS1hc2siIGluIHN5cy5hcmd2CkNIRUNLX09OTFkgPSAiLS1jaGVjayIgaW4gc3lzLmFyZ3YKUkVETyA9ICItLXJlZG8iIGluIHN5cy5h
cmd2CkVYVFMgPSAoIi5tcDMiLCAiLm00YSIsICIuZmxhYyIsICIub2dnIikKCklOUExBQ0UgPSBUcnVlICAjIHNvbmdzIGFyZSByZW5hbWVkIHdoZXJlIHRo
ZXkgYXJlOyBhIGhpZGRlbiB0YWcgc2F5cyB3aGF0IGhhcHBlbmVkIHRvIGVhY2ggb25lCgoKZGVmIHNvbmdfc3RhdGUocGF0aCk6CiAgICAiIiJUaGUgaGlk
ZGVuIHRhZyBvbmx5IHRoaXMgYXBwIHJlYWRzOiAnMScgcmVuYW1lZCwgJ3JldmlldycgdG8gcmV2aWV3LCAnbm93JyByZXZpZXcgbm93LCAnJyB1bnRvdWNo
ZWQuIiIiCiAgICB0cnk6CiAgICAgICAgZXh0ID0gb3MucGF0aC5zcGxpdGV4dChwYXRoKVsxXS5sb3dlcigpCiAgICAgICAgaWYgZXh0ID09ICIubXAzIjoK
ICAgICAgICAgICAgZiA9IElEMyhwYXRoKS5nZXQoIlRYWFg6TVVTSUNBUFAiKQogICAgICAgICAgICByZXR1cm4gc3RyKGYudGV4dFswXSkgaWYgZiBpcyBu
b3QgTm9uZSBhbmQgZi50ZXh0IGVsc2UgIiIKICAgICAgICBpZiBleHQgaW4gKCIubTRhIiwgIi5tcDQiKToKICAgICAgICAgICAgZnJvbSBtdXRhZ2VuLm1w
NCBpbXBvcnQgTVA0CiAgICAgICAgICAgIHYgPSBNUDQocGF0aCkuZ2V0KCItLS0tOmNvbS5hcHBsZS5pVHVuZXM6TVVTSUNBUFAiKQogICAgICAgICAgICBy
ZXR1cm4gYnl0ZXModlswXSkuZGVjb2RlKCJ1dGYtOCIsICJpZ25vcmUiKSBpZiB2IGVsc2UgIiIKICAgICAgICBpZiBleHQgaW4gKCIuZmxhYyIsICIub2dn
Iik6CiAgICAgICAgICAgIGlmIGV4dCA9PSAiLmZsYWMiOgogICAgICAgICAgICAgICAgZnJvbSBtdXRhZ2VuLmZsYWMgaW1wb3J0IEZMQUMgYXMgVkYKICAg
ICAgICAgICAgZWxzZToKICAgICAgICAgICAgICAgIGZyb20gbXV0YWdlbi5vZ2d2b3JiaXMgaW1wb3J0IE9nZ1ZvcmJpcyBhcyBWRgogICAgICAgICAgICB2
ID0gVkYocGF0aCkuZ2V0KCJtdXNpY2FwcCIpCiAgICAgICAgICAgIHJldHVybiBzdHIodlswXSkgaWYgdiBlbHNlICIiCiAgICBleGNlcHQgRXhjZXB0aW9u
OgogICAgICAgIHBhc3MKICAgIHJldHVybiAiIgoKCmRlZiBtYXJrX3N0YXRlKHBhdGgsIHN0YXRlKToKICAgICIiIldyaXRlIChvciwgd2l0aCBhbiBlbXB0
eSBzdGF0ZSwgcmVtb3ZlKSB0aGUgaGlkZGVuIHRhZy4iIiIKICAgIHRyeToKICAgICAgICBleHQgPSBvcy5wYXRoLnNwbGl0ZXh0KHBhdGgpWzFdLmxvd2Vy
KCkKICAgICAgICBpZiBleHQgPT0gIi5tcDMiOgogICAgICAgICAgICBmcm9tIG11dGFnZW4uaWQzIGltcG9ydCBUWFhYCiAgICAgICAgICAgIHRyeToKICAg
ICAgICAgICAgICAgIHQgPSBJRDMocGF0aCkKICAgICAgICAgICAgZXhjZXB0IElEM05vSGVhZGVyRXJyb3I6CiAgICAgICAgICAgICAgICB0ID0gSUQzKCkK
ICAgICAgICAgICAgdC5kZWxhbGwoIlRYWFg6TVVTSUNBUFAiKQogICAgICAgICAgICBpZiBzdGF0ZToKICAgICAgICAgICAgICAgIHQuYWRkKFRYWFgoZW5j
b2Rpbmc9MywgZGVzYz0iTVVTSUNBUFAiLCB0ZXh0PVtzdGF0ZV0pKQogICAgICAgICAgICB0LnNhdmUocGF0aCwgdjJfdmVyc2lvbj0zKQogICAgICAgIGVs
aWYgZXh0IGluICgiLm00YSIsICIubXA0Iik6CiAgICAgICAgICAgIGZyb20gbXV0YWdlbi5tcDQgaW1wb3J0IE1QNAogICAgICAgICAgICBmID0gTVA0KHBh
dGgpCiAgICAgICAgICAgIGlmIHN0YXRlOgogICAgICAgICAgICAgICAgZlsiLS0tLTpjb20uYXBwbGUuaVR1bmVzOk1VU0lDQVBQIl0gPSBbc3RhdGUuZW5j
b2RlKCldCiAgICAgICAgICAgIGVsc2U6CiAgICAgICAgICAgICAgICBmLnBvcCgiLS0tLTpjb20uYXBwbGUuaVR1bmVzOk1VU0lDQVBQIiwgTm9uZSkKICAg
ICAgICAgICAgZi5zYXZlKCkKICAgICAgICBlbGlmIGV4dCBpbiAoIi5mbGFjIiwgIi5vZ2ciKToKICAgICAgICAgICAgaWYgZXh0ID09ICIuZmxhYyI6CiAg
ICAgICAgICAgICAgICBmcm9tIG11dGFnZW4uZmxhYyBpbXBvcnQgRkxBQyBhcyBWRgogICAgICAgICAgICBlbHNlOgogICAgICAgICAgICAgICAgZnJvbSBt
dXRhZ2VuLm9nZ3ZvcmJpcyBpbXBvcnQgT2dnVm9yYmlzIGFzIFZGCiAgICAgICAgICAgIGYgPSBWRihwYXRoKQogICAgICAgICAgICBpZiBzdGF0ZToKICAg
ICAgICAgICAgICAgIGZbIk1VU0lDQVBQIl0gPSBbc3RhdGVdCiAgICAgICAgICAgIGVsc2U6CiAgICAgICAgICAgICAgICBmLnBvcCgiTVVTSUNBUFAiLCBO
b25lKQogICAgICAgICAgICBmLnNhdmUoKQogICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICBwYXNzCgojIFNhbXN1bmcgTXVzaWMgY2FuIG5vdCB0eXBl
IHRoZXNlIGNhcGl0YWwgR3JlZWsgbGV0dGVycywgc28gc3VjaCBzb25ncyBnbyB0byByZXZpZXcKTk9fVFlQRV9MRVRURVJTID0gIlx1MDM5YVx1MDM5YiIK
SUdOT1JFX0FSVElTVFMgPSB7InVua25vd24iLCAiPHVua25vd24+IiwgInVua25vd24gYXJ0aXN0IiwgInZhcmlvdXMgYXJ0aXN0cyJ9CiMgQXJ0aXN0IHRh
Z3MgdGhhdCBtZWFuIG5vdGhpbmcsIHNvIHRoZXkgYXJlIG5ldmVyIGNvcGllZCBpbnRvIHRoZSBuYW1lCkJBRF9UQUdfQVJUSVNUUyA9IHsibXVzaWMiLCAi
ZG93bmxvYWQiLCAiZG93bmxvYWRzIiwgInVua25vd24iLCAiPHVua25vd24+IiwgInVua25vd24gYXJ0aXN0IiwgInZhcmlvdXMgYXJ0aXN0cyIsICJhcnRp
c3QifQoKIyAtLS0tIEVkaXQgdGhlc2Ugd2hlbmV2ZXIgeW91IHNwb3QgbmV3IGp1bmsgLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0KSlVOS19X
T1JEUyA9IHIib2ZmaWNpYWx8bHlyaWNzP3xhdWRpb3x2aWRlb3x2aXN1YWxpW3N6XWVyfGxpdmV8aGR8aHF8NGt8Y2xpcHx0ZWFzZXJ8Y29sb3IgY29kZWR8
z4PPhM6vz4fOv865fFxkK1xzKmticHN8bXAzIgpKVU5LX1BIUkFTRVMgPSAoCiAgICByIm9mZmljaWFsXHMrKD86bXVzaWNccyspPyg/OnZpZGVvfGF1ZGlv
fGx5cmljXHMrdmlkZW98dmlzdWFsaVtzel1lcikoPzpccytjbGlwKT8iCiAgICByInxtdXNpY1xzK3ZpZGVvfGx5cmljXHMrdmlkZW98dmlkZW9ccytjbGlw
fGZ1bGxccysoPzpzb25nfHZpZGVvKXxmcmVlXHMrZG93bmxvYWQiCiAgICByInx3aXRoXHMrbHlyaWNzP3xseXJpY3M/fHZpc3VhbGlbc3pdZXJ8XGQrXHMq
a2Jwc3wxMDgwcHw3MjBwfDRrfGhkfGhxfG9mZmljaWFsfM+Dz4TOr8+Hzr/OuSIKKQpTSVRFUyA9ICgKICAgIHIiXGIoPzp3d3dcLik/W1x3LV0rXC4oPzpj
b218bmV0fG9yZ3xpb3xpbmZvfGNvfG1lfHJ1fHZpbnxjY3x0b3x0dnxwd3x4eXp8dG9wfGNsdWJ8c2l0ZXxvbmxpbmV8YXBwfGZtfGxvbHxwcm98bGlua3xj
bGlja3xidXp6fHdzfHZpcClcYiIKICAgIHIifFxiW1x3LV0qbXAzW1x3LV0qXC5bYS16XXsyLDZ9XGIiCikKIyBCYW5kcyB3aG9zZSBuYW1lcyBjb250YWlu
ICYgb3IgLCBvciAiYW5kIjoga2VlcCB0aGVtIGFzIE9ORSBhcnRpc3QKS0VFUF9UT0dFVEhFUiA9IHsKICAgICJlYXJ0aCwgd2luZCAmIGZpcmUiLAogICAg
InNpbW9uICYgZ2FyZnVua2VsIiwKICAgICJmbG9yZW5jZSBhbmQgdGhlIG1hY2hpbmUiLAogICAgImhhbGwgJiBvYXRlcyIsCiAgICAidHlsZXIsIHRoZSBj
cmVhdG9yIiwKfQojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLQoK
IyAibGl2ZSIgaXMgb25seSByZW1vdmVkIGF0IHRoZSBFTkQgb2YgYSBuYW1lIG9yIGFzICJsaXZlIGF0L2luL2Zyb20uLi4iCiMgc28gc29uZ3MgbGlrZSAi
TGl2ZSBGb3JldmVyIiBrZWVwIHRoZWlyIHdvcmQuCkxJVkVfVEFJTCA9IHJlLmNvbXBpbGUoCiAgICByIlxibGl2ZVxzKyg/OmF0fGlufGZyb218b258c2Vz
c2lvbnxwZXJmb3JtYW5jZXx2ZXJzaW9ufGFjb3VzdGljfHN0cmVhbSlcYi4qJHxbXHMtXStsaXZlJCIsCiAgICByZS5JLAopCkJSQUNLRVQgPSByZS5jb21w
aWxlKHIiW1woXFtce11bXlwpXF1cfV0qW1wpXF1cfV0iKQpRVU9URV9DSEFSUyA9ICci4oCc4oCd4oCewqvCuycKR0FSQkxFRCA9IHJlLmNvbXBpbGUociJb
w4PDgsOOw49dW19ceDgwLVx4YmZdIikKUVVPVEVfU0VHID0gcmUuY29tcGlsZShyJ1si4oCc4oCewqtdW14i4oCc4oCd4oCewqvCu10qWyLigJ3Cu10nKQpG
RUFUX0JSQUNLRVQgPSByZS5jb21waWxlKHIiW1woXFtdXHMqKD86ZmVhdFwuP3xmdFwuP3xmZWF0dXJpbmd8d2l0aHx3XC4pXHMrKFteXClcXV0rKVtcKVxd
XSIsIHJlLkkpCkZFQVRfUExBSU4gPSByZS5jb21waWxlKHIiXHMrKD86ZmVhdFwuP3xmdFwuP3xmZWF0dXJpbmd8d1wuKVxzKyguKykkIiwgcmUuSSkKQVJU
SVNUX1NQTElUID0gcmUuY29tcGlsZSgKICAgIHIiXHMrKD86ZmVhdFwuP3xmdFwuP3xmZWF0dXJpbmd8d1wuKVxzK3xccyomXHMqfFxzK3hccyt8XHMqLFxz
Knxccyo7XHMqIiwgcmUuSQopCgojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLQojIEFydGlzdCBzcGVsbGluZzogbWF0Y2ggRW5nbGlzaCBzcGVsbGluZ3MgdG8gdGhlIG5hbWVzIGFscmVhZHkgaW4geW91ciBsaWJyYXJ5CiMg
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tCkdSRUVLX1JFID0gcmUu
Y29tcGlsZShyIltcdTAzNzAtXHUwM0ZGXHUxRjAwLVx1MUZGRl0iKQpHUl9ESUdSQVBIUyA9IFsKICAgICgizrHOuSIsICJlIiksICgizrXOuSIsICJpIiks
ICgizr/OuSIsICJpIiksICgiz4XOuSIsICJpIiksICgizr/PhSIsICJ1IiksCiAgICAoIs6zzroiLCAiZyIpLCAoIs6zzrMiLCAiZyIpLCAoIs+Ez4MiLCAi
dHMiKSwKICAgICgiz4TOtiIsICJ0eiIpLCAoIs6xz4UiLCAiYWYiKSwgKCLOtc+FIiwgImVmIiksCl0KR1JfTEVUVEVSUyA9IGRpY3QoemlwKAogICAgIs6x
zrLOs860zrXOts63zrjOuc66zrvOvM69zr7Ov8+Az4HPg8+Cz4TPhc+Gz4fPiM+JIiwKICAgIFsiYSIsICJ2IiwgImciLCAiZCIsICJlIiwgInoiLCAiaSIs
ICJ0IiwgImkiLCAiayIsICJsIiwgIm0iLCAibiIsICJrcyIsICJvIiwKICAgICAicCIsICJyIiwgInMiLCAicyIsICJ0IiwgImkiLCAiZiIsICJoIiwgInBz
IiwgIm8iXSwKKSkKCgpkZWYgaXNfZ3JlZWsocyk6CiAgICByZXR1cm4gYm9vbChHUkVFS19SRS5zZWFyY2gocykpCgoKZGVmIHN0cmlwX2FjY2VudHMocyk6
CiAgICByZXR1cm4gIiIuam9pbihjIGZvciBjIGluIHVuaWNvZGVkYXRhLm5vcm1hbGl6ZSgiTkZEIiwgcykgaWYgdW5pY29kZWRhdGEuY2F0ZWdvcnkoYykg
IT0gIk1uIikKCgpkZWYgcGxhaW5fZm9ybShuYW1lKToKICAgIHJldHVybiBzdHJpcF9hY2NlbnRzKG5hbWUuY2FzZWZvbGQoKSkuc3RyaXAoKQoKCmRlZiBz
b3VuZF9rZXkobmFtZSk6CiAgICAiIiJIb3cgYSBuYW1lIFNPVU5EUywgc28gJ0hlbGVuYSBQYXBhcml6b3UnIGFuZCAnzojOu861zr3OsSDOoM6xz4DOsc+B
zq/Ots6/z4UnIG1hdGNoLiIiIgogICAgcyA9IHBsYWluX2Zvcm0obmFtZSkKICAgIHdvcmRzID0gW10KICAgIGZvciB3IGluIHMuc3BsaXQoKToKICAgICAg
ICAjIHdvcmQgc3RhcnQ6IEdyZWVrIM68z4Avzr3PhCBhbmQgTGF0aW4gIm1wIiBzb3VuZCBsaWtlIGIgLyBkCiAgICAgICAgdyA9IHJlLnN1YihyIl4oPzrO
vM+AfG1wKSIsICJiIiwgdykKICAgICAgICB3ID0gcmUuc3ViKHIiXs69z4QiLCAiZCIsIHcpCiAgICAgICAgdyA9IHcucmVwbGFjZSgizrzPgCIsICJtcCIp
LnJlcGxhY2UoIs69z4QiLCAibnQiKQogICAgICAgIHdvcmRzLmFwcGVuZCh3KQogICAgcyA9ICIgIi5qb2luKHdvcmRzKQogICAgZm9yIGcsIGwgaW4gR1Jf
RElHUkFQSFM6CiAgICAgICAgcyA9IHMucmVwbGFjZShnLCBsKQogICAgcyA9ICIiLmpvaW4oR1JfTEVUVEVSUy5nZXQoYywgYykgZm9yIGMgaW4gcykKICAg
IGZvciBhLCBiIGluICgoInBoIiwgImYiKSwgKCJ0aCIsICJ0IiksICgiY2giLCAiaCIpLCAoImtoIiwgImgiKSwgKCJvdSIsICJ1IiksCiAgICAgICAgICAg
ICAgICAgKCJlaSIsICJpIiksICgib2kiLCAiaSIpLCAoImFpIiwgImUiKSwgKCJlZSIsICJpIiksICgieSIsICJpIiksCiAgICAgICAgICAgICAgICAgKCJj
IiwgImsiKSwgKCJ3IiwgInYiKSwgKCJ4IiwgImtzIiksICgiaiIsICJpIikpOgogICAgICAgIHMgPSBzLnJlcGxhY2UoYSwgYikKICAgIHMgPSBzLnJlcGxh
Y2UoImgiLCAiIikKICAgIHMgPSByZS5zdWIociJbXmEteiBdIiwgIiIsIHMpCiAgICBzID0gcmUuc3ViKHIiKC4pXDErIiwgciJcMSIsIHMpCiAgICByZXR1
cm4gcmUuc3ViKHIiXHMrIiwgIiAiLCBzKS5zdHJpcCgpCgoKY2xhc3MgQXJ0aXN0SW5kZXg6CiAgICBkZWYgX19pbml0X18oc2VsZiwgY291bnRzKToKICAg
ICAgICBzZWxmLmNvdW50cyA9IGNvdW50cwogICAgICAgIHNlbGYucGxhaW4gPSB7fQogICAgICAgIHNlbGYuZ3JlZWsgPSBbXQogICAgICAgIHNlbGYubWF0
Y2hlcyA9IHt9CiAgICAgICAgZm9yIG5hbWUsIGMgaW4gY291bnRzLml0ZW1zKCk6CiAgICAgICAgICAgIHAgPSBwbGFpbl9mb3JtKG5hbWUpCiAgICAgICAg
ICAgIGlmIHAgbm90IGluIHNlbGYucGxhaW4gb3IgYyA+IGNvdW50c1tzZWxmLnBsYWluW3BdXToKICAgICAgICAgICAgICAgIHNlbGYucGxhaW5bcF0gPSBu
YW1lCiAgICAgICAgICAgIGlmIGlzX2dyZWVrKG5hbWUpOgogICAgICAgICAgICAgICAgc2VsZi5ncmVlay5hcHBlbmQoKHNvdW5kX2tleShuYW1lKSwgbmFt
ZSkpCgogICAgZGVmIGZ1enp5X2dyZWVrKHNlbGYsIG5hbWUpOgogICAgICAgIGsgPSBzb3VuZF9rZXkobmFtZSkKICAgICAgICBpZiBub3QgazoKICAgICAg
ICAgICAgcmV0dXJuIE5vbmUKICAgICAgICBiZXN0LCBiZXN0X3Njb3JlID0gTm9uZSwgMC4wCiAgICAgICAgZm9yIGdrLCBnbmFtZSBpbiBzZWxmLmdyZWVr
OgogICAgICAgICAgICBpZiBhYnMobGVuKGdrKSAtIGxlbihrKSkgPiA0OgogICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgc2MgPSBTZXF1
ZW5jZU1hdGNoZXIoTm9uZSwgaywgZ2spLnJhdGlvKCkKICAgICAgICAgICAgaWYgc2MgPiBiZXN0X3Njb3JlIG9yIChzYyA9PSBiZXN0X3Njb3JlIGFuZCBi
ZXN0IGFuZCBzZWxmLmNvdW50c1tnbmFtZV0gPiBzZWxmLmNvdW50c1tiZXN0XSk6CiAgICAgICAgICAgICAgICBiZXN0LCBiZXN0X3Njb3JlID0gZ25hbWUs
IHNjCiAgICAgICAgcmV0dXJuIGJlc3QgaWYgYmVzdF9zY29yZSA+PSAwLjg4IGVsc2UgTm9uZQoKICAgIGRlZiBmdXp6eV90cmFuc2xpdChzZWxmLCBuYW1l
KToKICAgICAgICAiIiJFbmdsaXNoIHNwZWxsaW5nIG9mIGEgR3JlZWsgYXJ0aXN0IGFscmVhZHkgaW4gdGhlIGxpYnJhcnkgKEVsZW5pIEZvdXJlaXJhIC0+
IM6VzrvOrc69zrcgzqbOv8+Fz4HOrc65z4HOsSkuIiIiCiAgICAgICAgayA9IHRyYW5zbGl0KG5hbWUpCiAgICAgICAgaWYgbGVuKGspIDwgNToKICAgICAg
ICAgICAgcmV0dXJuIE5vbmUKICAgICAgICBiZXN0LCBicyA9IE5vbmUsIDAuMAogICAgICAgIGZvciBnbmFtZSBpbiBzZWxmLmNvdW50czoKICAgICAgICAg
ICAgaWYgbm90IGlzX2dyZWVrKGduYW1lKToKICAgICAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgICAgIGdrID0gdHJhbnNsaXQoZ25hbWUpCiAgICAg
ICAgICAgIGlmIGFicyhsZW4oZ2spIC0gbGVuKGspKSA+IDM6CiAgICAgICAgICAgICAgICBjb250aW51ZQogICAgICAgICAgICBzYyA9IFNlcXVlbmNlTWF0
Y2hlcihOb25lLCBrLCBnaykucmF0aW8oKQogICAgICAgICAgICBpZiBzYyA+IGJzIG9yIChzYyA9PSBicyBhbmQgYmVzdCBhbmQgc2VsZi5jb3VudHNbZ25h
bWVdID4gc2VsZi5jb3VudHNbYmVzdF0pOgogICAgICAgICAgICAgICAgYmVzdCwgYnMgPSBnbmFtZSwgc2MKICAgICAgICByZXR1cm4gYmVzdCBpZiBicyA+
PSAwLjgyIGVsc2UgTm9uZQoKICAgIGRlZiBsb29rdXAoc2VsZiwgbmFtZSwgcmVjb3JkPVRydWUpOgogICAgICAgIHBsYWluID0gcGxhaW5fZm9ybShuYW1l
KQogICAgICAgIGlmIGlzX2dyZWVrKG5hbWUpOgogICAgICAgICAgICBmb3VuZCA9IHNlbGYucGxhaW4uZ2V0KHBsYWluKSBvciBzZWxmLmZ1enp5X2dyZWVr
KG5hbWUpCiAgICAgICAgZWxzZToKICAgICAgICAgICAgIyBhIEdyZWVrLXNwZWxsZWQgYXJ0aXN0IGluIHlvdXIgbGlicmFyeSB3aW5zIG92ZXIgYW4gRW5n
bGlzaCBzcGVsbGluZwogICAgICAgICAgICBmb3VuZCA9IHNlbGYuZnV6enlfZ3JlZWsobmFtZSkgb3Igc2VsZi5mdXp6eV90cmFuc2xpdChuYW1lKSBvciBz
ZWxmLnBsYWluLmdldChwbGFpbikKICAgICAgICBpZiBmb3VuZCBhbmQgZm91bmQgIT0gbmFtZSBhbmQgcmVjb3JkOgogICAgICAgICAgICBzZWxmLm1hdGNo
ZXNbbmFtZV0gPSBmb3VuZAogICAgICAgIHJldHVybiBmb3VuZCBvciBuYW1lCgoKZGVmIHNwbGl0X2FydGlzdHModGV4dCk6CiAgICBpZiB0ZXh0Lmxvd2Vy
KCkuc3RyaXAoKSBpbiBLRUVQX1RPR0VUSEVSOgogICAgICAgIHJldHVybiBbdGV4dC5zdHJpcCgpXQogICAgcmV0dXJuIFtwLnN0cmlwKCkgZm9yIHAgaW4g
QVJUSVNUX1NQTElULnNwbGl0KHRleHQpIGlmIHAgYW5kIHAuc3RyaXAoKV0KCgpkZWYgc2Nhbl9saWJyYXJ5KCk6CiAgICAiIiJSZWFkIHRoZSBhcnRpc3Qg
dGFncyBvZiB0aGUgc29uZ3Mgb24gdGhlIHBob25lIChjYWNoZWQsIHNvIGl0J3MgZmFzdCBsYXRlcikuIiIiCiAgICB0cnk6CiAgICAgICAgd2l0aCBvcGVu
KENBQ0hFX0ZJTEUsIGVuY29kaW5nPSJ1dGYtOCIpIGFzIGY6CiAgICAgICAgICAgIGNhY2hlID0ganNvbi5sb2FkKGYpCiAgICBleGNlcHQgRXhjZXB0aW9u
OgogICAgICAgIGNhY2hlID0ge30KICAgIG5ld19jYWNoZSwgY291bnRzID0ge30sIENvdW50ZXIoKQogICAgc2tpcCA9IHtvcy5wYXRoLmFic3BhdGgocCkg
Zm9yIHAgaW4gKFJFVklFVywgUkVWSUVXX05PVyl9CiAgICBzcmNfZGlyID0gb3MucGF0aC5hYnNwYXRoKERPV05MT0FEUykKICAgIGZvciBiYXNlIGluIExJ
Ql9ESVJTOgogICAgICAgIGZvciByb290LCBkaXJzLCBmaWxlcyBpbiBvcy53YWxrKGJhc2UpOgogICAgICAgICAgICBkaXJzWzpdID0gW2QgZm9yIGQgaW4g
ZGlycwogICAgICAgICAgICAgICAgICAgICAgIGlmIG5vdCBkLnN0YXJ0c3dpdGgoIi4iKSBhbmQgb3MucGF0aC5hYnNwYXRoKG9zLnBhdGguam9pbihyb290
LCBkKSkgbm90IGluIHNraXBdCiAgICAgICAgICAgIGZvciBmbiBpbiBmaWxlczoKICAgICAgICAgICAgICAgIGlmIG5vdCBmbi5sb3dlcigpLmVuZHN3aXRo
KEVYVFMpOgogICAgICAgICAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgICAgICAgICBwID0gb3MucGF0aC5qb2luKHJvb3QsIGZuKQogICAgICAgICAg
ICAgICAgdHJ5OgogICAgICAgICAgICAgICAgICAgIG10ID0gb3MucGF0aC5nZXRtdGltZShwKQogICAgICAgICAgICAgICAgZXhjZXB0IE9TRXJyb3I6CiAg
ICAgICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgICAgIGhpdCA9IGNhY2hlLmdldChwKQogICAgICAgICAgICAgICAgaWYgaGl0IGFuZCBo
aXRbMF0gPT0gbXQgYW5kIGxlbihoaXQpID4gMjoKICAgICAgICAgICAgICAgICAgICBuYW1lcywgc3RhdGUgPSBoaXRbMV0sIGhpdFsyXQogICAgICAgICAg
ICAgICAgZWxzZToKICAgICAgICAgICAgICAgICAgICBuYW1lcywgc3RhdGUgPSBbXSwgKHNvbmdfc3RhdGUocCkgaWYgSU5QTEFDRSBlbHNlICIiKQogICAg
ICAgICAgICAgICAgICAgIHRyeToKICAgICAgICAgICAgICAgICAgICAgICAgYSA9IG11dGFnZW4uRmlsZShwLCBlYXN5PVRydWUpCiAgICAgICAgICAgICAg
ICAgICAgICAgIGlmIGEgYW5kIGEuZ2V0KCJhcnRpc3QiKToKICAgICAgICAgICAgICAgICAgICAgICAgICAgIG5hbWVzID0gW3N0cih4KSBmb3IgeCBpbiBh
WyJhcnRpc3QiXV0KICAgICAgICAgICAgICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICAgICAgICAgICAgICBwYXNzCiAgICAgICAgICAg
ICAgICBuZXdfY2FjaGVbcF0gPSBbbXQsIG5hbWVzLCBzdGF0ZV0KICAgICAgICAgICAgICAgIGlmIElOUExBQ0UgYW5kIG9zLnBhdGguYWJzcGF0aChyb290
KSA9PSBzcmNfZGlyIGFuZCBzdGF0ZSAhPSAiMSI6CiAgICAgICAgICAgICAgICAgICAgY29udGludWUgICMgc3RpbGwgd2FpdGluZyB0byBiZSByZW5hbWVk
OiBub3QgcGFydCBvZiB0aGUgbGlicmFyeSB5ZXQKICAgICAgICAgICAgICAgIGZvciByYXcgaW4gbmFtZXM6CiAgICAgICAgICAgICAgICAgICAgZm9yIG4g
aW4gc3BsaXRfYXJ0aXN0cyhyYXcpOgogICAgICAgICAgICAgICAgICAgICAgICBpZiBuLmxvd2VyKCkgbm90IGluIElHTk9SRV9BUlRJU1RTOgogICAgICAg
ICAgICAgICAgICAgICAgICAgICAgY291bnRzW25dICs9IDEKICAgIHRyeToKICAgICAgICB3aXRoIG9wZW4oQ0FDSEVfRklMRSwgInciLCBlbmNvZGluZz0i
dXRmLTgiKSBhcyBmOgogICAgICAgICAgICBqc29uLmR1bXAobmV3X2NhY2hlLCBmLCBlbnN1cmVfYXNjaWk9RmFsc2UpCiAgICBleGNlcHQgRXhjZXB0aW9u
OgogICAgICAgIHBhc3MKICAgIHJldHVybiBjb3VudHMKCgpkZWYgdGFnX2FydGlzdHMocGF0aCk6CiAgICAiIiJUaGUgYXJ0aXN0IGFscmVhZHkgd3JpdHRl
biBpbiB0aGUgZmlsZSdzIHRhZyAoaWdub3JpbmcgTXVzaWMgLyBEb3dubG9hZCAvIFVua25vd24pLiIiIgogICAgdHJ5OgogICAgICAgIGEgPSBtdXRhZ2Vu
LkZpbGUocGF0aCwgZWFzeT1UcnVlKQogICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICByZXR1cm4gW10KICAgIGlmIG5vdCBhOgogICAgICAgIHJldHVy
biBbXQogICAgZm9yIGtleSBpbiAoImFydGlzdCIsICJhbGJ1bWFydGlzdCIpOgogICAgICAgIG91dCA9IFtdCiAgICAgICAgZm9yIHYgaW4gYS5nZXQoa2V5
KSBvciBbXToKICAgICAgICAgICAgZm9yIG4gaW4gc3BsaXRfYXJ0aXN0cyhzdHIodikpOgogICAgICAgICAgICAgICAgaWYgbi5sb3dlcigpIG5vdCBpbiBC
QURfVEFHX0FSVElTVFMgYW5kIG4gbm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICBvdXQuYXBwZW5kKG4pCiAgICAgICAgaWYgb3V0OgogICAgICAg
ICAgICByZXR1cm4gb3V0CiAgICByZXR1cm4gW10KCgpkZWYgbG9hZF9rbm93bihjb3VudHMpOgogICAgbmFtZXMgPSB7bi5sb3dlcigpIGZvciBuIGluIGNv
dW50c30KICAgIGlmIG9zLnBhdGguZXhpc3RzKEFSVElTVFNfRklMRSk6CiAgICAgICAgd2l0aCBvcGVuKEFSVElTVFNfRklMRSwgZW5jb2Rpbmc9InV0Zi04
IikgYXMgZjoKICAgICAgICAgICAgbmFtZXMgfD0ge2xpbmUuc3RyaXAoKS5sb3dlcigpIGZvciBsaW5lIGluIGYgaWYgbGluZS5zdHJpcCgpfQogICAgcmV0
dXJuIG5hbWVzCgoKZGVmIHJlbWVtYmVyKGFydGlzdHMsIGtub3duKToKICAgIG5ldyA9IFthIGZvciBhIGluIGFydGlzdHMgaWYgYS5sb3dlcigpIG5vdCBp
biBrbm93bl0KICAgIGlmIG5ldzoKICAgICAgICB3aXRoIG9wZW4oQVJUSVNUU19GSUxFLCAiYSIsIGVuY29kaW5nPSJ1dGYtOCIpIGFzIGY6CiAgICAgICAg
ICAgIGZvciBhIGluIG5ldzoKICAgICAgICAgICAgICAgIGYud3JpdGUoYSArICJcbiIpCiAgICAgICAga25vd24udXBkYXRlKGEubG93ZXIoKSBmb3IgYSBp
biBuZXcpCgoKIyAtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0KIyBO
YW1lIGNsZWFuaW5nCiMgLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
CkVNT0pJX1JFID0gcmUuY29tcGlsZSgiW1xVMDAwMUYwMDAtXFUwMDAxRkFGRlx1MjE5MC1cdTIxRkZcdTIzMDAtXHUyM0ZGXHUyNDYwLVx1MjRGRlx1MjVB
MC1cdTI3QkZcdTI5MDAtXHUyOTdGXHUyQjAwLVx1MkJGRlx1RkUwMC1cdUZFMEZcdTIwMERcdTIwRTNcVTAwMEUwMDAwLVxVMDAwRTAwN0ZdKyIpCl9IT01P
ID0geyJvIjogIltvXHUwM2JmXSIsICJhIjogIlthXHUwM2IxXSIsICJpIjogIltpXHUwM2I5XSIsICJlIjogIltlXHUwM2I1XSIsICJ2IjogIlt2XHUwM2Jk
XSIsICJ1IjogIlt1XHUwM2M1XSIsICJ0IjogIlt0XHUwM2M0XSIsICJtIjogIlttXHUwM2JjXSIsICJjIjogIltjXHUwNDQxXSJ9CgoKZGVmIF9zcCh3KToK
ICAgICIiIkEgd29yZCB0aGF0IG1heSBiZSBnbHVlZCB0byB0aGUgdGV4dCBhcm91bmQgaXQsIG1heSBoYXZlIG9uZSBzdHJheSBzcGFjZSBpbnNpZGUgaXQs
IGFuZCBtYXkgdXNlIEdyZWVrIGxvb2stYWxpa2UgbGV0dGVycy4iIiIKICAgIHJldHVybiByIlxzPyIuam9pbihfSE9NTy5nZXQoY2gsIHJlLmVzY2FwZShj
aCkpIGZvciBjaCBpbiB3KQoKCkdMVUVEX0pVTksgPSByZS5jb21waWxlKAogICAgciIoPzwhdW4pKD86IiArICJ8Ii5qb2luKF9zcCh3KSBmb3IgdyBpbiAo
CiAgICAgICAgIm9mZmljaWFsbXVzaWN2aWRlbyIsICJvZmZpY2lhbGx5cmljdmlkZW8iLCAib2ZmaWNpYWx2aWRlb2NsaXAiLCAib2ZmaWNpYWx2aXN1YWxp
emVyIiwgIm9mZmljaWFsdmlkZW8iLAogICAgICAgICJvZmZpY2lhbGF1ZGlvIiwgIm9mZmljaWFsbHlyaWNzIiwgIm9mZmljaWFsbXYiLCAibXVzaWN2aWRl
byIsICJseXJpY3ZpZGVvIiwgInZpZGVvY2xpcCIsICJvZmZpY2lhbCIpKSArIHIiKSIsIHJlLkkpCgoKZGVmIGZpeF9tb2ppYmFrZShzKToKICAgICIiIlJl
cGFpcnMgbmFtZXMgbGlrZSAnRm90acODwqEnIChVVEYtOCB0ZXh0IHRoYXQgd2FzIHJlYWQgYXMgTGF0aW4tMSkuIiIiCiAgICBpZiByZS5zZWFyY2gociJb
w4PDgsOOw49dW1x4ODAtXHhiZl0iLCBzKToKICAgICAgICB0cnk6CiAgICAgICAgICAgIHJldHVybiBzLmVuY29kZSgibGF0aW4tMSIpLmRlY29kZSgidXRm
LTgiKQogICAgICAgIGV4Y2VwdCBVbmljb2RlRXJyb3I6CiAgICAgICAgICAgIHBhc3MKICAgIHJldHVybiBzCgoKZGVmIGNsZWFuKHN0ZW0sIG1vZGU9ImF1
dG8iKToKICAgICIiIgogICAgbW9kZSAiYXV0byI6IGRldGVjdCAoYnJhY2tldHMpIGFuZCAicXVvdGVzIiAtPiByZXR1cm5lZCBpbiBleHRyYXMKICAgIG1v
ZGUgImtlZXAiOiBrZWVwIGJyYWNrZXRzIGFuZCB0aGVpciB0ZXh0CiAgICBtb2RlICJkcm9wIjogcmVtb3ZlIGJyYWNrZXRzIEFORCBxdW90ZWQgdGV4dCBj
b21wbGV0ZWx5CiAgICBSZXR1cm5zICh0ZXh0LCBmZWF0dXJlZF9hcnRpc3RzLCBleHRyYXMpLgogICAgIiIiCiAgICBzID0gZml4X21vamliYWtlKGh0bWwu
dW5lc2NhcGUoc3RlbSkpLnJlcGxhY2UoIl8iLCAiICIpCiAgICBzID0gcmUuc3ViKHIiXGIoTHkpXHM/KHIpXHM/KGljcz8pXGIiLCByIlwxXDJcMyIsIHMs
IGZsYWdzPXJlLkkpICAjIFNQTElUX0pVTks6ICJMeXIgaWNzIiAtPiAiTHlyaWNzIgogICAgcyA9IHJlLnN1YihyIlxiKEx5cilccyhpYylcYiIsIHIiXDFc
MiIsIHMsIGZsYWdzPXJlLkkpCiAgICBzID0gRU1PSklfUkUuc3ViKCIgIiwgcykKICAgIHMgPSByZS5zdWIoU0lURVMsICIiLCBzLCBmbGFncz1yZS5JKQog
ICAgaGFkX2p1bmsgPSBib29sKEdMVUVEX0pVTksuc2VhcmNoKHMpKQogICAgcyA9IEdMVUVEX0pVTksuc3ViKCIgIiwgcykgICMgIi4uLm9mZmljaWFsTXVz
aWNWaWQgZW8iLCBldmVuIHdoZW4gZ2x1ZWQgdG8gdGhlIG5hbWUKICAgIGlmIGhhZF9qdW5rOgogICAgICAgIHMgPSByZS5zdWIociJccytNdXNpYyg/PVxz
Ky1cc3xccyokKSIsICIiLCBzKSAgIyB0aGUgc3RyYXkgIk11c2ljIiBzdWNoIGEgbmFtZSBsZWF2ZXMgYmVoaW5kCiAgICBzID0gcmUuc3ViKHIiKD88PVth
LXpcdTAzYjEtXHUwM2M5XHUwM2FjLVx1MDNjZV0pTXVzaWNcYiIsICIgIiwgcykgICMgZ2x1ZWQgbGVmdG92ZXIgIk11c2ljIgogICAgcyA9IHJlLnN1Yihy
Iig/PD1bXHUwM2IxLVx1MDNjOVx1MDNhYy1cdTAzY2VdKSg/PVtcdTAzOTEtXHUwM2E5XHUwMzg2LVx1MDM4Zl0pIiwgIiAiLCBzKSAgIyDOlc67zq3Ovc63
zqbOv8+Fz4HOrc65z4HOsSAtPiDOlc67zq3Ovc63IM6mzr/Phc+Bzq3Ouc+BzrEKICAgIHMgPSByZS5zdWIociIoPzw9W1x1MDM5MS1cdTAzYTldKSg/PVtc
dTAzOTEtXHUwM2E5XVtcdTAzYjEtXHUwM2M5XHUwM2FjLVx1MDNjZV0pIiwgIiAiLCBzKSAgIyDOkc6hzp/Onc6VzrvOrc69zrcgLT4gzpHOoc6fzp0gzpXO
u86tzr3OtwogICAgcyA9IHJlLnN1YihyIlxiKFvOk86UzpbOmM6azpvOnM6dzp7OoM6hzqPOpM6mzqfOqM6SXSkgKFtcdTAzYjEtXHUwM2M5XHUwM2FjLVx1
MDNjZV17Mix9KSIsIHIiXDFcMiIsIHMpICAjICLOkyDOtM+Nz4POv8+FIiAtPiAizpPOtM+Nz4POv8+FIgoKICAgIGZlYXR1cmVkID0gW10KICAgIGZvciBt
IGluIEZFQVRfQlJBQ0tFVC5maW5kaXRlcihzKToKICAgICAgICBmZWF0dXJlZCArPSBzcGxpdF9hcnRpc3RzKG0uZ3JvdXAoMSkpCiAgICBzID0gRkVBVF9C
UkFDS0VULnN1YigiIiwgcykKCiAgICBkZWYganVua19icmFja2V0KG0pOgogICAgICAgIHJldHVybiAiIiBpZiByZS5zZWFyY2gociJcYig/OiVzKVxiIiAl
IEpVTktfV09SRFMsIG0uZ3JvdXAoMCksIHJlLkkpIGVsc2UgbS5ncm91cCgwKQoKICAgIHMgPSBCUkFDS0VULnN1YihqdW5rX2JyYWNrZXQsIHMpCiAgICBz
ID0gTElWRV9UQUlMLnN1YigiIiwgcykKICAgIHMgPSByZS5zdWIociJcYig/OiVzKVxiIiAlIEpVTktfUEhSQVNFUywgIiIsIHMsIGZsYWdzPXJlLkkpCiAg
ICBzID0gcmUuc3ViKHIiW1woXFtce11ccypbXClcXVx9XSIsICIiLCBzKSAgIyBlbXB0eSBicmFja2V0cyBsZWZ0IGJlaGluZAogICAgcyA9IHJlLnN1Yihy
Il5cZHsxLDN9XHMqWy0uXVxzKiIsICIiLCBzKSAgIyBsZWFkaW5nIHRyYWNrIG51bWJlciBsaWtlICIwMSAtICIKICAgIHMgPSByZS5zdWIociJccysiLCAi
ICIsIHMpLnN0cmlwKCIgLSIpCgogICAgZXh0cmFzID0gQlJBQ0tFVC5maW5kYWxsKHMpICsgUVVPVEVfU0VHLmZpbmRhbGwocykKICAgIGlmIG5vdCBleHRy
YXMgYW5kIGFueShjIGluIHMgZm9yIGMgaW4gIigpW117fSIgKyBRVU9URV9DSEFSUyk6CiAgICAgICAgZXh0cmFzID0gWyJzdHJheSBicmFja2V0IG9yIHF1
b3RlIl0KCiAgICBpZiBtb2RlID09ICJkcm9wIjoKICAgICAgICBzID0gUVVPVEVfU0VHLnN1YigiIiwgcykgICMgdGhlIHF1b3RlZCB0ZXh0IGdvZXMgYXdh
eSBjb21wbGV0ZWx5CiAgICAgICAgcyA9IEJSQUNLRVQuc3ViKCIiLCBzKQogICAgICAgIHMgPSByZS5zdWIociJbXChcKVxbXF1ce1x9XSIsICIiLCBzKQog
ICAgICAgIGZvciBjIGluIFFVT1RFX0NIQVJTOgogICAgICAgICAgICBzID0gcy5yZXBsYWNlKGMsICIiKQogICAgICAgIHMgPSByZS5zdWIociJccysiLCAi
ICIsIHMpLnN0cmlwKCIgLSIpCiAgICByZXR1cm4gcywgZmVhdHVyZWQsIGV4dHJhcwoKCmRlZiBsYWJlbCh0aXRsZSwgYXJ0aXN0cyk6CiAgICByZXR1cm4g
ZiJ7dGl0bGV9IC0geycsICcuam9pbihhcnRpc3RzKX0iCgoKZGVmIHNhZmUobmFtZSk6CiAgICByZXR1cm4gcmUuc3ViKHInW1xcLzoqPyI8PnzigJzigJ3i
gJ7Cq8K7XScsICIiLCBuYW1lKQoKCkdSMkxBVCA9IGRpY3QoemlwKCLOsc6yzrPOtM61zrbOt864zrnOus67zrzOvc6+zr/PgM+Bz4PPgs+Ez4XPhs+Hz4jP
iSIsIFsiYSIsInYiLCJnIiwiZCIsImUiLCJ6IiwiaSIsInRoIiwiaSIsImsiLCJsIiwibSIsIm4iLCJ4IiwibyIsInAiLCJyIiwicyIsInMiLCJ0IiwiaSIs
ImYiLCJjaCIsInBzIiwibyJdKSkKCgpkZWYgdHJhbnNsaXQoeCk6CiAgICB4ID0gdW5pY29kZWRhdGEubm9ybWFsaXplKCJORkQiLCB4Lmxvd2VyKCkpCiAg
ICB4ID0gIiIuam9pbihjIGZvciBjIGluIHggaWYgbm90IHVuaWNvZGVkYXRhLmNvbWJpbmluZyhjKSkucmVwbGFjZSgizr/PhSIsICJvdSIpCiAgICByZXR1
cm4gcmUuc3ViKHIiW15hLXowLTldIiwgIiIsICIiLmpvaW4oR1IyTEFULmdldChjLCBjKSBmb3IgYyBpbiB4KSkKCgpkZWYgc3RyaXBfdHJhaWxpbmdfYXJ0
aXN0KHMsIG5hbWVzLCBpZHgpOgogICAgIiIiJ1NvbmctQXJ0aXN0JyAobm8gc3BhY2VzKSB3aGVyZSB0aGUgYXJ0aXN0IGlzIHdyaXR0ZW4gaW4gRW5nbGlz
aCBidXQgdGhlIHRhZyBpcyBHcmVlay4iIiIKICAgIG0gPSByZS5zZWFyY2gociJccypbLeKAk+KAlF1ccyooW14t4oCT4oCUXSspJCIsIHMpCiAgICBpZiBu
b3QgbToKICAgICAgICByZXR1cm4gcwogICAgY2FuZCA9IG0uZ3JvdXAoMSkuc3RyaXAoKQogICAgZm9yIG4gaW4gbmFtZXM6CiAgICAgICAgc2FtZSA9IGlk
eC5sb29rdXAoY2FuZCwgcmVjb3JkPUZhbHNlKS5sb3dlcigpID09IG4ubG93ZXIoKQogICAgICAgIGlmIHNhbWUgb3IgZGlmZmxpYi5TZXF1ZW5jZU1hdGNo
ZXIoTm9uZSwgdHJhbnNsaXQoY2FuZCksIHRyYW5zbGl0KG4pKS5yYXRpbygpID49IDAuODoKICAgICAgICAgICAgdCA9IHNbOiBtLnN0YXJ0KCldLnN0cmlw
KCIgLSIpCiAgICAgICAgICAgIGlmIHQ6CiAgICAgICAgICAgICAgICByZXR1cm4gdAogICAgcmV0dXJuIHMKCgpkZWYgcHJlZmVyX3RhZ19zcGVsbGluZyhh
cnRpc3RzLCBwYXRoLCBpZHg9Tm9uZSk6CiAgICAiIiJJZiB0aGUgZmlsZSdzIGFydGlzdCB0YWcgc3BlbGxzIGFuIGFydGlzdCBkaWZmZXJlbnRseSAoZS5n
LiBHcmVlayB2cyBFbmdsaXNoKSwgdXNlIHRoZSB0YWcncyBzcGVsbGluZy4iIiIKICAgIGlmIG5vdCBwYXRoOgogICAgICAgIHJldHVybiBhcnRpc3RzCiAg
ICB0cnk6CiAgICAgICAgdGFncyA9IHRhZ19hcnRpc3RzKHBhdGgpCiAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgIHJldHVybiBhcnRpc3RzCiAgICBv
dXQgPSBbXQogICAgZm9yIGEgaW4gYXJ0aXN0czoKICAgICAgICBpZiBpZHggaXMgbm90IE5vbmUgYW5kIGEgaW4gaWR4LmNvdW50czogICMgdGhlIGxpYnJh
cnkgYWxyZWFkeSBzcGVsbHMgdGhpcyBhcnRpc3Q6IGtlZXAgaXQKICAgICAgICAgICAgb3V0LmFwcGVuZChhKQogICAgICAgICAgICBjb250aW51ZQogICAg
ICAgIGZvciBuIGluIHRhZ3M6CiAgICAgICAgICAgIGlmIG4gYW5kIG4gIT0gYSBhbmQgZGlmZmxpYi5TZXF1ZW5jZU1hdGNoZXIoTm9uZSwgdHJhbnNsaXQo
YSksIHRyYW5zbGl0KG4pKS5yYXRpbygpID49IDAuODoKICAgICAgICAgICAgICAgIGEgPSBuCiAgICAgICAgICAgICAgICBicmVhawogICAgICAgIG91dC5h
cHBlbmQoYSkKICAgIHJldHVybiBvdXQKCgpkZWYgZmluZF9saWJyYXJ5X2FydGlzdChzLCBpZHgpOgogICAgIiIiQW4gYXJ0aXN0IGZyb20gdGhlIGxpYnJh
cnkgd3JpdHRlbiBzb21ld2hlcmUgaW4gdGhlIG5hbWUgKGNhcGl0YWxzLCBHcmVlayBvciBFbmdsaXNoKTogcmV0dXJucyAoYXJ0aXN0LCByZXN0IG9mIHRp
dGxlKS4iIiIKICAgIHRva3MgPSBzLnNwbGl0KCkKICAgIG5hbWVzID0gW24gZm9yIG4gaW4gaWR4LmNvdW50cyBpZiBsZW4odHJhbnNsaXQobikpID49IDRd
CiAgICBmb3Igc2l6ZSBpbiAoNCwgMywgMiwgMSk6CiAgICAgICAgZm9yIGkgaW4gcmFuZ2UoMCwgbGVuKHRva3MpIC0gc2l6ZSArIDEpOgogICAgICAgICAg
ICBjaHVuayA9ICIgIi5qb2luKHRva3NbaTppICsgc2l6ZV0pLnN0cmlwKCIgLSwoKVtdIikKICAgICAgICAgICAgayA9IHRyYW5zbGl0KGNodW5rKQogICAg
ICAgICAgICBpZiBsZW4oaykgPCA0OgogICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgZm9yIG4gaW4gbmFtZXM6CiAgICAgICAgICAgICAg
ICBrbiA9IHRyYW5zbGl0KG4pCiAgICAgICAgICAgICAgICBpZiBrID09IGtuIG9yIChhYnMobGVuKGspIC0gbGVuKGtuKSkgPD0gMiBhbmQgZGlmZmxpYi5T
ZXF1ZW5jZU1hdGNoZXIoTm9uZSwgaywga24pLnJhdGlvKCkgPj0gMC44OCk6CiAgICAgICAgICAgICAgICAgICAgcmVzdCA9ICIgIi5qb2luKHRva3NbOmld
ICsgdG9rc1tpICsgc2l6ZTpdKS5zdHJpcCgiIC0sIikKICAgICAgICAgICAgICAgICAgICBpZiByZXN0OgogICAgICAgICAgICAgICAgICAgICAgICByZXR1
cm4gbiwgcmVzdAogICAgcmV0dXJuIE5vbmUKCgpMT09LQUxJS0UgPSBkaWN0KHppcCgiXHUwMzkxXHUwMzkyXHUwMzk1XHUwMzk2XHUwMzk3XHUwMzk5XHUw
MzlhXHUwMzljXHUwMzlkXHUwMzlmXHUwM2ExXHUwM2E0XHUwM2E1XHUwM2E3IiwgIkFCRVpISUtNTk9QVFlYIikpCgoKZGVmIGxhdGluX2NhcHNfbmFtZSh3
KToKICAgICIiIkFuIEFMTC1DQVBTIG5hbWUgdHlwZWQgd2l0aCBHcmVlayBsb29rLWFsaWtlIGxldHRlcnMgKM6RzqHOn86dKSBpcyByZWFsbHkgTGF0aW46
IEFwb24uIiIiCiAgICBpZiB3IGFuZCBhbGwoY2ggaW4gTE9PS0FMSUtFIGZvciBjaCBpbiB3KToKICAgICAgICByZXR1cm4gIiIuam9pbihMT09LQUxJS0Vb
Y2hdIGZvciBjaCBpbiB3KS5jYXBpdGFsaXplKCkKICAgIHJldHVybiB3LmNhcGl0YWxpemUoKSBpZiB3LmlzYXNjaWkoKSBlbHNlIHcKCgpkZWYgZ2x1ZWRf
bGVhZF9hcnRpc3Qocyk6CiAgICAiIiInPENBUFMgTkFNRT4gPEFydGlzdD4gPFRpdGxlPiAtIDxBcnRpc3Q+JzogdGhlIGFydGlzdCBhZnRlciB0aGUgZGFz
aCBpcyB3cml0dGVuIGluc2lkZSB0aGUgZmlyc3QgcGFydCB0b28uCiAgICBUYWtlIGl0IG91dCwgbWFrZSB0aGUgbGVhZGluZyBBTEwtQ0FQUyBuYW1lIGEg
c2Vjb25kIGFydGlzdCwgYW5kIGtlZXAgdGhlIHJlc3QgYXMgdGhlIHRpdGxlLiIiIgogICAgbSA9IHJlLm1hdGNoKHIiXiguKlxTKVxzKy1ccysoW14tXSs/
KVxzKiQiLCBzKQogICAgaWYgbm90IG06CiAgICAgICAgcmV0dXJuIHMKICAgIGxlZnQsIHJpZ2h0ID0gbS5ncm91cCgxKS5zcGxpdCgpLCBtLmdyb3VwKDIp
LnN0cmlwKCkKICAgIG4gPSBsZW4ocmlnaHQuc3BsaXQoKSkKICAgIGZvciBpIGluIHJhbmdlKGxlbihsZWZ0KSAtIG4gKyAxKToKICAgICAgICBjaHVuayA9
ICIgIi5qb2luKGxlZnRbaTppICsgbl0pCiAgICAgICAgazEsIGsyID0gdHJhbnNsaXQoY2h1bmspLCB0cmFuc2xpdChyaWdodCkKICAgICAgICBpZiBrMSBh
bmQgKGsxID09IGsyIG9yIGRpZmZsaWIuU2VxdWVuY2VNYXRjaGVyKE5vbmUsIGsxLCBrMikucmF0aW8oKSA+PSAwLjkpOgogICAgICAgICAgICByZXN0ID0g
bGVmdFs6aV0gKyBsZWZ0W2kgKyBuOl0KICAgICAgICAgICAgbGVhZCA9IFtdCiAgICAgICAgICAgIHdoaWxlIGxlbihyZXN0KSA+IDEgYW5kIDMgPD0gbGVu
KHJlc3RbMF0pIDw9IDcgYW5kIHJlc3RbMF0uaXNhbHBoYSgpIGFuZCByZXN0WzBdLmlzdXBwZXIoKToKICAgICAgICAgICAgICAgIGxlYWQuYXBwZW5kKGxh
dGluX2NhcHNfbmFtZShyZXN0LnBvcCgwKSkpCiAgICAgICAgICAgIGlmIGxlYWQgYW5kIHJlc3Q6CiAgICAgICAgICAgICAgICByZXR1cm4gcmlnaHQgKyAi
LCAiICsgIiAiLmpvaW4obGVhZCkgKyAiIC0gIiArICIgIi5qb2luKHJlc3QpCiAgICAgICAgICAgIHJldHVybiBzCiAgICByZXR1cm4gcwoKCmRlZiBkZWNp
ZGUoc3RlbSwga25vd24sIGlkeCwgbW9kZT0iYXV0byIsIHBhdGg9Tm9uZSk6CiAgICAiIiJSZXR1cm5zIChraW5kLCBkYXRhLCB3aHkpLiBraW5kIGlzICdv
aycsICdleHRyYScgb3IgJ3JldmlldycuIiIiCiAgICBpZiBHQVJCTEVELnNlYXJjaChmaXhfbW9qaWJha2UoaHRtbC51bmVzY2FwZShzdGVtKSkpOgogICAg
ICAgIHJldHVybiAicmV2aWV3IiwgTm9uZSwgImdhcmJsZWQgbGV0dGVycyBpbiB0aGUgZmlsZSBuYW1lIgogICAgcywgZmVhdHVyZWQsIGV4dHJhcyA9IGNs
ZWFuKHN0ZW0sIG1vZGUpCiAgICBpZiBtb2RlID09ICJhdXRvIiBhbmQgZXh0cmFzOgogICAgICAgIHJldHVybiAiZXh0cmEiLCBOb25lLCAiICIuam9pbihl
eHRyYXMpCgogICAgcyA9IGdsdWVkX2xlYWRfYXJ0aXN0KHMpICAjICLOkc6hzp/OnSDOlc67zq3Ovc63IM6mzr/Phc+Bzq3Ouc+BzrEgzpPOtM+Nz4POv8+F
IC0gzpXOu86tzr3OtyDOps6/z4XPgc6tzrnPgc6xIiAtPiAizpXOu86tzr3OtyDOps6/z4XPgc6tzrnPgc6xLCBBcG9uIC0gzpPOtM+Nz4POv8+FIgogICAg
cGFydHMgPSBbcC5zdHJpcCgiIC0iKSBmb3IgcCBpbiByZS5zcGxpdChyIlxzKy1ccysiLCBzKV0KICAgIGlmIGxlbihwYXJ0cykgPT0gMiBhbmQgYWxsKHBh
cnRzKToKICAgICAgICBhLCB0ID0gcGFydHMKCiAgICAgICAgZGVmIGtub3duX2FydGlzdCh4KToKICAgICAgICAgICAgcmV0dXJuIHgubG93ZXIoKSBpbiBr
bm93biBvciBpZHgubG9va3VwKHgsIHJlY29yZD1GYWxzZSkubG93ZXIoKSBpbiBrbm93bgoKICAgICAgICB0YWdzID0gdGFnX2FydGlzdHMocGF0aCkgaWYg
cGF0aCBlbHNlIFtdCgogICAgICAgIGRlZiB0YWdfbWF0Y2goeCk6CiAgICAgICAgICAgIHJldHVybiBhbnkodHJhbnNsaXQoeSkgPT0gdHJhbnNsaXQobikg
b3IgZGlmZmxpYi5TZXF1ZW5jZU1hdGNoZXIoTm9uZSwgdHJhbnNsaXQoeSksIHRyYW5zbGl0KG4pKS5yYXRpbygpID49IDAuOAogICAgICAgICAgICAgICAg
ICAgICAgIGZvciB5IGluIHNwbGl0X2FydGlzdHMoeCkgZm9yIG4gaW4gdGFncykKCiAgICAgICAgYV90YWcsIHRfdGFnID0gKHRhZ19tYXRjaChhKSwgdGFn
X21hdGNoKHQpKSBpZiB0YWdzIGVsc2UgKEZhbHNlLCBGYWxzZSkKICAgICAgICBpZiBhX3RhZyAhPSB0X3RhZzogICMgdGhlIGZpbGUncyBvd24gYXJ0aXN0
IHRhZyB0ZWxscyB1cyB3aGljaCBzaWRlIGlzIHRoZSBhcnRpc3QKICAgICAgICAgICAgaWYgdF90YWc6CiAgICAgICAgICAgICAgICBhLCB0ID0gdCwgYQog
ICAgICAgIGVsc2U6CiAgICAgICAgICAgIGFfa25vd24gPSBhbnkoa25vd25fYXJ0aXN0KHgpIGZvciB4IGluIHNwbGl0X2FydGlzdHMoYSkpCiAgICAgICAg
ICAgIHRfa25vd24gPSBhbnkoa25vd25fYXJ0aXN0KHgpIGZvciB4IGluIHNwbGl0X2FydGlzdHModCkpCiAgICAgICAgICAgIGlmIG5vdCBhX2tub3duIGFu
ZCB0X2tub3duOiAgIyBsb29rcyByZXZlcnNlZCwgc3dhcAogICAgICAgICAgICAgICAgYSwgdCA9IHQsIGEKICAgICAgICBuYW1lcyA9IHNwbGl0X2FydGlz
dHMoYSkKICAgIGVsc2U6CiAgICAgICAgbmFtZXMsIHQgPSBOb25lLCBOb25lCiAgICAgICAgIyBObyAiIC0gIiBpbiB0aGUgbmFtZTogbG9vayBmb3IgYSBL
Tk9XTiBhcnRpc3QgYXQgdGhlIHN0YXJ0CiAgICAgICAgZm9yIG5hbWUgaW4gc29ydGVkKGtub3duLCBrZXk9bGVuLCByZXZlcnNlPVRydWUpOgogICAgICAg
ICAgICBpZiBsZW4obmFtZSkgPj0gMiBhbmQgcy5sb3dlcigpLnN0YXJ0c3dpdGgobmFtZSArICIgIik6CiAgICAgICAgICAgICAgICBuYW1lcywgdCA9IHNw
bGl0X2FydGlzdHMoc1s6IGxlbihuYW1lKV0pLCBzW2xlbihuYW1lKTpdLnN0cmlwKCIgLSIpCiAgICAgICAgICAgICAgICBicmVhawogICAgICAgIGlmIG5v
dCBuYW1lcyBvciBub3QgdDoKICAgICAgICAgICAgZm91bmQgPSBmaW5kX2xpYnJhcnlfYXJ0aXN0KHMsIGlkeCkgICMgYW4gYXJ0aXN0IGZyb20geW91ciBs
aWJyYXJ5IGlzIGhpZGluZyBpbiB0aGUgbmFtZQogICAgICAgICAgICBpZiBmb3VuZDoKICAgICAgICAgICAgICAgIG5hbWVzLCB0ID0gW2ZvdW5kWzBdXSwg
Zm91bmRbMV0KICAgICAgICAgICAgICAgIHJ0ID0gdC5zcGxpdCgpCiAgICAgICAgICAgICAgICBsZWFkID0gW10KICAgICAgICAgICAgICAgIHdoaWxlIGxl
bihydCkgPiAxIGFuZCAzIDw9IGxlbihydFswXSkgPD0gNyBhbmQgcnRbMF0uaXN1cHBlcigpIGFuZCBydFswXS5pc2FscGhhKCk6CiAgICAgICAgICAgICAg
ICAgICAgbGVhZC5hcHBlbmQocnQucG9wKDApKQogICAgICAgICAgICAgICAgaWYgbGVhZDoKICAgICAgICAgICAgICAgICAgICBuYW1lcywgdCA9IG5hbWVz
ICsgWyIgIi5qb2luKGxlYWQpXSwgIiAiLmpvaW4ocnQpCiAgICAgICAgaWYgbm90IG5hbWVzIG9yIG5vdCB0OgogICAgICAgICAgICAjIFN0aWxsIG5vdGhp
bmc6IHVzZSB0aGUgYXJ0aXN0IGFscmVhZHkgd3JpdHRlbiBpbiB0aGUgZmlsZSdzIHRhZwogICAgICAgICAgICB0YWdzID0gdGFnX2FydGlzdHMocGF0aCkg
aWYgcGF0aCBlbHNlIFtdCiAgICAgICAgICAgIGlmIG5vdCB0YWdzOgogICAgICAgICAgICAgICAgcmV0dXJuICJyZXZpZXciLCBOb25lLCAibm8gYXJ0aXN0
IGluIHRoZSBuYW1lIG9yIGluIHRoZSB0YWdzIChhZGQgaXQgdG8gYXJ0aXN0cy50eHQpIgogICAgICAgICAgICBuYW1lcywgdCA9IHRhZ3MsIHMKICAgICAg
ICAgICAgaWYgcy5sb3dlcigpLnN0YXJ0c3dpdGgodGFnc1swXS5sb3dlcigpICsgIiAiKToKICAgICAgICAgICAgICAgIHQgPSBzW2xlbih0YWdzWzBdKTpd
LnN0cmlwKCIgLSIpCiAgICAgICAgICAgIGVsc2U6CiAgICAgICAgICAgICAgICB0ID0gc3RyaXBfdHJhaWxpbmdfYXJ0aXN0KHMsIG5hbWVzLCBpZHgpCgog
ICAgaWYgcmUubWF0Y2gociIoPzpmZWF0XC4/fGZ0XC4/fGZlYXR1cmluZylccyIsIHQsIHJlLkkpOgogICAgICAgIHJldHVybiAicmV2aWV3IiwgTm9uZSwg
ImZlYXR1cmVkIGFydGlzdCBhdCB0aGUgU1RBUlQgb2YgdGhlIHRpdGxlLCBjYW4ndCB0ZWxsIHdoZXJlIHRoZSB0aXRsZSBiZWdpbnMiCgogICAgbSA9IEZF
QVRfUExBSU4uc2VhcmNoKHQpICAjIGUuZy4gIk1vdmUgZmVhdC4gU29tZW9uZSIgb3IgIncuIFNvbWVvbmUiCiAgICBpZiBtOgogICAgICAgIGZlYXR1cmVk
ICs9IHNwbGl0X2FydGlzdHMobS5ncm91cCgxKSkKICAgICAgICB0ID0gdFs6IG0uc3RhcnQoKV0uc3RyaXAoIiAtIikKCiAgICBhcnRpc3RzLCBzZWVuID0g
W10sIHNldCgpCiAgICBmb3IgeCBpbiBuYW1lcyArIGZlYXR1cmVkOgogICAgICAgIHggPSBpZHgubG9va3VwKHgpCiAgICAgICAgaWYgeC5sb3dlcigpIG5v
dCBpbiBzZWVuOgogICAgICAgICAgICBzZWVuLmFkZCh4Lmxvd2VyKCkpCiAgICAgICAgICAgIGFydGlzdHMuYXBwZW5kKHgpCgogICAgaWYgbm90IHQgb3Ig
bm90IGFydGlzdHM6CiAgICAgICAgcmV0dXJuICJyZXZpZXciLCBOb25lLCAibWlzc2luZyB0aXRsZSBvciBhcnRpc3QiCiAgICBpZiBhbnkoYyBpbiBsYWJl
bCh0LCBhcnRpc3RzKSBmb3IgYyBpbiBOT19UWVBFX0xFVFRFUlMpOgogICAgICAgIHJldHVybiAicmV2aWV3IiwgTm9uZSwgImhhcyBhIGNhcGl0YWwgzpog
b3IgzpsgKFNhbXN1bmcgTXVzaWMgY2FuJ3QgdHlwZSB0aGVtKSIKICAgIGFydGlzdHMgPSBwcmVmZXJfdGFnX3NwZWxsaW5nKGFydGlzdHMsIHBhdGgsIGlk
eCkKICAgIHJldHVybiAib2siLCAodCwgYXJ0aXN0cyksICIiCgoKIyAtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0KIyBUYWdzIGFuZCBtb3ZpbmcKIyAtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0KRVhQRUNURUQgPSB7Ii5tcDMiOiAiTVAzIiwgIi5tNGEiOiAiTVA0IiwgIi5mbGFjIjogIkZMQUMi
LCAiLm9nZyI6ICJPZ2cifQoKCmRlZiB0eXBlX3Byb2JsZW0ocmF3LCBwYXRoKToKICAgICIiIkEgZmlsZSByZW5hbWVkIHRvIC5tcDMgYnV0IHJlYWxseSBh
bm90aGVyIGZvcm1hdCBicmVha3Mgd2hlbiB0YWdnZWQuIiIiCiAgICBleHQgPSBvcy5wYXRoLnNwbGl0ZXh0KHBhdGgpWzFdLmxvd2VyKCkKICAgIGtpbmQg
PSB0eXBlKHJhdykuX19uYW1lX18KICAgIHdhbnQgPSBFWFBFQ1RFRC5nZXQoZXh0KQogICAgaWYgd2FudCBhbmQgbm90IGtpbmQuc3RhcnRzd2l0aCh3YW50
KToKICAgICAgICByZXR1cm4gZiJyZWFsbHkgYSB7a2luZH0gZmlsZSBuYW1lZCB7ZXh0fSIKICAgIHJldHVybiBOb25lCgoKZGVmIHdyaXRlX3RhZ3MocGF0
aCwgdGl0bGUsIGFydGlzdHMpOgogICAgZnVsbCA9IGxhYmVsKHRpdGxlLCBhcnRpc3RzKSAgIyB0aXRsZSB0YWc6IFRpdGxlIC0gTWFpbiwgRmVhdHVyZWQK
ICAgIG1haW5fYXJ0aXN0ID0gYXJ0aXN0c1swXSAgICAgICMgYXJ0aXN0IHRhZzogT05MWSB0aGUgbWFpbiBhcnRpc3QKICAgIHJhdyA9IG11dGFnZW4uRmls
ZShwYXRoKQogICAgaWYgcmF3IGlzIE5vbmUgb3IgcmF3LmluZm8ubGVuZ3RoIDwgMToKICAgICAgICByYWlzZSBWYWx1ZUVycm9yKCJub3QgYSByZWFkYWJs
ZSBhdWRpbyBmaWxlIChkYW1hZ2VkIG9yIGVtcHR5KSIpCiAgICBwcm9ibGVtID0gdHlwZV9wcm9ibGVtKHJhdywgcGF0aCkKICAgIGlmIHByb2JsZW06CiAg
ICAgICAgcmFpc2UgVmFsdWVFcnJvcihwcm9ibGVtKQogICAgaWYgaXNpbnN0YW5jZShyYXcsIG11dGFnZW4ubXAzLk1QMyk6ICAjIGEgUkVBTCBtcDMKICAg
ICAgICB0cnk6CiAgICAgICAgICAgIHRhZ3MgPSBJRDMocGF0aCkKICAgICAgICBleGNlcHQgSUQzTm9IZWFkZXJFcnJvcjoKICAgICAgICAgICAgdGFncyA9
IElEMygpCiAgICAgICAgIyBlbmNvZGluZz0xIGlzIFVURi0xNiwgd2hpY2ggaGFuZGxlcyBHcmVlayBsZXR0ZXJzIGluIElEM3YyLjMKICAgICAgICB0YWdz
LnNldGFsbCgiVElUMiIsIFtUSVQyKGVuY29kaW5nPTEsIHRleHQ9W2Z1bGxdKV0pCiAgICAgICAgdGFncy5zZXRhbGwoIlRQRTEiLCBbVFBFMShlbmNvZGlu
Zz0xLCB0ZXh0PVttYWluX2FydGlzdF0pXSkKICAgICAgICB0YWdzLnNldGFsbCgiVFBFMiIsIFtUUEUyKGVuY29kaW5nPTEsIHRleHQ9W2FydGlzdHNbMF1d
KV0pCiAgICAgICAgdGFncy5zYXZlKHBhdGgsIHYyX3ZlcnNpb249MykKICAgICAgICByZXR1cm4KICAgIGF1ZGlvID0gbXV0YWdlbi5GaWxlKHBhdGgsIGVh
c3k9VHJ1ZSkKICAgIGlmIGF1ZGlvIGlzIE5vbmU6CiAgICAgICAgcmFpc2UgVmFsdWVFcnJvcigidW5yZWFkYWJsZSBhdWRpbyBmaWxlIikKICAgIGlmIGF1
ZGlvLnRhZ3MgaXMgTm9uZToKICAgICAgICBhdWRpby5hZGRfdGFncygpCiAgICBhdWRpb1sidGl0bGUiXSA9IGZ1bGwKICAgIGF1ZGlvWyJhcnRpc3QiXSA9
IG1haW5fYXJ0aXN0CiAgICB0cnk6CiAgICAgICAgYXVkaW9bImFsYnVtYXJ0aXN0Il0gPSBhcnRpc3RzWzBdCiAgICBleGNlcHQgRXhjZXB0aW9uOgogICAg
ICAgIHBhc3MKICAgIGF1ZGlvLnNhdmUoKQoKCmRlZiBmaW5pc2goc3JjLCB0aXRsZSwgYXJ0aXN0cywgZXh0LCBrbm93biwgc2NhbiwgZmFsbGJhY2s9Tm9u
ZSk6CiAgICBmb2xkZXIgPSBvcy5wYXRoLmRpcm5hbWUoc3JjKSBpZiBJTlBMQUNFIGVsc2UgTVVTSUMKICAgIGRlc3QgPSBvcy5wYXRoLmpvaW4oZm9sZGVy
LCBzYWZlKGxhYmVsKHRpdGxlLCBhcnRpc3RzKSkgKyBleHQpCiAgICBzYW1lID0gb3MucGF0aC5hYnNwYXRoKGRlc3QpID09IG9zLnBhdGguYWJzcGF0aChz
cmMpCiAgICBpZiBvcy5wYXRoLmV4aXN0cyhkZXN0KSBhbmQgbm90IHNhbWU6CiAgICAgICAgcHJpbnQoIiAgICAgICAgc2tpcHBlZDogYSBzb25nIHdpdGgg
dGhhdCBuYW1lIGFscmVhZHkgZXhpc3RzIikKICAgICAgICByZXR1cm4gRmFsc2UKICAgIHRyeToKICAgICAgICBvcy5tYWtlZGlycyhmb2xkZXIsIGV4aXN0
X29rPVRydWUpCiAgICAgICAgd3JpdGVfdGFncyhzcmMsIHRpdGxlLCBhcnRpc3RzKQogICAgICAgIGlmIG5vdCBzYW1lOgogICAgICAgICAgICBzaHV0aWwu
bW92ZShzcmMsIGRlc3QpCiAgICAgICAgaWYgSU5QTEFDRToKICAgICAgICAgICAgbWFya19zdGF0ZShkZXN0LCAiMSIpCiAgICAgICAgc2NhbiArPSBbc3Jj
LCBkZXN0XQogICAgICAgIHJlbWVtYmVyKGFydGlzdHMsIGtub3duKQogICAgICAgIGNoayA9IG11dGFnZW4uRmlsZShkZXN0LCBlYXN5PVRydWUpCiAgICAg
ICAgcHJpbnQoIiAgICAgICAgYXJ0aXN0IHRhZyBub3c6IiwgY2hrLmdldCgiYXJ0aXN0IikgaWYgY2hrIGVsc2UgIj8iKQogICAgICAgIHJldHVybiBUcnVl
CiAgICBleGNlcHQgRXhjZXB0aW9uIGFzIGU6CiAgICAgICAgcHJpbnQoZiIgICAgICAgIEZBSUxFRDoge2V9IikKICAgICAgICBpZiBmYWxsYmFjazoKICAg
ICAgICAgICAgcHJpbnQoIiAgICAgICAgbWFya2luZyBpdCBhcyBUbyByZXZpZXciKQogICAgICAgICAgICBtb3ZlX3BsYWluKHNyYywgZmFsbGJhY2ssIHNj
YW4pCiAgICAgICAgcmV0dXJuIEZhbHNlCgoKZGVmIG1vdmVfcGxhaW4oc3JjLCBmb2xkZXIsIHNjYW4pOgogICAgaWYgSU5QTEFDRTogICMgbm90aGluZyBp
cyBtb3ZlZDogdGhlIHNvbmcgaXMgb25seSBtYXJrZWQKICAgICAgICBtYXJrX3N0YXRlKHNyYywgIm5vdyIgaWYgb3MucGF0aC5hYnNwYXRoKGZvbGRlcikg
PT0gb3MucGF0aC5hYnNwYXRoKFJFVklFV19OT1cpIGVsc2UgInJldmlldyIpCiAgICAgICAgc2Nhbi5hcHBlbmQoc3JjKQogICAgICAgIHJldHVybgogICAg
aWYgb3MucGF0aC5hYnNwYXRoKG9zLnBhdGguZGlybmFtZShzcmMpKSA9PSBvcy5wYXRoLmFic3BhdGgoZm9sZGVyKToKICAgICAgICByZXR1cm4gICMgYWxy
ZWFkeSB3aGVyZSBpdCBiZWxvbmdzCiAgICBkZXN0ID0gb3MucGF0aC5qb2luKGZvbGRlciwgb3MucGF0aC5iYXNlbmFtZShzcmMpKQogICAgaWYgb3MucGF0
aC5leGlzdHMoZGVzdCk6CiAgICAgICAgcHJpbnQoIiAgICAgICAgc2tpcHBlZDogYWxyZWFkeSBpbiIsIG9zLnBhdGguYmFzZW5hbWUoZm9sZGVyKSkKICAg
ICAgICByZXR1cm4KICAgIHRyeToKICAgICAgICBvcy5tYWtlZGlycyhmb2xkZXIsIGV4aXN0X29rPVRydWUpCiAgICAgICAgc2h1dGlsLm1vdmUoc3JjLCBk
ZXN0KQogICAgICAgIHNjYW4gKz0gW3NyYywgZGVzdF0KICAgIGV4Y2VwdCBFeGNlcHRpb24gYXMgZToKICAgICAgICBwcmludChmIiAgICAgICAgRkFJTEVE
OiB7ZX0gIChmaWxlIGxlZnQgd2hlcmUgaXQgd2FzKSIpCgoKZGVmIHJ1bl9zY2FuKHBhdGhzKToKICAgIHRyeToKICAgICAgICBmb3IgaSBpbiByYW5nZSgw
LCBsZW4ocGF0aHMpLCA0MCk6CiAgICAgICAgICAgIHN1YnByb2Nlc3MucnVuKFsidGVybXV4LW1lZGlhLXNjYW4iXSArIHBhdGhzW2k6aSArIDQwXSwgdGlt
ZW91dD0zMCkKICAgICAgICBwcmludCgiXG5Ub2xkIEFuZHJvaWQgdG8gcmVmcmVzaCB0aGUgbXVzaWMgbGlicmFyeS4iKQogICAgZXhjZXB0IEZpbGVOb3RG
b3VuZEVycm9yOgogICAgICAgIHByaW50KCJcbkNvdWxkIG5vdCByZWZyZXNoOiAndGVybXV4LWFwaScgaXMgbm90IGluc3RhbGxlZC4iKQogICAgZXhjZXB0
IEV4Y2VwdGlvbiBhcyBlOgogICAgICAgIHByaW50KCJcblJlZnJlc2ggZmFpbGVkOiIsIGUpCgoKIyAtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0KIyBUaGUgdHdvIHN0YWdlcwojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t
LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLQpkZWYgYmF0Y2goa25vd24sIGlkeCwgc2Nhbik6CiAgICBpZiBub3Qg
b3MucGF0aC5pc2RpcihTT1VSQ0UpOgogICAgICAgIHByaW50KCJDYW4ndCBzZWUgdGhlIGZvbGRlcjoiLCBTT1VSQ0UpCiAgICAgICAgcHJpbnQoIkNoZWNr
IHRoZSBuYW1lLCBvciBydW4gJ3Rlcm11eC1zZXR1cC1zdG9yYWdlJyBhbmQgdGFwIEFsbG93LiIpCiAgICAgICAgcmV0dXJuCiAgICBtb2RlID0gIlJFQUwg
UlVOIiBpZiBHTyBlbHNlICJEUlkgUlVOIChub3RoaW5nIHdpbGwgY2hhbmdlKSIKICAgIHByaW50KG1vZGUgKyAoIiAgIFtjaGVja2luZyB0aGUgc29uZ3Mg
aW4gVG8gcmV2aWV3XSIgaWYgUkVETyBlbHNlICIiKSArICJcbiIpCiAgICBmb3IgZiBpbiBzb3J0ZWQob3MubGlzdGRpcihTT1VSQ0UpKToKICAgICAgICBp
ZiBub3QgZi5sb3dlcigpLmVuZHN3aXRoKEVYVFMpOgogICAgICAgICAgICBjb250aW51ZQogICAgICAgIHNyYyA9IG9zLnBhdGguam9pbihTT1VSQ0UsIGYp
CiAgICAgICAgaWYgSU5QTEFDRSBhbmQgbm90IFJFRE8gYW5kIHNvbmdfc3RhdGUoc3JjKToKICAgICAgICAgICAgY29udGludWUgICMgYWxyZWFkeSByZW5h
bWVkLCBvciBhbHJlYWR5IHdhaXRpbmcgaW4gVG8gcmV2aWV3CiAgICAgICAgc3RlbSwgZXh0ID0gb3MucGF0aC5zcGxpdGV4dChmKQogICAgICAgIGtpbmQs
IGRhdGEsIHdoeSA9IGRlY2lkZShzdGVtLCBrbm93biwgaWR4LCBwYXRoPXNyYykKCiAgICAgICAgaWYga2luZCA9PSAib2siOgogICAgICAgICAgICB0aXRs
ZSwgYXJ0aXN0cyA9IGRhdGEKICAgICAgICAgICAgZGVzdCA9IG9zLnBhdGguam9pbihvcy5wYXRoLmRpcm5hbWUoc3JjKSBpZiBJTlBMQUNFIGVsc2UgTVVT
SUMsIHNhZmUobGFiZWwodGl0bGUsIGFydGlzdHMpKSArIGV4dCkKICAgICAgICAgICAgaWYgb3MucGF0aC5leGlzdHMoZGVzdCkgYW5kIG9zLnBhdGguYWJz
cGF0aChkZXN0KSAhPSBvcy5wYXRoLmFic3BhdGgoc3JjKToKICAgICAgICAgICAgICAgIGtpbmQsIHdoeSA9ICJyZXZpZXciLCAiYSBzb25nIHdpdGggdGhh
dCBuYW1lIGFscmVhZHkgZXhpc3RzIgoKICAgICAgICBpZiBraW5kID09ICJvayI6CiAgICAgICAgICAgIHByaW50KGYiT0sgICAgICB7Zn0gIC0+ICB7b3Mu
cGF0aC5iYXNlbmFtZShkZXN0KX0iKQogICAgICAgICAgICBpZiBHTzoKICAgICAgICAgICAgICAgIGZpbmlzaChzcmMsIHRpdGxlLCBhcnRpc3RzLCBleHQs
IGtub3duLCBzY2FuLCBSRVZJRVcpCiAgICAgICAgZWxzZToKICAgICAgICAgICAgdGFnID0gIlJFVklFVyBOT1ciIGlmIGtpbmQgPT0gImV4dHJhIiBlbHNl
ICJSRVZJRVciCiAgICAgICAgICAgIHByaW50KGYie3RhZ30gIHtmfSAgICh7d2h5fSkiKQogICAgICAgICAgICBpZiBHTzoKICAgICAgICAgICAgICAgIG1v
dmVfcGxhaW4oc3JjLCBSRVZJRVdfTk9XIGlmIGtpbmQgPT0gImV4dHJhIiBlbHNlIFJFVklFVywgc2NhbikKCgpkZWYgYXNrX3Jldmlldyhrbm93biwgaWR4
LCBzY2FuKToKICAgIGlmIG5vdCBvcy5wYXRoLmlzZGlyKFJFVklFV19OT1cpOgogICAgICAgIHJldHVybgogICAgZmlsZXMgPSBzb3J0ZWQoZiBmb3IgZiBp
biBvcy5saXN0ZGlyKFJFVklFV19OT1cpIGlmIGYubG93ZXIoKS5lbmRzd2l0aChFWFRTKSkKICAgIGlmIG5vdCBmaWxlczoKICAgICAgICByZXR1cm4KICAg
IGlmIG5vdCBzeXMuc3RkaW4uaXNhdHR5KCk6CiAgICAgICAgcHJpbnQoIlxuU29uZ3MgYXJlIHdhaXRpbmcgaW4gUmV2aWV3IE5vdy4gUnVuICdydW5zY3Jp
cHQtYXNrJyB0byBhbnN3ZXIuIikKICAgICAgICByZXR1cm4KICAgIHByaW50KGYiXG57bGVuKGZpbGVzKX0gc29uZyhzKSBpbiBSZXZpZXcgTm93LiIpCiAg
ICBwcmludCgiRm9yIGVhY2ggb25lOiAgWSA9IGtlZXAgdGhlIGV4dHJhIGluZm8sICAgTiA9IHJlbW92ZSBpdCwiKQogICAgcHJpbnQoIiAgICAgICAgICAg
ICAgIFQgPSB0eXBlIHRoZSBuYW1lIHlvdXJzZWxmLCAgIFMgPSBza2lwIHRoaXMgb25lLCAgIFNTUyA9IHNraXAgYWxsIikKICAgIGZvciBpLCBmIGluIGVu
dW1lcmF0ZShmaWxlcywgMSk6CiAgICAgICAgc3RlbSwgZXh0ID0gb3MucGF0aC5zcGxpdGV4dChmKQogICAgICAgIHBhdGggPSBvcy5wYXRoLmpvaW4oUkVW
SUVXX05PVywgZikKICAgICAgICBvcHRpb25zID0ge30KICAgICAgICBmb3Iga2V5LCBtb2RlIGluICgoInkiLCAia2VlcCIpLCAoIm4iLCAiZHJvcCIpKToK
ICAgICAgICAgICAga2luZCwgZGF0YSwgXyA9IGRlY2lkZShzdGVtLCBrbm93biwgaWR4LCBtb2RlLCBwYXRoKQogICAgICAgICAgICBvcHRpb25zW2tleV0g
PSBkYXRhIGlmIGtpbmQgPT0gIm9rIiBlbHNlIE5vbmUKICAgICAgICBwcmludChmIlxuW3tpfS97bGVuKGZpbGVzKX1dIHtmfSIpCiAgICAgICAgZm9yIGtl
eSBpbiAoInkiLCAibiIpOgogICAgICAgICAgICBkID0gb3B0aW9uc1trZXldCiAgICAgICAgICAgIHByaW50KGYiICAge2tleS51cHBlcigpfSAtPiAiICsg
KGxhYmVsKCpkKSBpZiBkIGVsc2UgIihjYW4ndCB0ZWxsIHRoZSBhcnRpc3QgdGhpcyB3YXkpIikpCiAgICAgICAgd2hpbGUgVHJ1ZToKICAgICAgICAgICAg
dHJ5OgogICAgICAgICAgICAgICAgYW5zID0gaW5wdXQoIiAgIFkgLyBOIC8gVCAvIFMgLyBTU1MgPyAiKS5zdHJpcCgpLmxvd2VyKCkKICAgICAgICAgICAg
ZXhjZXB0IEVPRkVycm9yOgogICAgICAgICAgICAgICAgcmV0dXJuCiAgICAgICAgICAgIGlmIGFucyBpbiAoInkiLCAibiIsICJ0IiwgInMiLCAic3NzIik6
CiAgICAgICAgICAgICAgICBicmVhawogICAgICAgIGlmIGFucyA9PSAic3NzIjoKICAgICAgICAgICAgcHJpbnQoIiAgIFNraXBwaW5nIHRoZSByZXN0LiBU
aGV5IHN0YXkgaW4gUmV2aWV3IE5vdy4iKQogICAgICAgICAgICByZXR1cm4KICAgICAgICBpZiBhbnMgPT0gInMiOgogICAgICAgICAgICBjb250aW51ZQog
ICAgICAgIGlmIGFucyA9PSAidCI6CiAgICAgICAgICAgIHRyeToKICAgICAgICAgICAgICAgIHRpdGxlID0gaW5wdXQoIiAgIFRpdGxlOiAiKS5zdHJpcCgp
CiAgICAgICAgICAgICAgICByYXcgPSBpbnB1dCgiICAgQXJ0aXN0cyAobWFpbiBvbmUgZmlyc3QsIHNlcGFyYXRlIHdpdGggY29tbWFzKTogIikuc3RyaXAo
KQogICAgICAgICAgICBleGNlcHQgRU9GRXJyb3I6CiAgICAgICAgICAgICAgICByZXR1cm4KICAgICAgICAgICAgbmFtZXMgPSBbeC5zdHJpcCgpIGZvciB4
IGluIHJhdy5zcGxpdCgiLCIpIGlmIHguc3RyaXAoKV0KICAgICAgICAgICAgaWYgbm90IHRpdGxlIG9yIG5vdCBuYW1lczoKICAgICAgICAgICAgICAgIHBy
aW50KCIgICBuZWVkcyBhIHRpdGxlIGFuZCBhbiBhcnRpc3QsIGxlZnQgaW4gUmV2aWV3IE5vdyIpCiAgICAgICAgICAgICAgICBjb250aW51ZQogICAgICAg
ICAgICBhcnRpc3RzLCBzZWVuID0gW10sIHNldCgpCiAgICAgICAgICAgIGZvciB4IGluIG5hbWVzOgogICAgICAgICAgICAgICAgeCA9IGlkeC5sb29rdXAo
eCkKICAgICAgICAgICAgICAgIGlmIHgubG93ZXIoKSBub3QgaW4gc2VlbjoKICAgICAgICAgICAgICAgICAgICBzZWVuLmFkZCh4Lmxvd2VyKCkpCiAgICAg
ICAgICAgICAgICAgICAgYXJ0aXN0cy5hcHBlbmQoeCkKICAgICAgICAgICAgZGF0YSA9ICh0aXRsZSwgYXJ0aXN0cykKICAgICAgICBlbHNlOgogICAgICAg
ICAgICBkYXRhID0gb3B0aW9uc1thbnNdCiAgICAgICAgaWYgbm90IGRhdGE6CiAgICAgICAgICAgIHByaW50KCIgICBjYW4ndCB1c2UgdGhhdCBvcHRpb24s
IGxlZnQgaW4gUmV2aWV3IE5vdyIpCiAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgZmluaXNoKHBhdGgsIGRhdGFbMF0sIGRhdGFbMV0sIGV4dCwga25v
d24sIHNjYW4pCgoKZGVmIGNoZWNrX2ZpbGVzKCk6CiAgICBwcm9ibGVtcyA9IHRvdGFsID0gMAogICAgZm9yIGZvbGRlciBpbiAoTVVTSUMsIFJFVklFV19O
T1csIFJFVklFVyk6CiAgICAgICAgaWYgbm90IG9zLnBhdGguaXNkaXIoZm9sZGVyKToKICAgICAgICAgICAgY29udGludWUKICAgICAgICBmb3IgZiBpbiBz
b3J0ZWQob3MubGlzdGRpcihmb2xkZXIpKToKICAgICAgICAgICAgaWYgbm90IGYubG93ZXIoKS5lbmRzd2l0aChFWFRTKToKICAgICAgICAgICAgICAgIGNv
bnRpbnVlCiAgICAgICAgICAgIHRvdGFsICs9IDEKICAgICAgICAgICAgcCA9IG9zLnBhdGguam9pbihmb2xkZXIsIGYpCiAgICAgICAgICAgIHRyeToKICAg
ICAgICAgICAgICAgIHJhdyA9IG11dGFnZW4uRmlsZShwKQogICAgICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICAgICAgcmF3ID0gTm9u
ZQogICAgICAgICAgICBpZiByYXcgaXMgTm9uZToKICAgICAgICAgICAgICAgIHByaW50KGYiQlJPS0VOICAgICAge2Z9ICAgKGNhbid0IGJlIHJlYWQgYXMg
YXVkaW8pIikKICAgICAgICAgICAgICAgIHByb2JsZW1zICs9IDEKICAgICAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgICAgIHdoeSA9IHR5cGVfcHJv
YmxlbShyYXcsIHApCiAgICAgICAgICAgIGlmIHdoeToKICAgICAgICAgICAgICAgIHByaW50KGYiV1JPTkcgVFlQRSAge2Z9ICAgKHt3aHl9KSIpCiAgICAg
ICAgICAgICAgICBwcm9ibGVtcyArPSAxCiAgICAgICAgICAgIGVsaWYgcmF3LmluZm8ubGVuZ3RoIDwgMToKICAgICAgICAgICAgICAgIHByaW50KGYiRU1Q
VFkgICAgICAge2Z9ICAgKG5vIGF1ZGlvIGluc2lkZSkiKQogICAgICAgICAgICAgICAgcHJvYmxlbXMgKz0gMQogICAgcHJpbnQoZiJcbkNoZWNrZWQge3Rv
dGFsfSBmaWxlKHMpOiAiICsgKCJhbGwgbG9vayBmaW5lLiIgaWYgbm90IHByb2JsZW1zIGVsc2UgZiJ7cHJvYmxlbXN9IHdpdGggcHJvYmxlbXMuIikpCgoK
ZGVmIG1haW4oKToKICAgIGlmIENIRUNLX09OTFk6CiAgICAgICAgY2hlY2tfZmlsZXMoKQogICAgICAgIHJldHVybgogICAgcHJpbnQoIlJlYWRpbmcgeW91
ciBtdXNpYyBsaWJyYXJ5ICh0aGUgZmlyc3QgdGltZSBjYW4gdGFrZSBhIG1pbnV0ZSkuLi4iKQogICAgY291bnRzID0gc2Nhbl9saWJyYXJ5KCkKICAgIGlk
eCA9IEFydGlzdEluZGV4KGNvdW50cykKICAgIGtub3duID0gbG9hZF9rbm93bihjb3VudHMpCiAgICBzY2FuID0gW10KCiAgICBpZiBub3QgQVNLX09OTFk6
CiAgICAgICAgYmF0Y2goa25vd24sIGlkeCwgc2NhbikKICAgIGlmIEdPIG9yIEFTS19PTkxZOgogICAgICAgIGFza19yZXZpZXcoa25vd24sIGlkeCwgc2Nh
bikKCiAgICBpZiBpZHgubWF0Y2hlczoKICAgICAgICBwcmludCgiXG5BcnRpc3Qgc3BlbGxpbmdzIG1hdGNoZWQgdG8geW91ciBsaWJyYXJ5OiIpCiAgICAg
ICAgZm9yIGEsIGIgaW4gc29ydGVkKGlkeC5tYXRjaGVzLml0ZW1zKCkpOgogICAgICAgICAgICBwcmludChmIiAgIHthfSAgLT4gIHtifSIpCiAgICBpZiAo
R08gb3IgQVNLX09OTFkpIGFuZCBzY2FuOgogICAgICAgIHJ1bl9zY2FuKHNjYW4pCgoKaWYgX19uYW1lX18gPT0gIl9fbWFpbl9fIjoKICAgIG1haW4oKQo=
"""

def _serve():
    while True:
        try: SERVER.serve_forever()
        except Exception: log_exc("server loop"); time.sleep(1)

def clean_leftovers():
    """Throw away files that are no longer needed (not the caches): the downloaded update once it is installed, and half-finished downloads."""
    try:
        folder = _upd_folder(); installed = 0
        try: installed = int(CTX.getPackageManager().getPackageInfo(CTX.getPackageName(), 0).lastUpdateTime) / 1000.0
        except Exception: pass
        for f in os.listdir(folder):
            fp = os.path.join(folder, f)
            try:
                old = os.path.getmtime(fp)
                if f.endswith(".part") or old < installed or time.time() - old > 86400: os.remove(fp)
            except Exception: pass
        for base in (HOME, APP_DIR):
            if not os.path.isdir(base): continue
            for f in os.listdir(base):
                fp = os.path.join(base, f)
                if f.endswith((".part", ".tmp")) and os.path.isfile(fp) and time.time() - os.path.getmtime(fp) > 3600:
                    try: os.remove(fp)
                    except Exception: pass
    except Exception: log_exc("clean leftovers")

def start(context, bridge, files_dir, preferred_port=47865):
    """Called by the Android app. Starts the local server (once) and returns 'port|secret'."""
    global CTX, BRIDGE, HOME, TOKEN, SERVER
    CTX, BRIDGE, HOME = context, bridge, str(files_dir)
    if SERVER is not None: return "%d|%s" % (SERVER.server_address[1], TOKEN)
    log("Starting the Re-tag engine")
    threading.excepthook = lambda a: log("ERROR in thread %s\n%s" % (a.thread.name if a.thread else "?", "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))))
    ensure_dirs()
    for fn in (load_cfg, ensure_layout, pl_load, tagc_load, ensure_dirs):
        try: fn()
        except Exception: log_exc("startup step " + fn.__name__)
    threading.Thread(target=clean_leftovers, daemon=True).start()
    threading.Thread(target=trash_purge, daemon=True).start()
    TOKEN = secrets.token_hex(16)
    try: SERVER = ThreadingHTTPServer(("127.0.0.1", preferred_port), H)
    except OSError: SERVER = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=_serve, daemon=True).start()
    log("Ready on port %d" % SERVER.server_address[1])
    return "%d|%s" % (SERVER.server_address[1], TOKEN)
