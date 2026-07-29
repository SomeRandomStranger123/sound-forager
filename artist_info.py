# Artist Info - Debut Year Lookup
# SomeRandomStranger123
# 7/27/2026
# Looks up an artist's debut year via MusicBrainz (no key required) - used by
# remove_music.py so a removal confirmation can show "active since 1994" vs
# "active since 2020", and by music_age.py for the Library page's age display.
#
# "Debut year" is the year of an artist's EARLIEST release (first-release-date
# on any of their release-groups), not MusicBrainz's own artist life-span.begin
# field - that field means something different depending on artist type: for a
# solo/individual artist ("Person"), life-span.begin is their DATE OF BIRTH, not
# when their career started; for a band ("Group"), it's when the band formed,
# which still isn't quite "when their music started". Using earliest-release
# year instead means the same thing for a solo artist and a band alike, and
# it's a closer match to what this tool actually shows it for ("how old is
# this artist's music"). The cost is a second API call per artist (one to find
# the artist's MBID, one to browse their release-groups) instead of one.
#
# MusicBrainz asks for a descriptive User-Agent and roughly 1 request/second -
# both calls below sleep after themselves to respect that, and results are
# cached in-memory per process so re-checking the same artist during one run
# (CLI or a webapp process) never re-hits the API.
#
#     python artist_info.py "Foo Fighters"
#     python artist_info.py --selftest

# Import necessary modules
import json
import sys
import time
import urllib.parse
import urllib.request

SEARCH_URL = "https://musicbrainz.org/ws/2/artist"          # MusicBrainz artist search endpoint.
RELEASE_GROUP_URL = "https://musicbrainz.org/ws/2/release-group"  # Browse endpoint, ?artist=<mbid>.
# MusicBrainz blocks requests with no identifying User-Agent - this one names the
# project per their API etiquette guidelines, not a real contact address.
USER_AGENT = "music-pipeline-personal-tool/1.0 (local, non-commercial use)"
REQUEST_DELAY_SECONDS = 1.1  # Paced just past MusicBrainz's ~1/sec ask, after each live call.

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


# Pull just the year out of a MusicBrainz date string ("YYYY", "YYYY-MM", or
# "YYYY-MM-DD" are all valid first-release-date shapes) - None for anything
# missing or unparseable.
def _extract_year(date_str):
    if not date_str:
        return None
    year = date_str.split("-")[0]
    return int(year) if year.isdigit() else None


# The earliest year among a list of release-groups' first-release-date fields, or
# None if none of them have a usable date. Factored out from the live network call
# below so the actual "pick the minimum" logic can be unit-tested without a real
# MusicBrainz round-trip.
def _earliest_year(release_groups):
    years = [y for y in (_extract_year(rg.get("first-release-date")) for rg in release_groups) if y is not None]
    return min(years) if years else None


# Browse every release-group MusicBrainz has on file for artist `mbid` and return
# the earliest first-release-date's year, or None on failure/no dated releases.
# Capped at one page (up to 100 release-groups) - MusicBrainz doesn't guarantee
# chronological order here, so an extremely prolific artist with more than 100
# release-groups could in principle have their true earliest one fall outside
# this page, but that's a rare edge case for a personal library and "close
# enough" is this feature's own stated bar (see music_age.year_to_age).
def _earliest_release_year(mbid):
    query = urllib.parse.urlencode({"artist": mbid, "fmt": "json", "limit": 100})
    req = urllib.request.Request(f"{RELEASE_GROUP_URL}?{query}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.load(resp)
    except Exception:
        return None
    return _earliest_year(data.get("release-groups") or [])


# Query MusicBrainz for `artist_name` and return their debut year (the year of
# their earliest release - see module docstring for why, not life-span.begin),
# or None if there's no confident artist match, they have no dated releases, or
# either lookup fails. Never raises - this is a "nice to show" signal, not
# something that should block a removal.
def get_artist_start_year(artist_name):
    # Return the cached answer if we've already looked this artist up this run.
    key = artist_name.strip().lower()
    if key in _cache:
        return _cache[key]

    # Step 1: find the best-matching artist and their MusicBrainz id.
    query = urllib.parse.urlencode({"query": f'artist:"{artist_name}"', "fmt": "json", "limit": 5})
    req = urllib.request.Request(f"{SEARCH_URL}?{query}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.load(resp)
    except Exception:
        # Any failure (network, timeout, bad response) just means "no answer" - cache that too.
        _cache[key] = None
        return None
    time.sleep(REQUEST_DELAY_SECONDS)

    match = _best_match(artist_name, data.get("artists") or [])
    if not match or not match.get("id"):
        _cache[key] = None
        return None

    # Step 2: use that artist's earliest release year as their debut year.
    year = _earliest_release_year(match["id"])
    time.sleep(REQUEST_DELAY_SECONDS)
    _cache[key] = year
    return year


# Run a handful of quick checks on the pure matching/parsing logic (no network calls).
def _selftest():
    # Check name-match scoring: exact (case-insensitive) match passes, a decorated name doesn't.
    assert _name_match_score("Foo Fighters", "Foo Fighters") == 1.0
    assert _name_match_score("foo fighters", "Foo Fighters") == 1.0  # case-insensitive
    assert _name_match_score("Foo Fighters", "Foo Fighters (tribute band)") == 0.0

    # Check best-match picking: a real match wins, an unrelated result doesn't get picked as a fallback.
    results = [
        {"name": "Foo Fighters", "id": "mbid-1"},
        {"name": "Some Unrelated Artist", "id": "mbid-2"},
    ]
    assert _best_match("Foo Fighters", results)["id"] == "mbid-1"
    assert _best_match("Nobody Real", results) is None
    assert _best_match("Nobody Real", []) is None

    # Check year parsing against every first-release-date shape MusicBrainz can send back.
    assert _extract_year("1997-05-20") == 1997
    assert _extract_year("1997") == 1997
    assert _extract_year(None) is None
    assert _extract_year("") is None

    # Check earliest-year picking: the minimum across several release-groups wins, ignoring
    # any without a usable date - this is what makes a solo artist's debut year their first
    # RELEASE, not their birth year (which life-span.begin would have given instead).
    release_groups = [
        {"first-release-date": "2005-06-14"},
        {"first-release-date": "1999-11-02"},  # earliest - this should win
        {"first-release-date": ""},            # no date - ignored, not treated as year 0
        {"first-release-date": "2011-04-12"},
    ]
    assert _earliest_year(release_groups) == 1999
    assert _earliest_year([{"first-release-date": ""}]) is None
    assert _earliest_year([]) is None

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
