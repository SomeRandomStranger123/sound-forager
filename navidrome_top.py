# Navidrome Integration - Most-Played Fetcher + Scan Trigger
# SomeRandomStranger123
# 7/25/2026
# Prints the user's most-played tracks from Navidrome, most-played first, so a
# recommendation subagent can lean on real listening history instead of just
# what's sitting in the library folder structure. Also (--scan) triggers a
# Navidrome library scan, so tracks organize_new_music.py just added actually
# show up in the app without waiting for Navidrome's own scan schedule.
#
# Reads NAVIDROME_URL / NAVIDROME_USER from the environment and the password
# from Windows Credential Manager via `keyring` (service "navidrome", keyed by
# NAVIDROME_USER) - never hardcode credentials, and never put the password in
# a plaintext env var. Run set_navidrome_credentials.py once to set all three.
# Fails loudly (non-zero exit, clear message) on any auth or connection
# problem rather than printing an empty list, since a silent empty result
# would make a downstream recommendation agent quietly do nothing without
# anyone noticing.
#
# `setx` (what set_navidrome_credentials.py uses) writes to the user's
# registry hive, but an already-running process never picks that up - only
# new processes do, and even then some long-lived host/shell processes don't
# get recreated by what looks like a "restart". So NAVIDROME_URL/NAVIDROME_USER
# are read from the process environment first and, if absent there, straight
# from HKCU\Environment (via config._registry_env, shared with config.py's
# own MUSIC_* lookups) - this keeps working across stale-process situations
# instead of requiring an actual new process every time.
#
#     python navidrome_top.py --limit 30
#     python navidrome_top.py --scan               quick scan
#     python navidrome_top.py --scan --full-scan    force a full rescan

# Import necessary modules
import hashlib
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

import keyring

import config
from config import _registry_env

# Reconfigure stdout to UTF-8 so odd artist/title names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SERVICE_NAME = "navidrome"     # Service name keyring stores the password under.
SUBSONIC_CLIENT = "music-pipeline"  # `c` param identifying this client to the Subsonic API.
SUBSONIC_VERSION = "1.16.1"         # `v` param - Subsonic API version this client speaks.


# Get a required env var, falling back to the registry (via config._registry_env), or exit with an error.
def _env(name):
    value = os.environ.get(name) or _registry_env(name)
    if not value:
        print(f"ERROR: {name} is not set. Run set_navidrome_credentials.py first.", file=sys.stderr)
        sys.exit(1)
    return value


# Look up the stored password in Windows Credential Manager, or exit with an error.
def _password(username):
    password = keyring.get_password(SERVICE_NAME, username)
    if not password:
        print(f"ERROR: No Navidrome password found in Windows Credential Manager for "
              f"user {username!r}. Run set_navidrome_credentials.py first.", file=sys.stderr)
        sys.exit(1)
    return password


