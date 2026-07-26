# Fill Gaps
# SomeRandomStranger123
# 7/25/2026
# Finds every incomplete album (find_incomplete_albums.scan) and fetches the
# missing tracks (fetch_recommendations.py), one album at a time, forcing each
# batch onto its existing folder so nothing splits into Singles or spawns a
# near-duplicate folder.
#
#     python fill_gaps.py                    fill every gap found
#     python fill_gaps.py --artist "Kesha"    just one artist

# Import necessary modules
import sys

import fetch_recommendations as fetcher
import find_incomplete_albums as scanner
import music_log

# Set global variables - manual exclusions the scanner gets wrong
EXCLUDE_ARTISTS = {"blue october"}  # Explicitly asked to skip.
EXCLUDE_ALBUMS = {
    ("hollywood undead", "swan songs b-sides"),  # Scanner matched the wrong catalog album (real B-sides, not a subset).
}


# Scan for incomplete albums and fetch whatever's missing, one album at a time.
def run(artist_filter=None):
    incomplete = scanner.scan(artist_filter)

    # Merge the hardcoded exclusions above with anything blacklisted via
    # remove_music.py - either one skips the same way.
    blacklisted_artists = EXCLUDE_ARTISTS | music_log.read_blacklisted_artists()

    # Fetch the missing tracks for each incomplete album, skipping the manual exclusions.
    for artist, album, missing in incomplete:
        if artist.lower() in blacklisted_artists or (artist.lower(), album.lower()) in EXCLUDE_ALBUMS:
            print(f"SKIP (excluded): {artist} / {album}")
            continue

        # Build one "Artist - Title" query per missing track, forced onto the existing album folder.
        queries = [f"{artist} - {title}" for title in missing]
        print(f"\n=== {artist} / {album} ({len(queries)} tracks) ===")
        fetcher.main(queries, forced_album=album)


# Entry point - parse the optional --artist filter and run.
if __name__ == "__main__":
    artist_filter = None
    if len(sys.argv) > 1 and sys.argv[1] == "--artist":
        artist_filter = sys.argv[2]
    run(artist_filter)
