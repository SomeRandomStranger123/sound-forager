# Sandbox Bootstrap - Isolated Launcher for the Client-Preview Clone
# SomeRandomStranger123
# 7/31/2026
# Launches the real webapp.py, but first redirects every file path it would
# touch into a disposable folder under this clone (via MUSIC_ROOT) and confines
# every network/filesystem side effect there instead of letting it reach the
# real D:\Music library or a live Navidrome server: shutil.move is left real
# (safe now that MUSIC_ROOT already confines every call site's src/dest under
# _sandbox_data) so file moves actually happen, and urllib.request.urlopen is
# replaced with a small stateful fake Navidrome backend (see _stub_urlopen)
# backed by a local JSON file, never a real network call. webapp.py itself is
# never edited - this is the only new file, so the clone stays otherwise
# identical to the source for the template-restyle diff to stay clean.
#
#     python sandbox_bootstrap.py
#     python sandbox_bootstrap.py --port 5051

# Import necessary modules
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
import uuid

# Point MUSIC_ROOT (and everything config.py derives from it) at a disposable
# folder under this clone, BEFORE any project module (which reads it at
# import time) gets imported. Must happen first, ahead of every other import
# below and ahead of runpy loading webapp.py.
_SANDBOX_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_sandbox_data")
os.environ["MUSIC_ROOT"] = _SANDBOX_ROOT

# config.py resolves LIBRARY_DIR/TRASH_DIR/INCOMING_DIR (and the log/db/cache paths) each
# independently via _env(name, default) = os.environ.get(name) or registry-lookup or default -
# so a per-path override sitting in HKCU\Environment (MUSIC_LIBRARY_DIR etc - a real, documented
# feature, see config.py's own module docstring) would silently win over MUSIC_ROOT above and
# point that one path at the real library. Nothing sets one today, but "safe because nobody
# happens to have that registry key" isn't a real guarantee - pin every one of them explicitly
# so the sandbox can't be defeated by a registry value this file never even sees. Must match
# config.py's own default-path formulas exactly, and must run before config.py (or anything that
# imports it) does.
for _name, _rel in (
    ("MUSIC_LIBRARY_DIR", "OrganizedMusic"), ("MUSIC_INCOMING_DIR", "Incoming"), ("MUSIC_TRASH_DIR", "Trash"),
    ("MUSIC_LOG_PATH", "discovery_log.csv"), ("MUSIC_AGENT_LOG_PATH", "agent_usage.csv"),
    ("MUSIC_AGENT_DB_PATH", "agent_usage.db"), ("MUSIC_DASHBOARD_PATH", "dashboard.html"),
    ("MUSIC_BLACKLIST_PATH", "blacklist.csv"), ("MUSIC_AGE_CACHE_PATH", "age_cache.json"),
    ("MUSIC_SIZE_LOG_PATH", "size_history.csv"), ("MUSIC_QUALITY_CACHE_PATH", "quality_cache.json"),
    ("MUSIC_TOP_SONGS_CACHE_PATH", "top_songs_cache.json"),
    ("MUSIC_INTEGRITY_CACHE_PATH", "integrity_cache.json"), ("MUSIC_DUPLICATE_CACHE_PATH", "duplicate_cache.json"),
):
    os.environ[_name] = os.path.join(_SANDBOX_ROOT, _rel)

import runpy  # noqa: E402 (import order matters - see comment above)


# Fake urllib response - just enough to satisfy `with urlopen(...) as resp: resp.read()`.
class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


# Fixed-name JSON file backing the fake Navidrome server's state (playlists + a seeded song
# pool) - fixed filename only, never derived from a request param, so there's no path-traversal
# surface here. Lives under MUSIC_ROOT (already redirected to _sandbox_data above), same as
# every other sandbox data file.
_STATE_PATH = os.path.join(os.environ["MUSIC_ROOT"], "fake_navidrome_state.json")

# Guards every read/modify/write of the state file - webapp.py runs Flask with threaded=True,
# so two overlapping requests (e.g. two playlist creates) could otherwise race and clobber each
# other's write. Same plain-lock convention music_log.py's own _lock uses for its CSV writes.
_STATE_LOCK = threading.Lock()


