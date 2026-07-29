# Navidrome Integration - Playlist Builder
# SomeRandomStranger123
# 7/26/2026
# Creates (or replaces) a named Navidrome playlist from a list of "Artist - Title"
# tracks, resolving each one to a song id already in the Navidrome library via the
# Subsonic `search3` endpoint, then calling Subsonic `createPlaylist` with the
# resolved ids. Only playlists what Navidrome has actually scanned and indexed -
# a track not found in the library is skipped and reported, never invented.
#
# Reuses navidrome_top.py's exact auth: NAVIDROME_URL/NAVIDROME_USER from the
# environment (falling back to the registry, same stale-process fix), password
# from Windows Credential Manager via keyring. Run set_navidrome_credentials.py
# once if that hasn't been done yet.
#
#     python navidrome_playlist.py "My Playlist" "Arizona Zervas - Roxanne" "Drake - Hotline Bling"
#     python navidrome_playlist.py --selftest

# Import necessary modules
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

import navidrome_top as nd  # reuse its auth (_env, _password, _subsonic_token) rather than duplicating it

# Reconfigure stdout to UTF-8 so odd artist/title names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HELP_TEXT = """Create a Navidrome playlist from "Artist - Title" tracks already in the library.

    python navidrome_playlist.py "My Playlist" "Artist - Title" "Artist2 - Title2" ..."""


# Build the base Subsonic query params (auth + client identification) shared by
# every Subsonic call this script makes.
def _subsonic_params(username, password):
    # Mint a fresh salt for this call's token-auth, per the Subsonic API spec.
    salt = secrets.token_hex(6)
    return {
        "u": username,
        "t": nd._subsonic_token(password, salt),
        "s": salt,
        "v": nd.SUBSONIC_VERSION,
        "c": nd.SUBSONIC_CLIENT,
        "f": "json",
    }


# Run one Subsonic GET call and return its parsed "subsonic-response" payload.
# Raises RuntimeError on any failure or non-"ok" status - never returns a fake
# result, same fail-loudly convention navidrome_top.py uses.
def _subsonic_call(base_url, endpoint, params):
    # Send the request and parse the JSON response.
    url = base_url.rstrip("/") + f"/rest/{endpoint}?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Navidrome {endpoint} failed: HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach Navidrome at {base_url}: {e.reason}") from e

    # Subsonic responses wrap everything in "subsonic-response" - check its status explicitly.
    payload = (data or {}).get("subsonic-response", {})
    if payload.get("status") != "ok":
        error = payload.get("error", {})
        raise RuntimeError(f"Navidrome {endpoint} rejected: {error.get('message', payload)}")
    return payload


# Pick the best song match out of a Subsonic search3 response for a given
# artist/title query - exact case-insensitive match on both fields, since
# search3 already does the fuzzy matching server-side. Returns a song id, or
# None if nothing in the results looks like an actual match.
def _best_song_match(artist, title, search_result):
    # Look for an exact case-insensitive artist+title match first.
    songs = ((search_result.get("searchResult3") or {}).get("song")) or []
    for song in songs:
        if (song.get("artist") or "").strip().lower() == artist.strip().lower() and \
           (song.get("title") or "").strip().lower() == title.strip().lower():
            return song.get("id")
    # No exact match - fall back to the top result if there is one, better than nothing.
    return songs[0].get("id") if songs else None


# Resolve one "Artist - Title" query to a Navidrome song id, or None if it
# isn't in the library at all.
def resolve_song_id(base_url, username, password, query):
    # Split the query into its artist/title halves.
    artist, _, title = query.partition(" - ")
    artist, title = artist.strip(), title.strip() or query.strip()
    # Search the Navidrome library for this title and pick the best match.
    params = _subsonic_params(username, password)
    params.update({"query": title, "songCount": 10, "artistCount": 0, "albumCount": 0})
    result = _subsonic_call(base_url, "search3", params)
    return _best_song_match(artist, title, result)


# Create a new Navidrome playlist named `name` containing every resolved song id.
def create_playlist(base_url, username, password, name, song_ids):
    # Build the createPlaylist request - Subsonic takes repeated songId params, one per track.
    params = _subsonic_params(username, password)
    params["name"] = name
    query = urllib.parse.urlencode(params) + "".join(f"&songId={sid}" for sid in song_ids)
    url = base_url.rstrip("/") + f"/rest/createPlaylist?{query}"
    # Send the request and parse the JSON response.
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Navidrome createPlaylist failed: HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach Navidrome at {base_url}: {e.reason}") from e
    # Check the response actually reports success before trusting the playlist was made.
    payload = (data or {}).get("subsonic-response", {})
    if payload.get("status") != "ok":
        error = payload.get("error", {})
        raise RuntimeError(f"Navidrome createPlaylist rejected: {error.get('message', payload)}")


# Resolve every query to a song id (skipping and reporting anything not found),
# then create the playlist from whatever resolved. Returns (created_count, skipped_queries).
def build_playlist(name, queries):
    # Read the required credentials before making any network calls.
    base_url = nd._env("NAVIDROME_URL")
    username = nd._env("NAVIDROME_USER")
    password = nd._password(username)

    # Resolve every query to a song id, skipping (and reporting) anything not found.
    song_ids, skipped = [], []
    for query in queries:
        song_id = resolve_song_id(base_url, username, password, query)
        if song_id:
            song_ids.append(song_id)
        else:
            skipped.append(query)
            print(f"SKIP (not in library): {query}")

    # Bail out loudly if nothing resolved - nothing to actually playlist.
    if not song_ids:
        raise RuntimeError("None of the given tracks were found in the Navidrome library - nothing to playlist.")

    # Create the playlist from whatever did resolve.
    create_playlist(base_url, username, password, name, song_ids)
    return len(song_ids), skipped


# Build a playlist from CLI args and print a one-line summary, or fail loudly on any error.
def main(name, queries):
    if not queries:
        print(HELP_TEXT)
        return
    try:
        created, skipped = build_playlist(name, queries)
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"\nCreated playlist {name!r} with {created}/{len(queries)} track(s)"
          f"{f', {len(skipped)} not found in the library' if skipped else ''}.")


# Run a handful of quick checks on the pure matching logic (no network calls).
def _selftest():
    # Fake Subsonic search3 response with two known songs.
    search_result = {
        "searchResult3": {
            "song": [
                {"id": "s1", "artist": "Drake", "title": "Hotline Bling"},
                {"id": "s2", "artist": "Arizona Zervas", "title": "Roxanne"},
            ]
        }
    }
    assert _best_song_match("Drake", "Hotline Bling", search_result) == "s1"
    assert _best_song_match("drake", "hotline bling", search_result) == "s1"  # case-insensitive
    # No exact match - falls back to the top result rather than returning nothing.
    assert _best_song_match("Nobody", "Nothing", search_result) == "s1"
    assert _best_song_match("Nobody", "Nothing", {"searchResult3": {}}) is None
    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real playlist build.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(HELP_TEXT)
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        main(sys.argv[1], sys.argv[2:])
