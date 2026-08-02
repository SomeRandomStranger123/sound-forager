# Music Age - Artist Debut Year / Album Release Year Lookup + Cache
# SomeRandomStranger123
# 7/27/2026
# Backs the Library page's "how old is this" display. Wraps artist_info.py's
# MusicBrainz debut-year lookup and adds an iTunes Search API lookup for a
# single album's release year, both behind one persistent on-disk JSON cache
# (config.AGE_CACHE_PATH) - artist_info.py's own cache is only in-memory for
# the lifetime of one process, and the real library has ~205 artists, so a
# page load that re-hit MusicBrainz/iTunes for every one of them every time
# would be slow and, worse, rude to two rate-limited public APIs.
#
# A cache HIT never touches the network and never sleeps. A cache MISS makes a
# real request and then sleeps: MUSICBRAINZ_SLEEP_SECONDS for an artist (on top
# of artist_info.py's own internal pause between ITS two MusicBrainz calls -
# one to find the artist, one to find their earliest release, see that
# module's docstring for why it's two calls now instead of one), and
# ITUNES_SLEEP_SECONDS for an album (Apple's search endpoint has historically
# been stricter about hammering it than MusicBrainz is, so a bigger safety
# margin is used even though there's no published rate limit to point at).
#
# Every cache entry is `{"year": int_or_None, "source": "api"|"ai"}` -
# "source" exists because webapp.py also offers a faster, third path: an "AI
# lookup" button that has Claude subagents answer from their own training
# knowledge instead of querying either API (see record_ai_results below and
# webapp.py's /library/refresh-ages/ai). That's faster - no shared rate limit
# to wait on - but it's a recalled guess, not a verified lookup, so it's never
# allowed to overwrite an "api" entry, and callers can check
# cached_*_source() to mark an AI-sourced year differently in the UI. A
# `year: None` is still cached (under whichever source produced it), meaning
# "looked up, no confident answer" - a real result, not a gap, so it's never
# re-queried.
#
# A pre-existing cache file may still have OLD-format entries (a bare int or
# null, from before "source" existed) - _entry_year/_entry_source below treat
# those as {"year": <that value>, "source": "api"} without needing to rewrite
# the file, since every pre-source entry did come from a live API call.
#
# Looking up ~205 artists (plus albums) one at a time takes minutes, not
# seconds, purely from the rate-limit sleeps above - see populate_cache(),
# meant to run as a webapp.py background job (start_job/JOBS), never inline
# in a page request.
#
#     python music_age.py "Foo Fighters" "The Colour and the Shape"
#     python music_age.py --selftest

# Import necessary modules
import difflib
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime

import artist_info
import config
import organize_new_music as organizer  # ITUNES_SEARCH_URL, plus write_album_year_if_missing below

# Set global variables - rate limits applied only on an actual cache miss
MUSICBRAINZ_SLEEP_SECONDS = 1.0  # MusicBrainz's own API etiquette asks for ~1 request/second.
ITUNES_SLEEP_SECONDS = 3.0       # No published limit, but Apple's search endpoint has historically
                                  # been stricter than MusicBrainz about being hammered - padded well
                                  # past "1/sec" as a safety margin rather than finding the real ceiling
                                  # the hard way.

_cache = None  # Lazily-loaded singleton: {"artists": {name.lower(): entry}, "albums": {key: entry}}.
_cache_lock = threading.Lock()  # Guards every read-modify-write of _cache/the on-disk file.
_MISSING = object()  # Sentinel so "never looked up" (key absent) is distinguishable from "cached as None".


# Build the on-disk cache's lookup key for one artist/album pair.
def _album_key(artist, album):
    return f"{artist.strip().lower()}|||{album.strip().lower()}"


# Pull the year back out of a cache entry, whatever shape it's in - a bare
# int/None (old format, implicitly source "api") or a {"year", "source"} dict
# (current format). `entry` should already have been checked for "not present
# at all" by the caller - this only handles "present, in either shape".
def _entry_year(entry):
    return entry.get("year") if isinstance(entry, dict) else entry


# Same idea as _entry_year, but for the source - old-format entries only
# ever came from a live API call, so that's the implicit source for them.
def _entry_source(entry):
    return entry.get("source", "api") if isinstance(entry, dict) else "api"


