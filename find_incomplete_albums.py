# Find Incomplete Albums
# SomeRandomStranger123
# 7/25/2026
# Scans OrganizedMusic and compares every album folder against its official
# tracklist (via the iTunes Search API) to find albums you're missing tracks
# from. Read-only - doesn't touch the library or download anything. Feed the
# results to fetch_recommendations.py --album "..." to fill the gaps.
#
#     python find_incomplete_albums.py
#     python find_incomplete_albums.py --artist "Waterparks"

# Import necessary modules
import difflib
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from mutagen.easyid3 import EasyID3

from organize_new_music import LIBRARY_DIR, SINGLES_ALBUM

# Set global variables
SEARCH_URL = "https://itunes.apple.com/search"  # iTunes Search API endpoint, for finding the album.
LOOKUP_URL = "https://itunes.apple.com/lookup"  # iTunes Lookup API endpoint, for the full tracklist.
REQUEST_DELAY = 0.15  # Seconds to sleep between requests - be polite to a free, keyless API.


# Fuzzy-match ratio between two strings, case/whitespace-insensitive.
def similarity(a, b):
    return difflib.SequenceMatcher(None, (a or "").lower().strip(), (b or "").lower().strip()).ratio()


# Fetch and parse JSON from a URL, or None on any failure.
def get_json(url):
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            return json.load(resp)
    except Exception:
        return None


# Best iTunes album candidate for this folder, or None if nothing's a confident match.
def find_album_match(artist, album_folder):
    # Search iTunes for this artist/album combo.
    query = urllib.parse.urlencode({"term": f"{artist} {album_folder}", "entity": "album", "limit": 5})
    data = get_json(f"{SEARCH_URL}?{query}")
    time.sleep(REQUEST_DELAY)
    results = (data or {}).get("results") or []
    if not results:
        return None

    # Pick whichever result's album name is the closest match to our folder name.
    candidate = max(results, key=lambda r: similarity(r.get("collectionName"), album_folder))
    # Reject the candidate if either the album name or artist name isn't a close enough match.
    if similarity(candidate.get("collectionName"), album_folder) < 0.5:
        return None
    if similarity(candidate.get("artistName"), artist) < 0.5:
        return None
    return candidate


# Fetch the official tracklist for a given iTunes collection id.
def official_track_titles(collection_id):
    query = urllib.parse.urlencode({"id": collection_id, "entity": "song"})
    data = get_json(f"{LOOKUP_URL}?{query}")
    time.sleep(REQUEST_DELAY)
    results = (data or {}).get("results") or []
    # The lookup's first result is the collection itself, not a track.
    tracks = [r for r in results if r.get("wrapperType") == "track"]
    return [t.get("trackName") for t in tracks if t.get("trackName")]


# Read every track title already sitting in a local album folder.
def local_titles(album_path):
    titles = []  # Accumulates one title per local mp3 file.
    # Walk every mp3 in the folder, reading its tagged title (or falling back to the filename).
    for f in os.listdir(album_path):
        if not f.lower().endswith(".mp3"):
            continue
        try:
            titles.append(EasyID3(os.path.join(album_path, f)).get("title", [os.path.splitext(f)[0]])[0])
        except Exception:
            titles.append(os.path.splitext(f)[0])
    return titles


# Walk the whole library (or one artist) and report every album missing tracks.
def scan(artist_filter=None):
    incomplete = []  # Accumulates (artist, album, missing_titles) for every gappy album.

    # Walk every artist folder, alphabetically.
    for artist in sorted(os.listdir(LIBRARY_DIR)):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        # Skip artists that don't match the requested filter, if one was given.
        if artist_filter and artist.lower() != artist_filter.lower():
            continue

        # Walk every album folder for this artist, alphabetically.
        for album in sorted(os.listdir(artist_path)):
            # Skip the Singles catch-all folder - it isn't a real album with a tracklist.
            if album == SINGLES_ALBUM:
                continue
            album_path = os.path.join(artist_path, album)
            if not os.path.isdir(album_path):
                continue

            # Compare what's on disk against the official catalog entry.
            have = local_titles(album_path)
            match = find_album_match(artist, album)
            if not match:
                continue  # can't verify against a real catalog entry - don't guess

            # Skip albums that already have at least as many tracks as the catalog reports.
            official_count = match.get("trackCount") or 0
            if official_count <= len(have):
                continue

            # Work out which official titles aren't already covered locally.
            official = official_track_titles(match["collectionId"])
            missing = [t for t in official if not any(similarity(t, h) >= 0.6 for h in have)]
            if not missing:
                continue  # count mismatch but every official title is actually covered

            # Report the gap and record it for the caller.
            print(f"{artist} / {album}  ({len(have)}/{official_count} tracks)  [catalog: {match.get('collectionName')}]")
            for m in missing:
                print(f"    missing: {m}")
            # Use the folder's own on-disk name, not the catalog name - some folders
            # were created with punctuation already stripped, and forcing the catalog's
            # name back on would create a near-duplicate second folder instead of merging.
            incomplete.append((artist, album, missing))

    print(f"\n{len(incomplete)} incomplete album(s) found.")
    return incomplete


# Entry point - parse the optional --artist filter and run the scan.
if __name__ == "__main__":
    artist_filter = None
    if len(sys.argv) > 1 and sys.argv[1] == "--artist":
        artist_filter = sys.argv[2]
    scan(artist_filter)