# POSTs to Navidrome's native auth endpoint and returns the token to use
# for subsequent /api/* calls. Raises on any failure - never returns a
# fake/empty token.
def login(base_url, username, password):
    # Build the login request with the username/password as a JSON body.
    url = base_url.rstrip("/") + "/auth/login"
    body = json.dumps({"username": username, "password": password}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        # Send the login request and parse the JSON response.
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Navidrome login failed: HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach Navidrome at {base_url}: {e.reason}") from e

    # Pull the auth token out of the response, or fail loudly if it's missing.
    token = data.get("token")
    if not token:
        raise RuntimeError(f"Navidrome login response had no token: {data}")
    return token


# Subsonic API's token auth: token = md5(password + salt), sent alongside a fresh
# salt on every call instead of the plaintext password - the scheme the Subsonic
# API spec requires (see http://www.subsonic.org/pages/api.jsp).
def _subsonic_token(password, salt):
    return hashlib.md5((password + salt).encode("utf-8")).hexdigest()


# Triggers a Navidrome library scan via the Subsonic-compatible API - the native
# /api/* API used above (login, fetch_top_songs) has no scan endpoint of its own,
# only the older Subsonic layer does, which is why this needs its own auth scheme
# instead of reusing the bearer token from login(). Quick scan by default; pass
# full_scan=True for Navidrome's own extension that forces a full rescan instead.
# Raises RuntimeError on any failure - never fails silently, since a scan that
# silently didn't happen would leave newly-organized tracks invisibly missing
# from Navidrome with no clue why.
def trigger_scan(base_url, username, password, full_scan=False):
    # Generate a fresh salt and build this request's Subsonic auth params (single-letter keys
    # are the Subsonic API spec's own naming, not this project's).
    salt = secrets.token_hex(6)
    params = {
        "u": username,                            # username
        "t": _subsonic_token(password, salt),     # token = md5(password + salt)
        "s": salt,                                # the salt used to build the token above
        "v": SUBSONIC_VERSION,                    # Subsonic API version this client speaks
        "c": SUBSONIC_CLIENT,                     # client name identifying this tool to Navidrome
        "f": "json",                              # response format
    }
    if full_scan:
        params["fullScan"] = "true"
    url = base_url.rstrip("/") + "/rest/startScan?" + urllib.parse.urlencode(params)
    try:
        # Send the scan request and parse the JSON response.
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Navidrome scan request failed: HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach Navidrome at {base_url}: {e.reason}") from e

    # Subsonic responses wrap everything in "subsonic-response" - check its status
    # explicitly rather than assuming HTTP 200 means the scan actually started.
    payload = (data or {}).get("subsonic-response", {})
    if payload.get("status") != "ok":
        error = payload.get("error", {})
        raise RuntimeError(f"Navidrome scan rejected: {error.get('message', payload)}")


# Pulls the `limit` highest-playCount songs from Navidrome's native API
# (not the generic Subsonic API, which doesn't expose per-song play
# counts). Raises on any failure - never returns an empty list silently.
def fetch_top_songs(base_url, token, limit):
    # Build the query string to sort by play count, descending.
    query = urllib.parse.urlencode({
        "_sort": "playCount",
        "_order": "DESC",
        "_start": 0,
        "_end": limit,
    })
    url = base_url.rstrip("/") + f"/api/song?{query}"
    req = urllib.request.Request(url, headers={"x-nd-authorization": f"Bearer {token}"})
    try:
        # Send the authenticated request and parse the JSON response.
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Navidrome song query failed: HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach Navidrome at {base_url}: {e.reason}") from e

    # Check the response is actually the list we expect before returning it.
    if not isinstance(data, list):
        raise RuntimeError(f"Unexpected response shape from /api/song: {data!r}")
    return data


# Persistent on-disk cache of the last fetch_top_songs() result (config.TOP_SONGS_CACHE_PATH) -
# backs webapp.py's /stats page, which only ever reads this cache, never calls Navidrome live on
# a page load (the real API call takes ~10s). Populated only by the page's manual Refresh button.
# Shape: {"fetched_at": iso_timestamp_or_None, "tracks": [...]}. A missing/corrupt file just reads
# back as "never fetched yet", same "never crash the whole app over a bad cache file" contract
# music_age.py's own cache uses.
def load_cached_top_songs():
    empty = {"fetched_at": None, "tracks": []}
    if not os.path.exists(config.TOP_SONGS_CACHE_PATH):
        return empty
    try:
        with open(config.TOP_SONGS_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return empty
    # Shape check: the file might have ended up as a JSON array, or "tracks" as something other
    # than a list, instead of the expected dict - fall back to the empty default rather than
    # letting webapp.py's /stats page (which sorts/sums straight off playCount) blow up on it.
    if not isinstance(data, dict) or not isinstance(data.get("tracks", []), list):
        return empty
    # Drop any track entry that isn't a dict, or whose playCount isn't a plain number - same
    # "skip the bad entry, don't crash the page" contract as the shape check just above.
    tracks = [t for t in data.get("tracks", []) if isinstance(t, dict) and isinstance(t.get("playCount", 0), (int, float))]
    return {"fetched_at": data.get("fetched_at"), "tracks": tracks}


# Overwrite the top-songs cache with a fresh fetch result, timestamped now. Atomic temp-file +
# rename, same convention music_age.py's _save_cache uses.
def save_top_songs_cache(tracks):
    os.makedirs(os.path.dirname(config.TOP_SONGS_CACHE_PATH) or ".", exist_ok=True)
    payload = {"fetched_at": datetime.now().isoformat(timespec="seconds"), "tracks": tracks}
    tmp_path = config.TOP_SONGS_CACHE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp_path, config.TOP_SONGS_CACHE_PATH)
    return payload


# Format one song dict as a single "Artist - Title (playCount)" line.
def format_song_line(song):
    artist = song.get("artist") or "Unknown"
    title = song.get("title") or "Unknown"
    play_count = song.get("playCount", 0)
    return f"{artist} - {title} ({play_count})"


# Log in, fetch the top songs, and print them - or exit loudly on any failure.
# If `scan` is set, trigger a library scan instead and skip the top-songs fetch
# entirely - the two are separate one-shot actions, never both in one call.
def main(limit, scan=False, full_scan=False):
    # Read the required credentials before making any network calls.
    base_url = _env("NAVIDROME_URL")
    username = _env("NAVIDROME_USER")
    password = _password(username)

    if scan:
        try:
            trigger_scan(base_url, username, password, full_scan=full_scan)
        except RuntimeError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"Navidrome {'full' if full_scan else 'quick'} scan triggered.")
        return

    try:
        # Log in and pull the top songs.
        token = login(base_url, username, password)
        songs = fetch_top_songs(base_url, token, limit)
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    # Fail loudly rather than silently printing nothing if there's no history.
    if not songs:
        print("ERROR: Navidrome returned zero songs - check that play tracking is enabled "
              "and the library has listening history.", file=sys.stderr)
        sys.exit(1)

    # Print one formatted line per song.
    for song in songs:
        print(format_song_line(song))