# Load the persistent cache off disk the first time it's needed, and hang onto it in memory for
# the rest of this process. A missing or corrupt file just means "starting fresh" - never crash
# the whole app over a bad cache file.
def _load_cache():
    global _cache
    if _cache is not None:
        return _cache
    if os.path.exists(config.AGE_CACHE_PATH):
        try:
            with open(config.AGE_CACHE_PATH, encoding="utf-8") as f:
                _cache = json.load(f)
        except (OSError, json.JSONDecodeError):
            _cache = {}
    else:
        _cache = {}
    # Make sure both top-level sections exist, whatever shape the file was actually in.
    _cache.setdefault("artists", {})
    _cache.setdefault("albums", {})
    return _cache


# Write the in-memory cache back out to disk, via a temp file + atomic rename so a crash or a
# concurrent reader (e.g. a `python music_age.py` CLI call while webapp.py is also running)
# never sees a half-written file.
def _save_cache():
    os.makedirs(os.path.dirname(config.AGE_CACHE_PATH) or ".", exist_ok=True)
    tmp_path = config.AGE_CACHE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(_cache, f, indent=2, sort_keys=True)
    os.replace(tmp_path, config.AGE_CACHE_PATH)


# Lowercase, strip whitespace for fuzzy comparison - same normalization idea
# fetch_recommendations.py's own matching helpers use.
def _normalize(text):
    return (text or "").strip().lower()


# Fuzzy match score between a query string and a candidate result, mirroring
# fetch_recommendations.py's _title_match_score: an exact match or the query
# appearing as a substring of the candidate (decorated titles/reissues, e.g.
# "reputation" inside "reputation (Taylor's Version)") both pass outright,
# otherwise fall back to a strict fuzzy ratio so an unrelated same-genre
# result doesn't get picked just for being the "best of a bad bunch".
def _fuzzy_score(query, candidate):
    q, c = _normalize(query), _normalize(candidate)
    if not q or not c:
        return 0.0
    if q == c or q in c:
        return 1.0
    ratio = difflib.SequenceMatcher(None, q, c).ratio()
    return ratio if ratio >= 0.85 else 0.0


# Pull just the year out of an iTunes releaseDate value (an ISO datetime string
# like "2013-11-11T08:00:00Z", or occasionally just "YYYY"). Returns None for
# anything missing or unparseable.
def _extract_year(release_date):
    if not release_date:
        return None
    year = str(release_date).split("-")[0]
    return int(year) if year.isdigit() else None


# Pick the best-matching album out of an iTunes search response and return its
# release year, or None if nothing looks like a confident match for both the
# artist AND the album name - title alone isn't enough, a common album name
# ("Greatest Hits", "Reputation") could otherwise collide with a completely
# different artist's release of the same name.
def _best_album_match_year(artist, album, results):
    if not results:
        return None
    def score(cand):
        return min(_fuzzy_score(album, cand.get("collectionName")), _fuzzy_score(artist, cand.get("artistName")))
    best = max(results, key=score)
    if score(best) < 0.5:
        return None
    return _extract_year(best.get("releaseDate"))


# Query the iTunes Search API (entity=album, no key required - same keyless
# public endpoint organize_new_music.py's fetch_cover_art already uses) for
# `artist`/`album` and return its release year, or None on any failure or
# low-confidence match. Never raises - this is a "nice to show" signal.
def _itunes_album_lookup(artist, album):
    query = urllib.parse.urlencode({"term": f"{artist} {album}", "entity": "album", "limit": 5})
    try:
        with urllib.request.urlopen(f"{organizer.ITUNES_SEARCH_URL}?{query}", timeout=8) as resp:
            data = json.load(resp)
    except Exception:
        return None
    return _best_album_match_year(artist, album, data.get("results") or [])


# Whether a cache entry should trigger a fresh lookup: always true for a genuine gap (key
# absent), and also true for an "ai" entry when `upgrade_ai` is set - that's the "grab it all"
# path, letting a real MusicBrainz/iTunes call replace an unverified AI guess. An "api" entry
# never needs a fresh lookup either way - verified data is never re-fetched or overwritten.
def _needs_lookup(section, key, upgrade_ai):
    if key not in section:
        return True
    return upgrade_ai and _entry_source(section[key]) == "ai"


