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
import random  # only used to shuffle multi-genre "By options" merges - see preview_options_tracks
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


# Search the library for live autocomplete in the "Manual pick" builder - same search3 call shape
# as resolve_song above, but returns every candidate instead of narrowing down to one best match,
# since here it's the user (not string-matching) picking which result is right.
def search_tracks(base_url, username, password, query, limit=15):
    params = _subsonic_params(username, password)
    params.update({"query": query, "songCount": limit, "artistCount": 0, "albumCount": 0})
    result = _subsonic_call(base_url, "search3", params)
    songs = ((result.get("searchResult3") or {}).get("song")) or []
    return [
        {"id": s.get("id"), "artist": s.get("artist", ""), "title": s.get("title", ""), "album": s.get("album", "")}
        for s in songs
    ]


# Run one Subsonic GET call from an already-built query string (rather than a params dict) and
# return its parsed payload - same status-checking contract as _subsonic_call, but a plain dict
# can't hold the repeated keys (songId/songIdToAdd/songIndexToRemove) createPlaylist/updatePlaylist
# need for multi-track requests, so those two build their own query string first. Shared here so
# the actual network call + status check isn't duplicated between them.
def _subsonic_call_raw(base_url, endpoint, query):
    # Send the request and parse the JSON response.
    url = base_url.rstrip("/") + f"/rest/{endpoint}?{query}"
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


# Create a new Navidrome playlist named `name` containing every resolved song id.
def create_playlist(base_url, username, password, name, song_ids):
    # Build the createPlaylist request - Subsonic takes repeated songId params, one per track.
    # Every songId goes through urlencode (as a list of (key, value) pairs) same as everything
    # else here, rather than being string-concatenated - an id containing "&"/"=" (e.g. a
    # forged `song_id` form value) must not be able to inject extra Subsonic params such as
    # `playlistId=<existing>`, which would silently overwrite an existing playlist instead of
    # creating this one.
    params = _subsonic_params(username, password)
    params["name"] = name
    query = urllib.parse.urlencode(list(params.items()) + [("songId", sid) for sid in song_ids])
    _subsonic_call_raw(base_url, "createPlaylist", query)


# Build the extra songIdToAdd/songIndexToRemove (key, value) pairs for an updatePlaylist request -
# split out from update_playlist so this bit of query-shape logic is unit-testable without a
# network call.
def _update_playlist_extra_pairs(song_ids_to_add=None, indices_to_remove=None):
    return [("songIdToAdd", sid) for sid in (song_ids_to_add or [])] + \
           [("songIndexToRemove", idx) for idx in (indices_to_remove or [])]


# Add and/or remove tracks on an existing playlist in one call. `song_ids_to_add` appends by song
# id (new tracks land at the end); `indices_to_remove` removes by 0-based POSITION within the
# playlist, NOT by song id - Subsonic's updatePlaylist only offers position-based removal, since a
# playlist can contain the same song twice and "remove song X" would be ambiguous about which
# occurrence. Same urlencode-as-list-of-tuples query building create_playlist uses, so a song id
# containing "&"/"=" can't inject extra params here either.
def update_playlist(base_url, username, password, playlist_id, song_ids_to_add=None, indices_to_remove=None):
    params = _subsonic_params(username, password)
    params["playlistId"] = playlist_id
    extra = _update_playlist_extra_pairs(song_ids_to_add, indices_to_remove)
    query = urllib.parse.urlencode(list(params.items()) + extra)
    _subsonic_call_raw(base_url, "updatePlaylist", query)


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


# Pull one playlist's ordered track list out of a getPlaylist (singular) response - same
# normalized shape search_tracks already returns (id/artist/title/album), just already in
# playlist order instead of ranked by search relevance.
def _normalize_playlist_tracks(payload):
    entries = ((payload.get("playlist") or {}).get("entry")) or []
    return [
        {"id": e.get("id"), "artist": e.get("artist", ""), "title": e.get("title", ""), "album": e.get("album", "")}
        for e in entries
    ]


# Fetch every genre Navidrome knows about, alphabetically sorted with each genre's track count -
# feeds the "By options" playlist builder's dropdown.
def fetch_genres(base_url, username, password):
    params = _subsonic_params(username, password)
    payload = _subsonic_call(base_url, "getGenres", params)
    return _normalize_genres(payload)