# Load the fake Navidrome state, or an empty-but-valid shape if nothing's been seeded yet (or
# if the file is missing/corrupt - e.g. a process killed mid-write before the atomic-replace fix
# below existed - so a bad file self-heals to empty instead of 500ing every playlist page forever).
# Caller is expected to hold _STATE_LOCK.
def _load_state():
    if not os.path.exists(_STATE_PATH):
        return {"playlists": [], "songs": []}
    try:
        with open(_STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except (ValueError, OSError):
        # ValueError covers json.JSONDecodeError AND UnicodeDecodeError (a truncated multi-byte
        # UTF-8 sequence from a mid-write crash raises the latter, not the former).
        return {"playlists": [], "songs": []}
    if not isinstance(state, dict):
        return {"playlists": [], "songs": []}  # valid JSON, wrong shape (e.g. `[]`/`null`)
    state.setdefault("playlists", [])
    state.setdefault("songs", [])
    return state


# Persist the fake Navidrome state. Caller is expected to hold _STATE_LOCK. Writes to a temp
# file then os.replace()s it into place, so a mid-write crash/kill can never leave a truncated,
# unparseable state file behind (os.replace is atomic on the same volume).
def _save_state(state):
    tmp_path = _STATE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp_path, _STATE_PATH)


# Stand in for urllib.request.urlopen so no call site can ever reach a real
# Navidrome server, regardless of what credentials keyring/registry has -
# inspects the request URL and returns whatever minimal Subsonic/native-API
# shape that call site's parsing code needs. Covers every real urlopen() call
# site in navidrome_top.py (login, trigger_scan, fetch_top_songs) and
# navidrome_playlist.py (_subsonic_call - shared by search3/getGenres/
# getRandomSongs/getPlaylists/deletePlaylist - and createPlaylist). Every branch answers purely
# from local state (or a canned value) - NEVER falls back to a real urlopen, even for an
# unrecognized URL, since that would reopen the exact network escape this sandbox exists to close.
def _stub_urlopen(url_or_request, *args, **kwargs):
    url = getattr(url_or_request, "full_url", url_or_request)
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)  # every Subsonic call here is a GET with params in the query string

    if "/auth/login" in url:
        payload = {"token": "sandbox-fake-token"}  # login() raises if "token" is missing
    elif "/api/song" in url:
        payload = [{"artist": "Sandbox Artist", "title": "Sandbox Song", "playCount": 3}]  # fetch_top_songs wants a bare list
    elif "/rest/search3" in url:
        query = (params.get("query", [""])[0]).strip().lower()
        try:
            count = int(params.get("songCount", ["20"])[0])
        except ValueError:
            count = 20
        with _STATE_LOCK:
            songs = _load_state()["songs"]
        # Substring match on artist/title (case-insensitive) - a blank query matches everything,
        # same as how a broad Subsonic search behaves.
        matches = [
            s for s in songs
            if not query or query in s.get("title", "").lower() or query in s.get("artist", "").lower()
        ]
        payload = {"subsonic-response": {"status": "ok", "searchResult3": {"song": matches[:count]}}}
    elif "/rest/getRandomSongs" in url:
        try:
            size = int(params.get("size", ["20"])[0])
        except ValueError:
            size = 20
        genre = (params.get("genre", [None])[0])
        with _STATE_LOCK:
            songs = _load_state()["songs"]
        # Narrow to the requested genre if one was given, then draw a random sample capped at the pool size.
        pool = [s for s in songs if not genre or s.get("genre") == genre]
        payload = {"subsonic-response": {"status": "ok", "randomSongs": {"song": random.sample(pool, min(size, len(pool)))}}}
    elif "/rest/getGenres" in url:
        with _STATE_LOCK:
            songs = _load_state()["songs"]
        # Tally how many songs fall under each genre.
        counts = {}
        for s in songs:
            g = s.get("genre")
            if g:
                counts[g] = counts.get(g, 0) + 1
        payload = {"subsonic-response": {"status": "ok", "genres": {"genre": [
            {"value": g, "songCount": n} for g, n in sorted(counts.items())
        ]}}}
    elif "/rest/getPlaylists" in url:
        with _STATE_LOCK:
            playlists = _load_state()["playlists"]
        # Summarize each playlist down to id/name/song count only.
        payload = {"subsonic-response": {"status": "ok", "playlists": {"playlist": [
            {"id": p["id"], "name": p["name"], "songCount": len(p["songIds"])} for p in playlists
        ]}}}
    elif "/rest/createPlaylist" in url:
        name = (params.get("name", [""])[0]).strip()
        song_ids = params.get("songId", [])
        # Real callers (create_playlist_from_ids) already refuse to call this with an empty
        # song_ids list - guard here too so a stray/param-less hit (e.g. this file's own
        # --selftest) can't seed a junk empty playlist into the demo state.
        if name and song_ids:
            with _STATE_LOCK:
                state = _load_state()
                state["playlists"].append({"id": f"pl-{uuid.uuid4().hex[:8]}", "name": name, "songIds": song_ids})
                _save_state(state)
        payload = {"subsonic-response": {"status": "ok"}}
    elif "/rest/deletePlaylist" in url:
        playlist_id = (params.get("id", [""])[0])
        # No-op if no id was given - same missing-param guard style as createPlaylist above.
        if playlist_id:
            with _STATE_LOCK:
                state = _load_state()
                state["playlists"] = [p for p in state["playlists"] if p["id"] != playlist_id]
                _save_state(state)
        payload = {"subsonic-response": {"status": "ok"}}
    else:
        # Covers startScan - only checks payload["status"] == "ok" and otherwise ignores the body.
        payload = {"subsonic-response": {"status": "ok"}}
    return _FakeResponse(payload)


