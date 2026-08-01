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
# search3 already does the fuzzy matching server-side. Returns the matched
# song object (not just its id, since the manual playlist builder's preview
# wants to show what actually matched), or None if the results are empty.
def _best_song_match(artist, title, search_result):
    # Look for an exact case-insensitive artist+title match first.
    songs = ((search_result.get("searchResult3") or {}).get("song")) or []
    for song in songs:
        if (song.get("artist") or "").strip().lower() == artist.strip().lower() and \
           (song.get("title") or "").strip().lower() == title.strip().lower():
            return song
    # No exact match - fall back to the top result if there is one, better than nothing.
    return songs[0] if songs else None


# Resolve one "Artist - Title" query to the matching Subsonic song object, or
# None if it isn't in the library at all.
def resolve_song(base_url, username, password, query):
    # Split the query into its artist/title halves.
    artist, _, title = query.partition(" - ")
    artist, title = artist.strip(), title.strip() or query.strip()
    # Search the Navidrome library for this title and pick the best match.
    params = _subsonic_params(username, password)
    params.update({"query": title, "songCount": 10, "artistCount": 0, "albumCount": 0})
    result = _subsonic_call(base_url, "search3", params)
    return _best_song_match(artist, title, result)


# Resolve one "Artist - Title" query to a Navidrome song id, or None if it
# isn't in the library at all.
def resolve_song_id(base_url, username, password, query):
    song = resolve_song(base_url, username, password, query)
    return song.get("id") if song else None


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


# Build the extra getRandomSongs query params (size + optional genre/year filters) - kept
# separate from fetch_random_songs so the "only include a filter if it's actually set" logic is
# unit-testable without a network call.
def _random_songs_params(size, genre=None, from_year=None, to_year=None):
    params = {"size": size}
    if genre:
        params["genre"] = genre
    if from_year:
        params["fromYear"] = from_year
    if to_year:
        params["toYear"] = to_year
    return params


# Pull the genre list out of a getGenres response, alphabetically sorted - Navidrome's own
# ordering isn't guaranteed, and a stable order keeps the "By options" dropdown from jumping
# around across reloads.
def _normalize_genres(payload):
    genres = ((payload.get("genres") or {}).get("genre")) or []
    return sorted(
        [{"name": g.get("value", ""), "song_count": g.get("songCount", 0)} for g in genres if g.get("value")],
        key=lambda g: g["name"].lower(),
    )


# Pull the playlist list out of a getPlaylists response.
def _normalize_playlists(payload):
    playlists = ((payload.get("playlists") or {}).get("playlist")) or []
    return [{"id": p.get("id"), "name": p.get("name", ""), "song_count": p.get("songCount", 0)} for p in playlists]


# Fetch every genre Navidrome knows about, alphabetically sorted with each genre's track count -
# feeds the "By options" playlist builder's dropdown.
def fetch_genres(base_url, username, password):
    params = _subsonic_params(username, password)
    payload = _subsonic_call(base_url, "getGenres", params)
    return _normalize_genres(payload)


# Pull `size` random songs from the library, optionally filtered by genre and/or year range -
# the mechanical, non-AI backbone of the "By options" playlist builder. Returns real Subsonic
# song objects (id already resolved), the same shape create_playlist's song_ids come from.
def fetch_random_songs(base_url, username, password, size, genre=None, from_year=None, to_year=None):
    params = _subsonic_params(username, password)
    params.update(_random_songs_params(size, genre, from_year, to_year))
    payload = _subsonic_call(base_url, "getRandomSongs", params)
    return ((payload.get("randomSongs") or {}).get("song")) or []


# List every playlist currently on the Navidrome server - not just ones this app created,
# Navidrome has no concept of that distinction.
def fetch_playlists(base_url, username, password):
    params = _subsonic_params(username, password)
    payload = _subsonic_call(base_url, "getPlaylists", params)
    return _normalize_playlists(payload)