# Merge multiple lists of Subsonic song objects into one, deduped by id (first occurrence wins) -
# split out from fetch_random_songs so the merge/dedupe step is unit-testable without a network call.
def _merge_dedupe_songs(song_lists):
    seen_ids = set()  # every song id already kept, so a track pulled by two genre calls isn't doubled
    merged = []
    for songs in song_lists:
        for song in songs:
            sid = song.get("id")
            if sid and sid not in seen_ids:
                seen_ids.add(sid)
                merged.append(song)
    return merged


# Sort key for the "By options" order dropdown - Subsonic's getRandomSongs has no server-side sort,
# so this is applied in Python after fetching. Returns None for "shuffled" (or anything unrecognized),
# meaning "leave it as-is" rather than sort. Missing playCount/userRating counts as 0 plays/no rating
# rather than "unknown", so never-played/unrated tracks just sort to the bottom.
def _sort_key(order):
    if order == "playcount":
        return lambda s: -(s.get("playCount") or 0)
    if order == "rating":
        return lambda s: -(s.get("userRating") or 0)
    return None


# Drop any song whose artist OR album-artist contains one of the excluded names (case-insensitive
# substring, not exact-equality) - the "By options" builder's exclude-artists free-text field.
# Substring (not ==) because Navidrome's track-level `artist` field routinely holds full credit
# strings like "Drake feat. Rihanna" - an exact-match exclude on "Drake" would silently let those
# straight through, defeating the one thing this filter exists to do.
def _exclude_artists(songs, excluded):
    excluded_lower = {a.strip().lower() for a in excluded if a.strip()}
    if not excluded_lower:
        return songs
    def is_excluded(song):
        haystacks = [(song.get("artist") or "").lower(), (song.get("albumArtist") or "").lower()]
        return any(name in haystack for name in excluded_lower for haystack in haystacks)
    return [s for s in songs if not is_excluded(s)]


# Pull `size` random songs from the library, optionally filtered by genre(s) and/or year range -
# the mechanical, non-AI backbone of the "By options" playlist builder. Returns real Subsonic
# song objects (id already resolved), the same shape create_playlist's song_ids come from.
# `genres` is a list (Subsonic's getRandomSongs only accepts one genre per call, so multiple
# genres means one call per genre, merged and deduped by id). `fetch_multiplier` over-fetches
# each call (e.g. 3x) so there's something meaningful left to sort once a caller wants tracks
# ordered by play count/rating instead of Subsonic's own random order.
def fetch_random_songs(base_url, username, password, size, genres=None, from_year=None, to_year=None, fetch_multiplier=1):
    genre_list = genres or [None]  # no genre filter -> a single call with genre=None ("any genre")
    raw_lists = []
    for genre in genre_list:
        params = _subsonic_params(username, password)
        params.update(_random_songs_params(size * fetch_multiplier, genre, from_year, to_year))
        payload = _subsonic_call(base_url, "getRandomSongs", params)
        raw_lists.append(((payload.get("randomSongs") or {}).get("song")) or [])
    return _merge_dedupe_songs(raw_lists)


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


# Fetch one playlist's current tracks in order - getPlaylist (singular) is a different endpoint
# than getPlaylists (plural, used by fetch_playlists above) and is the only one that returns a
# single playlist's actual ordered track list, for the Manage tab's edit page.
def fetch_playlist_tracks(base_url, username, password, playlist_id):
    params = _subsonic_params(username, password)
    params["id"] = playlist_id
    payload = _subsonic_call(base_url, "getPlaylist", params)
    return _normalize_playlist_tracks(payload)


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
# is actually created in Navidrome. `genres` is a list, empty/falsy for "any genre"; `from_year`/
# `to_year` may be None for an open-ended range. `order` is "shuffled" (default)/"playcount"/
# "rating"; `exclude_artists` is a list of artist names to drop from the results.
def preview_options_tracks(genres, from_year, to_year, count, order=None, exclude_artists=None):
    base_url, username, password = _credentials()
    order = (order or "shuffled").lower()
    # Over-fetch per genre call only when sorting is requested - getRandomSongs can't sort
    # server-side, so extra candidates are needed to have something meaningful to sort before
    # truncating down to the requested count.
    multiplier = 3 if order in ("playcount", "rating") else 1
    songs = fetch_random_songs(
        base_url, username, password, count, genres or None, from_year or None, to_year or None,
        fetch_multiplier=multiplier,
    )
    songs = _exclude_artists(songs, exclude_artists or [])
    key = _sort_key(order)
    if key:
        songs.sort(key=key)
    else:
        random.shuffle(songs)  # else a multi-genre merge would just be "all of genre 1, then genre 2"
    return songs[:count]