urllib.request.urlopen = _stub_urlopen


# Stand in for shutil.move - logs every call (defense-in-depth visibility layer) and then
# actually performs it. Real call sites (fetch_recommendations.py, organize_new_music.py,
# remove_music.py, undo_batch.py) are all confined to LIBRARY_DIR/TRASH_DIR/INCOMING_DIR/a
# temp dir by construction - EXCEPT organize_new_music.py builds its destination from
# ID3-tag-derived artist/album strings whose sanitize() strips path separators but not literal
# ".." components, so a crafted tag could in principle walk the destination above LIBRARY_DIR.
# Rather than trust every call site's sanitization forever, enforce the invariant here instead
# of just documenting it: refuse to move anything whose destination doesn't resolve inside
# MUSIC_ROOT (the one thing every legitimate call site's dest always satisfies). fetch_
# recommendations.py's src is its own tempfile, not under MUSIC_ROOT, so only dest is checked.
_RealMove = shutil.move


def _stub_move(src, dest, *args, **kwargs):
    # Resolve both paths to their real, symlink-free form before comparing.
    real_dest = os.path.realpath(dest)
    real_root = os.path.realpath(_SANDBOX_ROOT)
    # Check whether the resolved destination actually falls inside the sandbox root.
    try:
        inside = os.path.commonpath([real_dest, real_root]) == real_root
    except ValueError:
        inside = False  # different drive/UNC root - commonpath can't compare, so definitely not inside
    if not inside:
        raise RuntimeError(f"[sandbox] shutil.move blocked - destination escapes sandbox: {dest!r}")
    print(f"[sandbox] shutil.move: {src!r} -> {dest!r}")
    return _RealMove(src, dest, *args, **kwargs)


shutil.move = _stub_move


