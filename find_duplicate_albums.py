# Find Duplicate Albums
# SomeRandomStranger123
# 8/1/2026
# Scans OrganizedMusic for suspected duplicate/near-duplicate albums already sitting in the
# library - e.g. "Reputation" and "Reputation (Taylor's Version)" under the same artist, or a
# folder-naming inconsistency that split one album into two. Purely local: normalizes every
# artist+album pair (lowercase, strip a leading "the", strip a trailing parenthetical like
# "(Deluxe Edition)") and fuzzy-matches every pair against every other pair, same
# difflib.SequenceMatcher ratio idea find_incomplete_albums.py uses for its own tracklist
# matching. No network, no cache - read-only, safe to re-run any time.
#
#     python find_duplicate_albums.py

# Import necessary modules
import difflib
import json
import os
import re
import threading

import config
from organize_new_music import LIBRARY_DIR, SINGLES_ALBUM

MATCH_THRESHOLD = 0.6  # Same fuzzy-match floor find_incomplete_albums.py/music_age.py use elsewhere.

_THE_RE = re.compile(r"^the\s+", re.IGNORECASE)          # Leading "The " - "The Killers" == "Killers".
_EDITION_RE = re.compile(r"\s*\([^)]*\)\s*$")             # Trailing "(Deluxe Edition)"/"(Remastered)" etc.

# Persistent "last scan's results" cache (config.DUPLICATE_CACHE_PATH), same on-disk JSON pattern
# library_integrity_check.py's own result cache uses - lets webapp.py's Library page show "this
# artist/album is a suspected duplicate" on every page load without re-running the O(n^2) scan
# inline. Only ever written by record_scan_results() below (called once a scan() job finishes -
# see webapp.py's /library/duplicates/scan), and it's a full replace each time, not a merge, so a
# since-resolved duplicate stops being flagged the next time someone re-runs the scan.
_result_cache = None  # Lazily-loaded singleton: {"artists": [name.lower(), ...], "albums": ["artist|||album", ...]}.
_result_cache_lock = threading.Lock()  # Guards every read-modify-write of _result_cache/the on-disk file.


# Build the on-disk cache's lookup key for one artist/album pair - deliberately the RAW
# (unedition-stripped) name, lowercased/stripped only, since album_has_duplicate() is looked up
# against the real album folder name, not its normalized form.
def _cache_key(artist, album):
    return f"{(artist or '').strip().lower()}|||{(album or '').strip().lower()}"