# Search the library for the "Manual pick" builder's live search widget.
def search_library(query, limit=15):
    base_url, username, password = _credentials()
    return search_tracks(base_url, username, password, query, limit)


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


# Fetch one playlist's current tracks in order, for the Manage tab's edit page.
def list_playlist_tracks(playlist_id):
    base_url, username, password = _credentials()
    return fetch_playlist_tracks(base_url, username, password, playlist_id)


# Add tracks to an existing playlist by song id - appends to the end.
def add_tracks_to_playlist(playlist_id, song_ids):
    base_url, username, password = _credentials()
    if not song_ids:
        raise RuntimeError("No tracks selected - nothing to add.")
    update_playlist(base_url, username, password, playlist_id, song_ids_to_add=song_ids)


# Remove tracks from an existing playlist by their 0-based position - see update_playlist's own
# comment for why this is by position rather than by song id.
def remove_tracks_from_playlist(playlist_id, indices):
    base_url, username, password = _credentials()
    if not indices:
        raise RuntimeError("No tracks selected to remove.")
    update_playlist(base_url, username, password, playlist_id, indices_to_remove=indices)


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

    # Playlist edit: getPlaylist's ordered entry list normalizes to the same song-dict shape
    # search_tracks already returns.
    playlist_tracks_payload = {"playlist": {"entry": [{"id": "s1", "artist": "A", "title": "T", "album": "Al"}]}}
    assert _normalize_playlist_tracks(playlist_tracks_payload) == [
        {"id": "s1", "artist": "A", "title": "T", "album": "Al"},
    ]
    assert _normalize_playlist_tracks({}) == []

    # Playlist edit: updatePlaylist's extra pairs come out in add-then-remove order, one pair per
    # id/index (never merged/deduped - a playlist can legitimately hold the same song twice).
    pairs = _update_playlist_extra_pairs(["s1", "s2"], [0, 2])
    assert pairs == [
        ("songIdToAdd", "s1"), ("songIdToAdd", "s2"),
        ("songIndexToRemove", 0), ("songIndexToRemove", 2),
    ]
    assert _update_playlist_extra_pairs() == []  # both args optional/None - nothing to add or remove

    # Playlist edit: a song id containing "&"/"=" must go through urlencode as a value, never get
    # to inject an extra top-level Subsonic param (e.g. a forged id trying to smuggle in its own
    # playlistId/songIndexToRemove).
    evil_pairs = _update_playlist_extra_pairs(["s1&playlistId=OTHER&x=1"], None)
    query = urllib.parse.urlencode([("playlistId", "p1")] + evil_pairs)
    parsed = urllib.parse.parse_qs(query)
    assert parsed["playlistId"] == ["p1"]  # untouched by the malicious id
    assert parsed["songIdToAdd"] == ["s1&playlistId=OTHER&x=1"]  # stayed one whole value
    assert "x" not in parsed  # never became its own param

    # Options builder: merging multiple genre calls dedupes by id, first occurrence wins.
    list_a = [{"id": "s1", "artist": "A"}, {"id": "s2", "artist": "B"}]
    list_b = [{"id": "s2", "artist": "B"}, {"id": "s3", "artist": "C"}]  # s2 overlaps with list_a
    merged = _merge_dedupe_songs([list_a, list_b])
    assert [s["id"] for s in merged] == ["s1", "s2", "s3"]

    # Options builder: sort keys - missing playCount/userRating counts as 0, not "unknown".
    songs = [
        {"id": "s1", "playCount": 5, "userRating": 2},
        {"id": "s2", "playCount": 50},  # no userRating at all
        {"id": "s3", "userRating": 5},  # no playCount at all
    ]
    by_playcount = sorted(songs, key=_sort_key("playcount"))
    assert [s["id"] for s in by_playcount] == ["s2", "s1", "s3"]
    by_rating = sorted(songs, key=_sort_key("rating"))
    assert [s["id"] for s in by_rating] == ["s3", "s1", "s2"]
    assert _sort_key("shuffled") is None
    assert _sort_key("anything-unrecognized") is None

    # Options builder: exclude-artists filtering is case-insensitive and whitespace-tolerant.
    songs = [{"id": "s1", "artist": "Drake"}, {"id": "s2", "artist": "Adele"}]
    assert [s["id"] for s in _exclude_artists(songs, [" drake ", ""])] == ["s2"]
    assert _exclude_artists(songs, []) == songs

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real playlist build.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(HELP_TEXT)
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        main(sys.argv[1], sys.argv[2:])