# Run a handful of quick checks on the pure formatting/auth logic.
def _selftest():
    assert format_song_line({"artist": "Drake", "title": "Hotline Bling", "playCount": 42}) == "Drake - Hotline Bling (42)"
    assert format_song_line({"artist": "", "title": "", "playCount": 0}) == "Unknown - Unknown (0)"
    # Worked example straight from the Subsonic API spec's own token-auth docs.
    assert _subsonic_token("sesame", "c19b2d") == "26719a1196d2a940705a59634eb18eab"

    # Top-songs cache round-trip, against a scratch file so this never touches the real
    # config.TOP_SONGS_CACHE_PATH.
    import tempfile
    real_cache_path = config.TOP_SONGS_CACHE_PATH
    with tempfile.TemporaryDirectory() as tmp:
        config.TOP_SONGS_CACHE_PATH = os.path.join(tmp, "top_songs_cache.json")
        assert load_cached_top_songs() == {"fetched_at": None, "tracks": []}  # nothing cached yet
        saved = save_top_songs_cache([{"artist": "Drake", "title": "Hotline Bling", "playCount": 42}])
        assert saved["fetched_at"] is not None
        loaded = load_cached_top_songs()
        assert loaded["tracks"] == [{"artist": "Drake", "title": "Hotline Bling", "playCount": 42}]
        assert loaded["fetched_at"] == saved["fetched_at"]
    config.TOP_SONGS_CACHE_PATH = real_cache_path

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test, a scan trigger, or the real fetch.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--scan", action="store_true",
                         help="trigger a Navidrome library scan instead of printing top songs")
    parser.add_argument("--full-scan", action="store_true",
                         help="with --scan, force a full rescan instead of a quick one")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        main(args.limit, args.scan, args.full_scan)