# Load the persistent results cache off disk the first time it's needed - same "missing/corrupt
# file just means starting fresh, never crash" contract as music_age.py's _load_cache.
def _load_result_cache():
    global _result_cache
    if _result_cache is not None:
        return _result_cache
    _result_cache = {"artists": [], "albums": []}
    if os.path.exists(config.DUPLICATE_CACHE_PATH):
        try:
            with open(config.DUPLICATE_CACHE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _result_cache["artists"] = list(data.get("artists") or [])
                _result_cache["albums"] = list(data.get("albums") or [])
        except (OSError, json.JSONDecodeError):
            pass
    return _result_cache


# Write the in-memory results cache back out to disk, via a temp file + atomic rename - same
# convention music_age.py's _save_cache uses.
def _save_result_cache():
    os.makedirs(os.path.dirname(config.DUPLICATE_CACHE_PATH) or ".", exist_ok=True)
    tmp_path = config.DUPLICATE_CACHE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(_result_cache, f, indent=2, sort_keys=True)
    os.replace(tmp_path, config.DUPLICATE_CACHE_PATH)


# Persist one full scan()'s worth of duplicate groups to disk, keyed by artist and by
# artist/album - every (artist, album) pair that appears in ANY suspected-duplicate group. A full
# replace of whatever was cached before, not a merge (see the cache's own docstring above).
def record_scan_results(groups):
    artists, albums = set(), set()
    for group in groups:
        for artist, album in group:
            artists.add((artist or "").strip().lower())
            albums.add(_cache_key(artist, album))
    global _result_cache
    with _result_cache_lock:
        _result_cache = {"artists": sorted(artists), "albums": sorted(albums)}
        _save_result_cache()


# Cache-only "is this artist part of a suspected duplicate group, per the last scan" check - never
# re-scans, safe to call on every Library page load. False both when nothing's been scanned yet
# and when the last scan found no duplicates involving this artist.
def artist_has_duplicate(artist_name):
    with _result_cache_lock:
        cache = _load_result_cache()
    return (artist_name or "").strip().lower() in cache["artists"]


# Same idea as artist_has_duplicate, scoped to one artist/album pair.
def album_has_duplicate(artist_name, album_name):
    with _result_cache_lock:
        cache = _load_result_cache()
    return _cache_key(artist_name, album_name) in cache["albums"]


# Normalize one artist+album pair: lowercase, leading "the" stripped off the artist, trailing
# parenthetical edition suffix stripped off the album. Returned as a (artist_norm, album_norm)
# pair rather than one concatenated string - concatenating first and fuzzy-matching the whole
# thing lets two DIFFERENT artists' same-named album ("Reputation" by two different artists)
# collide just from sharing the album half, so artist and album are scored separately below instead.
def normalize(artist, album):
    artist_norm = _THE_RE.sub("", (artist or "").strip().lower())
    album_norm = _EDITION_RE.sub("", (album or "").strip().lower()).strip()
    return artist_norm, album_norm


# Fuzzy-match ratio between two already-normalized strings.
def similarity(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


# Combined match score between two (artist_norm, album_norm) pairs - the WEAKER of the two
# separate ratios, same "both halves have to actually match" idea music_age.py's own
# _best_album_match_year uses for its artist+album iTunes matching.
def _pair_score(norm_a, norm_b):
    return min(similarity(norm_a[0], norm_b[0]), similarity(norm_a[1], norm_b[1]))


# Every real album folder in the library (Singles excluded, same as find_incomplete_albums.py),
# as (artist, album, normalized) tuples.
def _list_albums():
    entries = []
    if not os.path.isdir(LIBRARY_DIR):
        return entries
    for artist in sorted(os.listdir(LIBRARY_DIR)):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        for album in sorted(os.listdir(artist_path)):
            if album == SINGLES_ALBUM or not os.path.isdir(os.path.join(artist_path, album)):
                continue
            entries.append((artist, album, normalize(artist, album)))
    return entries


# Group `entries` ((artist, album, normalized) tuples) into suspected-duplicate clusters -
# every entry scoring >= MATCH_THRESHOLD (via _pair_score) against a group's first (anchor)
# member joins that group. Pure function, split out from scan() so this can be unit-tested
# against fake entries without touching the real library.
#
# ponytail: O(n^2) pairwise comparison - fine for a personal library (hundreds, not millions, of
# albums), and this only ever runs on an explicit button click, never on page load. Ceiling: would
# get slow on a library with tens of thousands of albums. Upgrade path: bucket by a cheap key
# (e.g. first few normalized chars) before fuzzy-matching within each bucket.
def group_duplicates(entries):
    groups = []
    used = set()  # Indexes already swept into a group, so they never get reused as their own anchor.
    for i, (artist_a, album_a, norm_a) in enumerate(entries):
        if i in used:
            continue
        # Treat entry i as the anchor for a fresh candidate group.
        group = [(artist_a, album_a)]
        # Check every later entry against the anchor, folding in anything that scores high enough.
        for j in range(i + 1, len(entries)):
            if j in used:
                continue
            artist_b, album_b, norm_b = entries[j]
            if _pair_score(norm_a, norm_b) >= MATCH_THRESHOLD:
                group.append((artist_b, album_b))
                used.add(j)
        # Only keep it as a real duplicate group if something else actually matched the anchor.
        if len(group) > 1:
            used.add(i)
            groups.append(group)
    return groups


# Walk the whole library and report every suspected duplicate/near-duplicate album group.
# Read-only - never touches or removes anything; pair this with the Remove tab once you've
# checked a group by eye.
def scan():
    groups = group_duplicates(_list_albums())
    for group in groups:
        print("Possible duplicate: " + ", ".join(f"{artist} / {album}" for artist, album in group))
    print(f"\n{len(groups)} suspected duplicate group(s) found.")
    return groups


# Run a handful of quick checks on the pure normalize/match/grouping logic - never touches the
# real library, so this stays fast and side-effect-free.
def _selftest():
    # Normalization: leading "the" and a trailing edition suffix are both stripped.
    assert normalize("The Killers", "Hot Fuss") == ("killers", "hot fuss")
    assert normalize("Taylor Swift", "Reputation (Taylor's Version)") == ("taylor swift", "reputation")
    assert normalize("Taylor Swift", "Reputation") == ("taylor swift", "reputation")

    # A real near-duplicate pair groups together; an unrelated album from a different artist
    # (even with a similar-looking album name) doesn't get swept in.
    entries = [
        ("Taylor Swift", "Reputation", normalize("Taylor Swift", "Reputation")),
        ("Taylor Swift", "Reputation (Deluxe Edition)", normalize("Taylor Swift", "Reputation (Deluxe Edition)")),
        ("Some Other Artist", "Reputation", normalize("Some Other Artist", "Reputation")),
        ("Taylor Swift", "Lover", normalize("Taylor Swift", "Lover")),
    ]
    groups = group_duplicates(entries)
    assert len(groups) == 1
    assert set(groups[0]) == {("Taylor Swift", "Reputation"), ("Taylor Swift", "Reputation (Deluxe Edition)")}

    # No duplicates at all -> no groups, not an error.
    assert group_duplicates([("A", "X", normalize("A", "X")), ("B", "Y", normalize("B", "Y"))]) == []

    # record_scan_results/artist_has_duplicate/album_has_duplicate: cache round-trip against a
    # scratch cache file, same swap-and-restore convention music_age.py's own selftest uses.
    import tempfile
    global _result_cache
    real_cache_path, real_result_cache = config.DUPLICATE_CACHE_PATH, _result_cache
    with tempfile.TemporaryDirectory() as tmp:
        config.DUPLICATE_CACHE_PATH = os.path.join(tmp, "duplicate_cache.json")
        _result_cache = None

        # Nothing scanned yet - cache-only accessors return False without creating a file.
        assert artist_has_duplicate("Taylor Swift") is False
        assert album_has_duplicate("Taylor Swift", "Reputation") is False

        record_scan_results(groups)  # the single Reputation/Reputation (Deluxe Edition) group above
        assert artist_has_duplicate("Taylor Swift") is True   # case-normalized lookup too
        assert artist_has_duplicate("taylor swift") is True
        assert album_has_duplicate("Taylor Swift", "Reputation") is True
        assert album_has_duplicate("Taylor Swift", "Reputation (Deluxe Edition)") is True
        assert artist_has_duplicate("Some Other Artist") is False  # never grouped, not flagged
        assert album_has_duplicate("Taylor Swift", "Lover") is False  # ungrouped album, not flagged

        # A fresh scan with no duplicates at all fully replaces the old results, not merges - a
        # previously-flagged artist with no more duplicates must stop being flagged.
        record_scan_results([])
        assert artist_has_duplicate("Taylor Swift") is False
        assert album_has_duplicate("Taylor Swift", "Reputation") is False

    config.DUPLICATE_CACHE_PATH = real_cache_path
    _result_cache = real_result_cache

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real scan.
if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        _selftest()
    else:
        scan()