# An artist's debut year, backed by the persistent cache. A cache hit on an "api" entry
# (including a previously-confirmed "unknown") returns immediately - no network call, no sleep.
# A cache hit on an "ai" entry also returns immediately unless `upgrade_ai=True`, in which case
# it's treated like a miss so a real lookup can replace the guess. A genuine miss makes one real
# MusicBrainz call (via artist_info.get_artist_start_year), caches whatever it finds (even None)
# tagged source="api" (overwriting any prior "ai" entry), sleeps MUSICBRAINZ_SLEEP_SECONDS, then
# returns.
def get_artist_debut_year(artist_name, upgrade_ai=False):
    key = _normalize(artist_name)
    with _cache_lock:
        cache = _load_cache()
        if not _needs_lookup(cache["artists"], key, upgrade_ai):
            return _entry_year(cache["artists"][key])

    # Real network call happens outside the lock - it can take a few seconds and shouldn't
    # block another thread's unrelated cache reads.
    year = artist_info.get_artist_start_year(artist_name)

    with _cache_lock:
        cache = _load_cache()
        cache["artists"][key] = {"year": year, "source": "api"}
        _save_cache()
    time.sleep(MUSICBRAINZ_SLEEP_SECONDS)  # Only sleep after a real call - never on a cache hit.
    return year


# An album's release year, backed by the same persistent cache. Same cache-hit-is-instant
# (subject to the same `upgrade_ai` "ai entries aren't a real hit" rule),
# cache-miss-hits-the-network-then-sleeps shape as get_artist_debut_year above, just against
# the iTunes Search API and ITUNES_SLEEP_SECONDS instead.
def get_album_release_year(artist_name, album_name, upgrade_ai=False):
    key = _album_key(artist_name, album_name)
    with _cache_lock:
        cache = _load_cache()
        if not _needs_lookup(cache["albums"], key, upgrade_ai):
            return _entry_year(cache["albums"][key])

    year = _itunes_album_lookup(artist_name, album_name)

    with _cache_lock:
        cache = _load_cache()
        cache["albums"][key] = {"year": year, "source": "api"}
        _save_cache()
    # Also write the year onto the actual track files, additive-only (see
    # organizer.write_album_year_if_missing) - only reached on a genuine fresh lookup, never
    # on a cache hit or an AI-recalled year, so real file tags only ever get a verified answer.
    if year is not None:
        organizer.write_album_year_if_missing(os.path.join(config.LIBRARY_DIR, artist_name, album_name), year)
    time.sleep(ITUNES_SLEEP_SECONDS)
    return year


# Cache-only artist debut year lookup - never touches the network, never sleeps, safe to call
# on every page load. Returns None both when nothing's cached yet and when it's cached as a
# confirmed "unknown" - a page just needs to know whether it has a year to show, not why not.
def cached_artist_debut_year(artist_name):
    with _cache_lock:
        entry = _load_cache()["artists"].get(_normalize(artist_name))
    return _entry_year(entry) if entry is not None else None


# Cache-only album release year lookup - same "never touches the network" contract as
# cached_artist_debut_year above.
def cached_album_release_year(artist_name, album_name):
    with _cache_lock:
        entry = _load_cache()["albums"].get(_album_key(artist_name, album_name))
    return _entry_year(entry) if entry is not None else None


# Which source produced an artist's cached year - "api" (MusicBrainz), "ai" (a Claude
# subagent's recollection, see record_ai_results), or None if nothing's cached at all yet.
# The Library page uses this to visually flag an AI-sourced year as an unverified estimate.
def cached_artist_debut_source(artist_name):
    with _cache_lock:
        entry = _load_cache()["artists"].get(_normalize(artist_name), _MISSING)
    return None if entry is _MISSING else _entry_source(entry)


# Same idea as cached_artist_debut_source, for an album's cached year.
def cached_album_release_source(artist_name, album_name):
    with _cache_lock:
        entry = _load_cache()["albums"].get(_album_key(artist_name, album_name), _MISSING)
    return None if entry is _MISSING else _entry_source(entry)


# Turn a debut/release year into a whole-number age as of today, or None if there's no year
# to work from. Just a year subtraction - close enough for "is this old" purposes, no need to
# fuss over exact month/day.
def year_to_age(year):
    if year is None:
        return None
    return datetime.now().year - year


