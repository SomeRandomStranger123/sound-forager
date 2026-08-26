# Artist Catalog - Full Discography Lookup
# SomeRandomStranger123
# 7/28/2026
# Looks up an artist's full album discography via the iTunes Search API (no key
# required) - used by the Artist page (webapp.py's /artist routes) to compare
# everything an artist has ever released against what's already on disk, so the
# user can fetch whichever albums they're missing. Read-only - doesn't touch the
# library or download anything.
#
#     python artist_catalog.py "Waterparks"
#     python artist_catalog.py --selftest

# Import necessary modules
import re
import sys
import urllib.parse

from find_incomplete_albums import get_json, similarity

# Set global variables
SEARCH_URL = "https://itunes.apple.com/search"  # iTunes Search API endpoint, for finding albums/artists.
LOOKUP_URL = "https://itunes.apple.com/lookup"  # iTunes Lookup API endpoint - ID-scoped, for one artist's albums.
ARTIST_MATCH_THRESHOLD = 0.5  # Same confidence floor find_album_match() uses for an artist-name match.
RESULT_LIMIT = 200  # iTunes's max page size - plenty for even a prolific artist's studio+deluxe catalog.

# iTunes tags a single/EP's own release type as a literal " - Single"/" - EP" suffix baked right
# into collectionName - there's no separate structured field for it (every entity=album result
# comes back with collectionType == "Album" regardless, and trackCount alone isn't reliable
# either: some EPs have as few as 2-3 tracks, same range as a single with a couple of remixes).
_SINGLE_SUFFIX_RE = re.compile(r"\s*-\s*single$", re.IGNORECASE)
_EP_SUFFIX_RE = re.compile(r"\s*-\s*ep$", re.IGNORECASE)

# Separators iTunes' own multi-artist collab credits actually use ("Waterparks & JVNA",
# "Sorry My Love, Waterparks & Dillon Francis", "X feat. Y" ...) - splitting on these lets a real
# collab credit be checked one artist at a time instead of as one long string.
_CREDIT_SEPARATORS = re.compile(r"\s*(?:&|,|/|\bfeat\.?\b|\bfeaturing\b|\bwith\b|\bx\b)\s*", re.IGNORECASE)


# Pull just the year out of an iTunes releaseDate string ("YYYY-MM-DDTHH:MM:SSZ") -
# None for anything missing or unparseable. Small local equivalent of
# artist_info.py's _extract_year - not worth importing across modules for one helper.
def _extract_year(release_date):
    if not release_date:
        return None
    year = release_date.split("-")[0]
    return int(year) if year.isdigit() else None


# True if `credited_as` (an iTunes artist-credit string, which can list several collaborators)
# contains `query` as one of its own exact (case-insensitive) per-artist tokens - a real collab
# credit like "Waterparks & JVNA" always passes this, no further review needed. A coincidentally
# similar but genuinely DIFFERENT artist (e.g. "WaterPark", "Water Park") never does, since
# neither one actually IS the query artist under any tokenization - a plain similarity ratio
# can't tell those two cases apart (a real homonym artist's name can score just as high as a
# genuine alternate credit), which is exactly what let an unrelated Russian artist called
# "WaterPark" slip into a real scan for "Waterparks". Anything this returns False for still
# isn't necessarily wrong - it just needs a second opinion (see webapp.py's AI disambiguation
# step) instead of being trusted on string similarity alone.
def is_exact_credit(query, credited_as):
    query_norm = (query or "").strip().lower()
    tokens = _CREDIT_SEPARATORS.split(credited_as or "")
    return any(t.strip().lower() == query_norm for t in tokens)


# Classify a catalog entry as "single", "ep", or "album" from its collectionName's own
# " - Single"/" - EP" suffix (see _SINGLE_SUFFIX_RE/_EP_SUFFIX_RE above) - anything without
# either suffix is a real studio/live album, greatest-hits comp, etc.
def _classify(collection_name):
    if _SINGLE_SUFFIX_RE.search(collection_name or ""):
        return "single"
    if _EP_SUFFIX_RE.search(collection_name or ""):
        return "ep"
    return "album"