# Block every way this codebase spawns a real OS process (setx, the `claude` CLI, yt-dlp, ...) -
# none of those subprocesses would inherit the urlopen/shutil.move patches above, so letting any
# of them actually spawn would be a full sandbox escape (confirmed live: it would setx the real
# HKCU\Environment\MUSIC_ROOT, or `cd` into the real C:\code\Music and hit the real Navidrome
# server via the real keyring creds). This is a demo-only preview clone that just renders pages -
# nothing it *legitimately* needs to spawn is one of those three commands.
#
# Only subprocess.Popen is patched (not subprocess.run/check_output/etc individually) - in
# CPython, run()/check_output()/call() all construct their process via a bare `Popen(...)` call
# resolved dynamically from the subprocess module's own globals, so overwriting subprocess.Popen
# transparently covers all of them. An unconditional block on every subprocess call was tried
# first and broke startup: `import keyring` pulls in jaraco.context -> platform.win32_ver(), which
# shells out to `ver` via subprocess.check_output() purely to detect the OS version - nothing to
# do with this app's own commands. So the guard below is command-aware: it only blocks the three
# commands this codebase itself actually invokes (config.py's setx, webapp.py's `claude` CLI spawn,
# fetch_recommendations.py's yt-dlp calls - all via plain `subprocess.xxx(...)` attribute access,
# confirmed by a full-tree grep, no `from subprocess import ...` anywhere that would bypass this)
# and lets everything else (like `ver`) through to the real Popen.
_RealPopen = subprocess.Popen
_BLOCKED_COMMANDS = {"setx", "claude", "claude.cmd", "claude.exe", "yt-dlp", "yt-dlp.exe"}


def _guarded_popen(args, *popen_args, **kwargs):
    # Pull the actual command name (basename, lowercased) out of argv[0] to check against the blocklist.
    cmd = args[0] if isinstance(args, (list, tuple)) else args
    cmd_name = os.path.basename(str(cmd)).lower()
    if cmd_name in _BLOCKED_COMMANDS:
        raise RuntimeError(f"[sandbox] subprocess execution blocked (this is a preview clone): {args!r}")
    return _RealPopen(args, *popen_args, **kwargs)


subprocess.Popen = _guarded_popen


# The three Settings-page "Save" buttons (Music Root, Min Artist Year, Cost Budget) all end up
# calling config._setx(), which the guard above correctly blocks - but as a bare RuntimeError
# propagating out of a route handler, that's an ugly Flask 500 on every click, not a working demo
# button. Patch config._setx itself to a silent no-op instead, so Save "succeeds" (redirects back
# to Settings normally) without ever touching the real registry either way - belt-and-suspenders
# with the Popen guard, which still stands as the backstop if anything else ever calls setx
# directly. Must import config (and therefore run this patch) BEFORE webapp.py loads: set_music_
# root.py and set_navidrome_credentials.py both do `from config import _setx`, which binds a
# direct reference at import time rather than looking it up dynamically - patching config._setx
# any later would silently miss both of them.
import config as _config  # noqa: E402 (see comment above - import order matters here too)


def _stub_setx(name, value):
    print(f"[sandbox] config._setx: would persist {name}={value!r} to the real registry - no-op")


_config._setx = _stub_setx