# Bucket a year down to its decade (1994 -> 1990), or None if there's no year to work from. The
# one shared bucketing helper for decade-browsing - both the Library page's decade filter/links
# (webapp.py's /library) and the dashboard's decade-mix chart (dashboard.py) call this so they
# always agree on what "the 1990s" means.
def decade_for_year(year):
    if year is None:
        return None
    return year // 10 * 10


# Every (artist, album_or_None) pair in `artist_albums` (same (artist_name, [album_name, ...])
# shape webapp.py's library walk builds) that has no cache entry yet at all, in either
# section - album_or_None is None for the artist itself, an album name for one of their
# albums. Used to build the AI-lookup prompt: only ask about genuine gaps, the same "skip
# anything already cached, of either source" rule populate_cache uses below.
def missing_entries(artist_albums):
    missing = []
    with _cache_lock:
        cache = _load_cache()
        for artist, albums in artist_albums:
            if _normalize(artist) not in cache["artists"]:
                missing.append((artist, None))
            for album in albums:
                if _album_key(artist, album) not in cache["albums"]:
                    missing.append((artist, album))
    return missing


# Record a batch of AI-recalled years (see webapp.py's /library/refresh-ages/ai) into the
# persistent cache, tagged source="ai". Only ever fills a genuine gap - never overwrites an
# existing entry of either source, so a subsequent MusicBrainz/iTunes refresh can still safely
# replace an AI guess with a verified answer later, and an AI run can never clobber one that's
# already verified. `artist_years`: {artist_name: year_or_None}. `album_years`: iterable of
# (artist_name, album_name, year_or_None). Returns how many new entries were actually written.
def record_ai_results(artist_years, album_years):
    written = 0
    with _cache_lock:
        cache = _load_cache()
        for artist, year in artist_years.items():
            key = _normalize(artist)
            if key not in cache["artists"]:
                cache["artists"][key] = {"year": year, "source": "ai"}
                written += 1
        for artist, album, year in album_years:
            key = _album_key(artist, album)
            if key not in cache["albums"]:
                cache["albums"][key] = {"year": year, "source": "ai"}
                written += 1
        if written:
            _save_cache()
    return written


# Remove one artist's cached debut-year entry entirely (whatever its source), turning it back
# into a genuine gap so the next MusicBrainz/AI lookup will re-fill it. For when a cached
# answer (verified or AI-guessed) turns out to be wrong and needs a redo, possibly via a
# different source than the one that produced it. Returns whether anything was actually removed.
def clear_artist_entry(artist_name):
    key = _normalize(artist_name)
    with _cache_lock:
        cache = _load_cache()
        removed = cache["artists"].pop(key, None) is not None
        if removed:
            _save_cache()
    return removed


# Same idea as clear_artist_entry, for one album's cached release-year entry.
def clear_album_entry(artist_name, album_name):
    key = _album_key(artist_name, album_name)
    with _cache_lock:
        cache = _load_cache()
        removed = cache["albums"].pop(key, None) is not None
        if removed:
            _save_cache()
    return removed


# Walk `artist_albums` (a list of (artist_name, [album_name, ...]) tuples - the same shape
# webapp.py's library page already builds) and look up whatever needs it, for `kinds` (a subset
# of {"artists", "albums"} - lets each Library-page button refresh just its own source instead
# of always doing both together). By default only fills genuine gaps; with `upgrade_ai=True`
# ("grab it all"), an existing "ai"-sourced entry is treated as needing a lookup too, so a real
# MusicBrainz/iTunes call can replace the guess - an "api" entry is still never touched either
# way. Meant to run as a background job (see webapp.py's start_job/JOBS) since a full pass over
# ~205 artists takes minutes purely from the rate-limit sleeps above, never as part of a normal
# page request. Reports one line per fresh lookup (skips silently over anything not needing one)
# via `progress` - a plain callable, so this plugs straight into a job's redirected print()
# without needing to know about jobs at all.
def populate_cache(artist_albums, kinds=("artists", "albums"), progress=print, upgrade_ai=False):
    looked_up_artists = looked_up_albums = already_cached = 0

    for artist, albums in artist_albums:
        # Check the cache dict directly (not the cached_*_year() accessors above - those
        # return None for BOTH "not yet looked up" and "confirmed unknown", and only a genuine
        # need-a-lookup case per _needs_lookup should trigger a fresh, rate-limited call here).
        if "artists" in kinds:
            with _cache_lock:
                artist_needs_lookup = _needs_lookup(_load_cache()["artists"], _normalize(artist), upgrade_ai)
            if artist_needs_lookup:
                year = get_artist_debut_year(artist, upgrade_ai=upgrade_ai)
                progress(f"Artist debut year: {artist} -> {year if year is not None else 'unknown'}")
                looked_up_artists += 1
            else:
                already_cached += 1

        if "albums" in kinds:
            for album in albums:
                with _cache_lock:
                    album_needs_lookup = _needs_lookup(_load_cache()["albums"], _album_key(artist, album), upgrade_ai)
                if album_needs_lookup:
                    year = get_album_release_year(artist, album, upgrade_ai=upgrade_ai)
                    progress(f"  Album release year: {artist} - {album} -> {year if year is not None else 'unknown'}")
                    looked_up_albums += 1
                else:
                    already_cached += 1

    progress(f"\nDone. Looked up {looked_up_artists} artist(s) and {looked_up_albums} album(s); "
             f"{already_cached} entry/entries were already cached.")
    return {"artists_looked_up": looked_up_artists, "albums_looked_up": looked_up_albums, "already_cached": already_cached}