# Filter, dedupe, and sort a raw iTunes album-search response into a clean
# discography list. Split out from get_discography() so the pure logic can be
# unit-tested against fake API response dicts, with no live network call.
# `check_similarity=False` skips the artist-name similarity floor entirely - for an ID-scoped
# /lookup response (get_discography_by_id), which structurally cannot contain another artist's
# albums, so the name check would be redundant (and `artist_name` is unused in that case).
def _filter_albums(artist_name, results, check_similarity=True):
    seen_ids = set()  # collectionIds already kept, so a re-release/reissue sharing the same
                       # catalog id as an earlier result doesn't show up twice.
    albums = []
    for r in results:
        # Reject anything whose artist name isn't a confident match - iTunes's own
        # artistTerm search still lets loosely-related results (features, tributes) through.
        if check_similarity and similarity(r.get("artistName"), artist_name) < ARTIST_MATCH_THRESHOLD:
            continue
        collection_id = r.get("collectionId")
        if not collection_id or collection_id in seen_ids:
            continue
        seen_ids.add(collection_id)
        albums.append({
            "collection_id": collection_id,
            "album": r.get("collectionName") or "",
            "year": _extract_year(r.get("releaseDate")),
            "credited_as": r.get("artistName") or "",  # raw iTunes credit - lets a caller spot a
                                                         # fuzzy-only (not exact-token) match and
                                                         # give it a second look (see is_exact_credit).
            "kind": _classify(r.get("collectionName")),  # "single" / "ep" / "album" - lets a caller
                                                           # group the discography into sections.
        })
    # Sort chronologically - an album with no parseable year sorts last, since there's
    # nowhere sensible to place it in the timeline otherwise.
    albums.sort(key=lambda a: (a["year"] is None, a["year"]))
    return albums


# Fetch `artist_name`'s full album discography from the iTunes Search API and return
# it as a clean, deduped, chronologically-sorted list of {collection_id, album, year}.
# Never raises - an empty list means "no confident matches", same as
# find_incomplete_albums.find_album_match()'s None-on-failure convention.
def get_discography(artist_name):
    query = urllib.parse.urlencode({
        "term": artist_name, "entity": "album", "attribute": "artistTerm", "limit": RESULT_LIMIT,
    })
    data = get_json(f"{SEARCH_URL}?{query}")
    results = (data or {}).get("results") or []
    return _filter_albums(artist_name, results)


# Search iTunes for artists (not albums) matching `name` - returns candidate
# {artist_id, artist_name, genre} dicts, for disambiguating same-named artists BEFORE fetching
# a discography. Never raises - an empty list means no matches.
def search_artists(name):
    query = urllib.parse.urlencode({"term": name, "entity": "musicArtist", "limit": RESULT_LIMIT})
    data = get_json(f"{SEARCH_URL}?{query}")
    results = (data or {}).get("results") or []
    return [
        {"artist_id": r["artistId"], "artist_name": r.get("artistName") or "", "genre": r.get("primaryGenreName") or ""}
        for r in results if r.get("artistId")
    ]


# Fetch a single artist's full album discography by their iTunes artist id via the ID-scoped
# /lookup endpoint - unlike get_discography()'s name search, this structurally cannot return a
# different, same-named artist's albums, so no similarity/exact-credit check is needed.
def get_discography_by_id(artist_id):
    query = urllib.parse.urlencode({"id": artist_id, "entity": "album"})
    data = get_json(f"{LOOKUP_URL}?{query}")
    results = (data or {}).get("results") or []
    return _filter_albums(None, results, check_similarity=False)


# Resolve an artist name to an iTunes artist id before any discography is fetched, so a name
# shared by multiple real artists (e.g. "Kevin George") gets disambiguated by the user up front
# instead of silently post-hoc filtering album credits after the fact. Only case-insensitive
# EXACT name matches count as candidates - search_artists() can also return loosely-similar
# noise (tributes, covers acts) that shouldn't be offered as a real pick.
# Returns ("auto", artist_id) for exactly one exact match, ("pick", candidates) for 2+, or
# ("fallback", None) for zero - callers should use the legacy get_discography(name) in that case.
def resolve_artist(name):
    name_norm = (name or "").strip().lower()
    candidates = [c for c in search_artists(name) if c["artist_name"].strip().lower() == name_norm]
    if len(candidates) == 1:
        return ("auto", candidates[0]["artist_id"])
    if len(candidates) >= 2:
        return ("pick", candidates)
    return ("fallback", None)


