# Navidrome Most-Played Fetcher
# SomeRandomStranger123
# 7/25/2026
# Prints the user's most-played tracks from Navidrome, most-played first, so a
# recommendation subagent can lean on real listening history instead of just
# what's sitting in the library folder structure.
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

# Import necessary modules
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

import keyring

from config import _registry_env

# Reconfigure stdout to UTF-8 so odd artist/title names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SERVICE_NAME = "navidrome"  # Service name keyring stores the password under.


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


# Format one song dict as a single "Artist - Title (playCount)" line.
def format_song_line(song):
    artist = song.get("artist") or "Unknown"
    title = song.get("title") or "Unknown"
    play_count = song.get("playCount", 0)
    return f"{artist} - {title} ({play_count})"


# Log in, fetch the top songs, and print them - or exit loudly on any failure.
def main(limit):
    # Read the required credentials before making any network calls.
    base_url = _env("NAVIDROME_URL")
    username = _env("NAVIDROME_USER")
    password = _password(username)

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


# Run a handful of quick checks on the pure formatting logic.
def _selftest():
    assert format_song_line({"artist": "Drake", "title": "Hotline Bling", "playCount": 42}) == "Drake - Hotline Bling (42)"
    assert format_song_line({"artist": "", "title": "", "playCount": 0}) == "Unknown - Unknown (0)"
    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real fetch.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        main(args.limit)