# Run a handful of quick checks on the pure matching/parsing/cache logic - never touches the
# real network or the real cache file, and never sleeps, so this stays fast and side-effect-free.
def _selftest():
    import tempfile

    # Check fuzzy scoring: exact match, substring (decorated title), and a genuinely
    # unrelated pair that must NOT pass.
    assert _fuzzy_score("Reputation", "Reputation") == 1.0
    assert _fuzzy_score("reputation", "reputation (Taylor's Version)") == 1.0
    assert _fuzzy_score("Reputation", "Some Totally Different Album") == 0.0
    assert _fuzzy_score("", "Reputation") == 0.0

    # Check releaseDate year extraction against every shape iTunes can send back.
    assert _extract_year("2013-11-11T08:00:00Z") == 2013
    assert _extract_year("2013") == 2013
    assert _extract_year(None) is None
    assert _extract_year("") is None

    # Check best-album-match picking: a real match (right artist AND album) wins over an
    # unrelated result sharing a similar album name but the wrong artist.
    results = [
        {"artistName": "Taylor Swift", "collectionName": "Reputation", "releaseDate": "2017-11-10T08:00:00Z"},
        {"artistName": "Some Other Artist", "collectionName": "Reputation Deluxe", "releaseDate": "2005-01-01T00:00:00Z"},
    ]
    assert _best_album_match_year("Taylor Swift", "Reputation", results) == 2017
    assert _best_album_match_year("Nobody Real", "Reputation", results) is None
    assert _best_album_match_year("Taylor Swift", "Reputation", []) is None

    # Check the year-to-age conversion, including the None-in/None-out case.
    assert year_to_age(datetime.now().year - 10) == 10
    assert year_to_age(None) is None

    # Check decade bucketing, including the None-in/None-out case.
    assert decade_for_year(1994) == 1990
    assert decade_for_year(2000) == 2000
    assert decade_for_year(2009) == 2000
    assert decade_for_year(None) is None

    # Check entry-shape normalization: an old-format bare int/None reads as source "api",
    # same as a new-format dict explicitly tagged "api".
    assert _entry_year(1994) == 1994
    assert _entry_year(None) is None
    assert _entry_year({"year": 1994, "source": "ai"}) == 1994
    assert _entry_source(1994) == "api"
    assert _entry_source(None) == "api"
    assert _entry_source({"year": 1994, "source": "ai"}) == "ai"

    # Cache round-trip: swap in a scratch cache file and reset the in-memory singleton so this
    # never touches the real config.AGE_CACHE_PATH or whatever's already loaded for this process.
    global _cache
    real_cache_path, real_cache = config.AGE_CACHE_PATH, _cache
    with tempfile.TemporaryDirectory() as tmp:
        config.AGE_CACHE_PATH = os.path.join(tmp, "age_cache.json")
        _cache = None

        # Nothing cached yet - cache-only accessors return None without creating a file.
        assert cached_artist_debut_year("Some Artist") is None
        assert cached_artist_debut_source("Some Artist") is None  # genuinely never looked up
        assert cached_album_release_year("Some Artist", "Some Album") is None

        # Seed the cache directly (as if get_artist_debut_year/get_album_release_year had
        # already run for real once) and save it, then force a fresh reload off disk. One
        # entry is deliberately old-format (a bare int) to prove backward compatibility.
        cache = _load_cache()
        cache["artists"]["cached artist"] = {"year": 1994, "source": "api"}
        cache["artists"]["old format artist"] = 1988          # pre-"source" cache entry
        cache["artists"]["confirmed unknown artist"] = {"year": None, "source": "api"}
        cache["albums"][_album_key("Cached Artist", "Cached Album")] = {"year": 2001, "source": "api"}
        _save_cache()
        _cache = None  # force the next call to actually re-read the file off disk

        # A cache hit returns instantly and matches what was saved - no network call attempted
        # (monkeypatched below to prove it, since a real call here would violate --selftest's
        # "no real network side effects" rule).
        real_get_start_year, real_itunes_lookup = artist_info.get_artist_start_year, globals()["_itunes_album_lookup"]
        def _boom(*_a, **_k):
            raise AssertionError("cache hit should never reach a real network call")
        artist_info.get_artist_start_year = _boom
        globals()["_itunes_album_lookup"] = _boom
        try:
            assert get_artist_debut_year("Cached Artist") == 1994
            assert get_artist_debut_year("cached artist") == 1994  # case-insensitive key
            assert get_artist_debut_year("Old Format Artist") == 1988  # bare-int entry still readable
            assert cached_artist_debut_source("Old Format Artist") == "api"
            assert get_artist_debut_year("Confirmed Unknown Artist") is None  # cached-as-unknown, still a hit
            assert cached_artist_debut_source("Cached Artist") == "api"
            assert get_album_release_year("Cached Artist", "Cached Album") == 2001
            assert cached_artist_debut_year("Nobody Cached") is None  # genuinely not-yet-looked-up
        finally:
            artist_info.get_artist_start_year = real_get_start_year
            globals()["_itunes_album_lookup"] = real_itunes_lookup

        # populate_cache skips everything already cached (both artist and album) without
        # touching the network-call stand-ins above, and reports that in its summary counts.
        progress_lines = []
        result = populate_cache([("Cached Artist", ["Cached Album"])], progress=progress_lines.append)
        assert result["artists_looked_up"] == 0
        assert result["albums_looked_up"] == 0
        assert result["already_cached"] == 2

        # missing_entries only reports genuine gaps, for both artists and their albums.
        gaps = missing_entries([("Cached Artist", ["Cached Album", "New Album"]), ("New Artist", ["New Artist Album"])])
        assert ("Cached Artist", "New Album") in gaps
        assert ("New Artist", None) in gaps
        assert ("New Artist", "New Artist Album") in gaps
        assert ("Cached Artist", None) not in gaps            # artist already cached
        assert ("Cached Artist", "Cached Album") not in gaps  # album already cached

        # record_ai_results fills genuine gaps and tags them source="ai", but never
        # overwrites an entry that's already cached (of either source).
        written = record_ai_results(
            {"New Artist": 2019, "Cached Artist": 1900},  # second one must be ignored - already cached
            [("New Artist", "New Artist Album", 2020), ("Cached Artist", "Cached Album", 1900)],  # second ignored too
        )
        assert written == 2  # only the two genuinely-new entries were written
        assert cached_artist_debut_year("New Artist") == 2019
        assert cached_artist_debut_source("New Artist") == "ai"
        assert cached_artist_debut_year("Cached Artist") == 1994  # untouched - AI can't overwrite api data
        assert cached_album_release_year("New Artist", "New Artist Album") == 2020
        assert cached_album_release_source("New Artist", "New Artist Album") == "ai"

        # upgrade_ai=True treats an existing "ai" entry as needing a fresh lookup (to replace
        # the guess with a verified answer) but still never touches an "api" entry - the
        # network stand-ins below must fire for New Artist (currently ai) but never for
        # Cached Artist (currently api).
        real_get_start_year_ug, real_itunes_lookup_ug = artist_info.get_artist_start_year, globals()["_itunes_album_lookup"]
        artist_info.get_artist_start_year = lambda _name: 2021
        globals()["_itunes_album_lookup"] = lambda _artist, _album: 2022
        try:
            assert get_artist_debut_year("New Artist", upgrade_ai=True) == 2021  # ai entry upgraded
            assert cached_artist_debut_source("New Artist") == "api"
            assert get_artist_debut_year("Cached Artist", upgrade_ai=True) == 1994  # api entry untouched
            assert get_album_release_year("New Artist", "New Artist Album", upgrade_ai=True) == 2022
            assert cached_album_release_source("New Artist", "New Artist Album") == "api"
            assert get_album_release_year("Cached Artist", "Cached Album", upgrade_ai=True) == 2001  # api untouched
        finally:
            artist_info.get_artist_start_year = real_get_start_year_ug
            globals()["_itunes_album_lookup"] = real_itunes_lookup_ug

        # populate_cache(upgrade_ai=True) re-looks-up ai-tagged (and genuinely missing) entries
        # but skips api-tagged ones - same "only ai gets upgraded" contract, applied in bulk.
        cache = _load_cache()
        cache["artists"]["upgrade me"] = {"year": 1980, "source": "ai"}
        _save_cache()
        artist_info.get_artist_start_year = lambda _name: 1985
        globals()["_itunes_album_lookup"] = _boom  # kinds=("artists",) below - must never be reached
        try:
            progress_lines_ug = []
            result_ug = populate_cache(
                [("Cached Artist", []), ("Upgrade Me", [])], kinds=("artists",),
                progress=progress_lines_ug.append, upgrade_ai=True,
            )
            assert result_ug["artists_looked_up"] == 1  # only "Upgrade Me" (ai) needed a fresh call
            assert result_ug["already_cached"] == 1      # "Cached Artist" (api) was left alone
            assert cached_artist_debut_year("Upgrade Me") == 1985
            assert cached_artist_debut_source("Upgrade Me") == "api"
        finally:
            artist_info.get_artist_start_year = real_get_start_year_ug
            globals()["_itunes_album_lookup"] = real_itunes_lookup_ug

        # clear_artist_entry/clear_album_entry remove a cache entry entirely regardless of its
        # source, turning it back into a genuine gap, and report whether anything was removed.
        assert clear_artist_entry("Upgrade Me") is True
        assert cached_artist_debut_source("Upgrade Me") is None
        assert clear_artist_entry("Upgrade Me") is False  # already gone - nothing to remove
        assert clear_album_entry("New Artist", "New Artist Album") is True
        assert cached_album_release_source("New Artist", "New Artist Album") is None
        assert clear_album_entry("Nobody", "Nothing") is False

        # A genuine (non-cached) album lookup also writes the year onto the real track files,
        # additive-only, via organizer.write_album_year_if_missing - stubbed out here so the
        # test never touches real disk or the real library, and time.sleep is stubbed too so
        # this doesn't actually wait out ITUNES_SLEEP_SECONDS.
        real_write, real_sleep = organizer.write_album_year_if_missing, time.sleep
        write_calls = []
        organizer.write_album_year_if_missing = lambda path, year: write_calls.append((path, year))
        time.sleep = lambda _seconds: None
        globals()["_itunes_album_lookup"] = lambda _artist, _album: 2015
        try:
            assert get_album_release_year("Fresh Artist", "Fresh Album") == 2015
            assert len(write_calls) == 1
            assert write_calls[0][1] == 2015
            assert write_calls[0][0].endswith(os.path.join("Fresh Artist", "Fresh Album"))

            # A confirmed-unknown lookup (year is None) must NOT try to write anything.
            globals()["_itunes_album_lookup"] = lambda _artist, _album: None
            assert get_album_release_year("Fresh Artist", "Unknown Album") is None
            assert len(write_calls) == 1  # unchanged
        finally:
            organizer.write_album_year_if_missing = real_write
            time.sleep = real_sleep
            globals()["_itunes_album_lookup"] = real_itunes_lookup

    config.AGE_CACHE_PATH = real_cache_path
    _cache = real_cache

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or a real artist/album lookup.
if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print('Usage: python music_age.py "Artist Name" ["Album Name"]')
    elif sys.argv[1] == "--selftest":
        _selftest()
    elif len(sys.argv) >= 3:
        artist, album = sys.argv[1], sys.argv[2]
        year = get_album_release_year(artist, album)
        print(f"{artist} - {album}: release year {year}" if year else f"{artist} - {album}: no confident match found")
    else:
        artist = sys.argv[1]
        year = get_artist_debut_year(artist)
        print(f"{artist}: debut year {year}" if year else f"{artist}: no confident match found")