# Delete one playlist by id - irreversible on the Navidrome side, the caller's UI is responsible
# for confirming with the user first.
def delete_playlist(base_url, username, password, playlist_id):
    params = _subsonic_params(username, password)
    params["id"] = playlist_id
    _subsonic_call(base_url, "deletePlaylist", params)


# Read Navidrome credentials the same way build_playlist does below, shared by every high-level
# (credential-reading) wrapper so each one isn't repeating the same three lines.
def _credentials():
    base_url = nd._env("NAVIDROME_URL")
    username = nd._env("NAVIDROME_USER")
    password = nd._password(username)
    return base_url, username, password


# List every genre Navidrome knows about, for the "By options" builder's dropdown.
def list_genres():
    base_url, username, password = _credentials()
    return fetch_genres(base_url, username, password)


# Pull a random tracklist matching the given "By options" criteria, for preview before anything
# is actually created in Navidrome. `genre` may be falsy for "any genre"; `from_year`/`to_year`
# may be None for an open-ended range.
def preview_options_tracks(genre, from_year, to_year, count):
    base_url, username, password = _credentials()
    return fetch_random_songs(base_url, username, password, count, genre or None, from_year or None, to_year or None)


# Resolve every "Artist - Title" line to its matching library song for preview, same syntax and
# resolution logic as the seed-track flow's resolve_song_id but split into (resolved, skipped)
# so the manual builder can show the user what would be created before anything actually is.
def preview_manual_tracks(queries):
    base_url, username, password = _credentials()
    resolved, skipped = [], []
    for query in queries:
        song = resolve_song(base_url, username, password, query)
        if song:
            resolved.append({"id": song.get("id"), "artist": song.get("artist", ""), "title": song.get("title", "")})
        else:
            skipped.append(query)
    return resolved, skipped


# Create a playlist directly from already-resolved song ids - the shared final step for both the
# options-based and manual playlist builders, once the user has confirmed the preview.
def create_playlist_from_ids(name, song_ids):
    base_url, username, password = _credentials()
    if not song_ids:
        raise RuntimeError("No tracks selected - nothing to playlist.")
    create_playlist(base_url, username, password, name, song_ids)


# List every playlist currently on the Navidrome server, for the management page.
def list_playlists():
    base_url, username, password = _credentials()
    return fetch_playlists(base_url, username, password)


# Delete one playlist from the Navidrome server by id.
def remove_playlist(playlist_id):
    base_url, username, password = _credentials()
    delete_playlist(base_url, username, password, playlist_id)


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
    assert _best_song_match("Drake", "Hotline Bling", search_result)["id"] == "s1"
    assert _best_song_match("drake", "hotline bling", search_result)["id"] == "s1"  # case-insensitive
    # No exact match - falls back to the top result rather than returning nothing.
    assert _best_song_match("Nobody", "Nothing", search_result)["id"] == "s1"
    assert _best_song_match("Nobody", "Nothing", {"searchResult3": {}}) is None

    # Options builder: param-building only includes filters that were actually set.
    assert _random_songs_params(25) == {"size": 25}
    assert _random_songs_params(10, genre="Rock", from_year=1990, to_year=1999) == {
        "size": 10, "genre": "Rock", "fromYear": 1990, "toYear": 1999,
    }

    # Options builder: getGenres/getPlaylists response normalizing.
    genres_payload = {"genres": {"genre": [{"value": "Rock", "songCount": 5}, {"value": "Jazz", "songCount": 2}]}}
    assert _normalize_genres(genres_payload) == [
        {"name": "Jazz", "song_count": 2}, {"name": "Rock", "song_count": 5},
    ]
    assert _normalize_genres({}) == []
    playlists_payload = {"playlists": {"playlist": [{"id": "p1", "name": "Mix", "songCount": 3}]}}
    assert _normalize_playlists(playlists_payload) == [{"id": "p1", "name": "Mix", "song_count": 3}]
    assert _normalize_playlists({}) == []

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real playlist build.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(HELP_TEXT)
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        main(sys.argv[1], sys.argv[2:])