# Run a batch of quick checks on the pure filter/dedupe/sort logic, using fake API
# response dicts - no live network calls.
def _selftest():
    fake_results = [
        {"artistName": "Waterparks", "collectionId": 111, "collectionName": "Double Dare",
         "releaseDate": "2018-05-25T07:00:00Z"},
        {"artistName": "Waterparks", "collectionId": 222, "collectionName": "Entertainment",
         "releaseDate": "2019-08-16T07:00:00Z"},
        # Duplicate collectionId (e.g. a reissue re-listed under the same catalog entry) - deduped.
        {"artistName": "Waterparks", "collectionId": 111, "collectionName": "Double Dare",
         "releaseDate": "2018-05-25T07:00:00Z"},
        # Wrong artist entirely - filtered out by the similarity floor.
        {"artistName": "Some Unrelated Act", "collectionId": 333, "collectionName": "Nothing To Do With It",
         "releaseDate": "2020-01-01T07:00:00Z"},
        # No parseable release date - should sort last, not crash the sort.
        {"artistName": "Waterparks", "collectionId": 444, "collectionName": "Greatest Hits", "releaseDate": ""},
        # Single/EP suffixes should classify distinctly from a plain album name.
        {"artistName": "Waterparks", "collectionId": 555, "collectionName": "New Wave - Single",
         "releaseDate": "2013-07-23T07:00:00Z"},
        {"artistName": "Waterparks", "collectionId": 666, "collectionName": "Black Light - EP",
         "releaseDate": "2014-06-04T07:00:00Z"},
    ]
    albums = _filter_albums("Waterparks", fake_results)
    # Chronological (2013, 2014, 2018, 2019), unknown-year last, dupe collectionId dropped.
    assert [a["collection_id"] for a in albums] == [555, 666, 111, 222, 444]
    assert albums[2]["year"] == 2018
    assert albums[3]["year"] == 2019
    assert albums[4]["year"] is None
    assert albums[2]["credited_as"] == "Waterparks"  # raw iTunes credit carried through

    # Kind classification: only the literal " - Single"/" - EP" suffix distinguishes them - a
    # plain-named album (or one with no parseable date) defaults to "album".
    assert _classify("Double Dare") == "album"
    assert _classify("New Wave - Single") == "single"
    assert _classify("Black Light - EP") == "ep"
    assert _classify("Greatest Hits") == "album"

    # Year extraction handles every releaseDate shape iTunes actually sends.
    assert _extract_year("2018-05-25T07:00:00Z") == 2018
    assert _extract_year("2018") == 2018
    assert _extract_year(None) is None
    assert _extract_year("") is None

    # Real bug: iTunes also has an unrelated Russian artist called "WaterPark" (no space) whose
    # name scores 0.947 similarity against "Waterparks" - well past the 0.5 filter above, but it's
    # a totally different artist, not an alternate credit. A real collab credit ("Waterparks &
    # JVNA") must still pass via its own exact per-artist token, while the homonym must not.
    assert is_exact_credit("Waterparks", "Waterparks") is True
    assert is_exact_credit("Waterparks", "Waterparks & JVNA") is True
    assert is_exact_credit("Waterparks", "Sorry My Love, Waterparks & Dillon Francis") is True
    assert is_exact_credit("waterparks", "WATERPARKS") is True  # case-insensitive
    assert is_exact_credit("Waterparks", "WaterPark") is False  # homonym, not a token match
    assert is_exact_credit("Waterparks", "Water Park") is False  # same homonym, different spacing

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real lookup.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print('Usage: python artist_catalog.py "Artist Name"')
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        artist = sys.argv[1]
        mode, data = resolve_artist(artist)
        if mode == "auto":
            albums = get_discography_by_id(data)
        elif mode == "pick":
            print(f"Multiple artists named {artist!r} found:")
            for i, c in enumerate(data, 1):
                print(f"  {i}. {c['artist_name']} ({c['genre']})")
            raw_choice = input("Pick a number: ").strip()
            if not raw_choice.isdigit() or not (1 <= int(raw_choice) <= len(data)):
                print(f"Invalid choice, pick a number from 1 to {len(data)}.")
                sys.exit(1)
            albums = get_discography_by_id(data[int(raw_choice) - 1]["artist_id"])
        else:  # "fallback" - no exact iTunes artist match, fall back to the legacy name search.
            albums = get_discography(artist)
        for album in albums:
            print(f"{album['year'] or '????'}  {album['album']}  [id: {album['collection_id']}]")