# Run a handful of quick checks on the pure stub-dispatch logic (no Flask, no real network/disk
# touched) - same --selftest convention the rest of this project's scripts already use.
def _selftest():
    import urllib.request as _ur

    login_resp = _ur.urlopen("https://nd.example.com/auth/login")
    assert json.loads(login_resp.read())["token"]  # login() raises if this key is missing/falsy

    songs_resp = _ur.urlopen("https://nd.example.com/api/song?_sort=playCount")
    songs = json.loads(songs_resp.read())
    assert isinstance(songs, list) and songs[0]["title"]  # fetch_top_songs requires a bare list

    for endpoint in ("search3", "getRandomSongs", "getGenres", "getPlaylists", "createPlaylist", "deletePlaylist", "startScan"):
        # Deliberately no name/songId/id params - exercises each dispatch branch without
        # mutating the real seeded state (createPlaylist/deletePlaylist both no-op on a
        # missing name/songId/id, see _stub_urlopen).
        resp = _ur.urlopen(f"https://nd.example.com/rest/{endpoint}?u=x")
        assert json.loads(resp.read())["subsonic-response"]["status"] == "ok"

    # Stateful round-trip check: create a playlist with real params, confirm it shows up in
    # getPlaylists, then delete it again - net-zero effect on the real seeded state file.
    create_resp = _ur.urlopen(
        "https://nd.example.com/rest/createPlaylist?name=Selftest+Playlist&songId=s1&songId=s2"
    )
    assert json.loads(create_resp.read())["subsonic-response"]["status"] == "ok"
    playlists = json.loads(_ur.urlopen("https://nd.example.com/rest/getPlaylists").read())[
        "subsonic-response"]["playlists"]["playlist"]
    match = next(p for p in playlists if p["name"] == "Selftest Playlist")
    assert match["songCount"] == 2
    _ur.urlopen(f"https://nd.example.com/rest/deletePlaylist?id={match['id']}")
    playlists_after = json.loads(_ur.urlopen("https://nd.example.com/rest/getPlaylists").read())[
        "subsonic-response"]["playlists"]["playlist"]
    assert all(p["id"] != match["id"] for p in playlists_after)  # cleaned back up, state left as found

    # shutil.move must now actually move a real file, but only within the sandbox root - the
    # guard added to _stub_move rejects any destination outside _SANDBOX_ROOT, so the scratch dir
    # for this check has to live under it too (a plain tempfile.TemporaryDirectory() lives under
    # the OS temp root instead and would now correctly get blocked - see the "outside" check below).
    import shutil as _shutil
    scratch = os.path.join(_SANDBOX_ROOT, "_selftest_scratch")
    _shutil.rmtree(scratch, ignore_errors=True)
    try:
        src = os.path.join(scratch, "src.mp3")
        dest = os.path.join(scratch, "sub", "dest.mp3")
        os.makedirs(os.path.dirname(dest))
        with open(src, "w") as f:
            f.write("fake mp3 bytes")
        result = shutil.move(src, dest)
        assert result == dest
        assert os.path.exists(dest) and not os.path.exists(src)  # actually relocated, not a no-op
    finally:
        _shutil.rmtree(scratch, ignore_errors=True)

    # The guard must actually reject an out-of-sandbox destination, not just allow in-sandbox ones.
    import tempfile
    with tempfile.TemporaryDirectory() as outside:
        outside_src = os.path.join(outside, "src.mp3")
        outside_dest = os.path.join(outside, "dest.mp3")
        with open(outside_src, "w") as f:
            f.write("fake mp3 bytes")
        try:
            shutil.move(outside_src, outside_dest)
            raise AssertionError("shutil.move did not block an out-of-sandbox destination")
        except RuntimeError:
            pass  # expected - the guard blocked it

    # Deliberately harmless argv for each blocked command - the guard matches on args[0] alone
    # (see _guarded_popen), so these never need real flags. Using the real destructive args here
    # would mean this self-test *performs the escape it's checking for* the moment the guard
    # itself regresses, instead of just failing loudly.
    import subprocess as _sp
    for blocked_cmd in (
        ["setx"],
        ["claude"],
        ["yt-dlp"],
    ):
        for caller in (_sp.run, _sp.Popen):
            try:
                caller(blocked_cmd, capture_output=True) if caller is _sp.run else caller(blocked_cmd).wait()
                raise AssertionError(f"{caller} did not block {blocked_cmd!r}")
            except RuntimeError:
                pass  # expected - the guard blocked it

    # Regression check: a benign command (not on the blocklist) must still actually run - this is
    # exactly the bug an unconditional subprocess block caused (broke `import keyring` at startup
    # via platform.win32_ver()'s internal `ver` call).
    result = _sp.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
    assert result.stdout.strip() == "ok"  # real subprocess actually executed

    # config._setx() (what the Settings-page Save buttons actually call) must be a silent no-op,
    # not raise - it used to bottom out in the blocked-setx RuntimeError above, which is correct
    # for defense-in-depth but meant clicking Save crashed with a bare Flask 500 instead of the
    # demo just... working. Same idea as the shutil.move real-move check: verify the patch was
    # actually applied, not just that it looks right on paper.
    _config._setx("SANDBOX_SELFTEST_VAR", "should never be persisted")  # must not raise

    print("All self-tests passed.")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        # Launch the real app now that both patches are installed and MUSIC_ROOT is redirected.
        # Resolve webapp.py next to this script, not against the CWD - a different launch cwd
        # would otherwise risk loading an unrelated webapp.py off the path instead.
        webapp_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp.py")
        runpy.run_path(webapp_path, run_name="__main__")
