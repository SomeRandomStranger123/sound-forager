# Artist Info - Debut Year Lookup
# SomeRandomStranger123
# 7/26/2026
# Looks up an artist's debut/formed year via MusicBrainz's artist search API
# (https://musicbrainz.org/ws/2/artist, no key required - same keyless-public-API
# shape as fetch_recommendations.py's itunes_lookup). Used by remove_music.py so
# a removal confirmation can show "active since 1994" vs "active since 2020" -
# a rough signal for whether an artist might still be releasing new music.
#
# MusicBrainz asks for a descriptive User-Agent and roughly 1 request/second -
# results are cached in-memory per process so re-checking the same artist during
# one run (CLI or a webapp process) never re-hits the API.
#
#     python artist_info.py "Foo Fighters"
#     python artist_info.py --selftest

# Import necessary modules
import json
import sys
import urllib.parse
import urllib.request

SEARCH_URL = "https://musicbrainz.org/ws/2/artist"  # MusicBrainz artist search endpoint.
# MusicBrainz blocks requests with no identifying User-Agent - this one names the
# project per their API etiquette guidelines, not a real contact address.
USER_AGENT = "music-pipeline-personal-tool/1.0 (local, non-commercial use)"

_cache = {}  # lowercased artist name -> debut year (int) or None, for this process's lifetime.


# Score how well a MusicBrainz artist result's name matches the artist we searched for.
def _name_match_score(query, candidate_name):
    return 1.0 if query.strip().lower() == (candidate_name or "").strip().lower() else 0.0


# Pick the best-matching artist entry out of a MusicBrainz search response, or
# None if nothing looks like an actual match for the query name.
def _best_match(query, results):
    if not results:
        return None
    # Pick whichever result's name scores highest, then confirm it's an actual match, not just the
    # best of a bad bunch.
    best = max(results, key=lambda r: _name_match_score(query, r.get("name")))
    if _name_match_score(query, best.get("name")) < 1.0:
        return None
    return best


# Pull the debut year out of a MusicBrainz artist entry's life-span.begin field
# (a full date, "YYYY", "YYYY-MM", or "YYYY-MM-DD" - only the year is used).
def _begin_year(artist_entry):
    begin = ((artist_entry or {}).get("life-span") or {}).get("begin")
    if not begin:
        return None
    year = begin.split("-")[0]
    return int(year) if year.isdigit() else None


# Query MusicBrainz for `artist_name` and return its debut/formed year, or None
# if there's no confident match or the lookup fails for any reason. Never raises -
# this is a "nice to show" signal, not something that should block a removal.
def get_artist_start_year(artist_name):
    # Return the cached answer if we've already looked this artist up this run.
    key = artist_name.strip().lower()
    if key in _cache:
        return _cache[key]

    # Query MusicBrainz's artist search endpoint for this name.
    query = urllib.parse.urlencode({"query": f'artist:"{artist_name}"', "fmt": "json", "limit": 5})
    req = urllib.request.Request(f"{SEARCH_URL}?{query}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.load(resp)
    except Exception:
        # Any failure (network, timeout, bad response) just means "no answer" - cache that too.
        _cache[key] = None
        return None

    # Pick the best-matching result and pull its debut year out, then cache and return it.
    match = _best_match(artist_name, data.get("artists") or [])
    year = _begin_year(match) if match else None
    _cache[key] = year
    return year


# Run a handful of quick checks on the pure matching/parsing logic (no network calls).
def _selftest():
    # Check name-match scoring: exact (case-insensitive) match passes, a decorated name doesn't.
    assert _name_match_score("Foo Fighters", "Foo Fighters") == 1.0
    assert _name_match_score("foo fighters", "Foo Fighters") == 1.0  # case-insensitive
    assert _name_match_score("Foo Fighters", "Foo Fighters (tribute band)") == 0.0

    # Check debut-year parsing against every life-span.begin shape MusicBrainz can send back.
    assert _begin_year({"life-span": {"begin": "1994"}}) == 1994
    assert _begin_year({"life-span": {"begin": "1994-07-04"}}) == 1994
    assert _begin_year({"life-span": {}}) is None
    assert _begin_year({}) is None

    # Check best-match picking: a real match wins, an unrelated result doesn't get picked as a fallback.
    results = [
        {"name": "Foo Fighters", "life-span": {"begin": "1994"}},
        {"name": "Some Unrelated Artist", "life-span": {"begin": "2010"}},
    ]
    assert _best_match("Foo Fighters", results)["life-span"]["begin"] == "1994"
    assert _best_match("Nobody Real", results) is None
    assert _best_match("Nobody Real", []) is None

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real lookup.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print('Usage: python artist_info.py "Artist Name"')
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        artist = sys.argv[1]
        year = get_artist_start_year(artist)
        print(f"{artist}: debut year {year}" if year else f"{artist}: no confident match found")
