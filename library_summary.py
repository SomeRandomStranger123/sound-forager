# Library Summary
# SomeRandomStranger123
# 7/25/2026
# Prints "Artist: album1, album2, ..." for every artist in OrganizedMusic
# (Singles excluded - not informative about taste breadth). Used to hand
# recommendation subagents context without them re-deriving it themselves.
#
#     python library_summary.py
#
# Pass --artists-only to print just artist names, one per line, with no
# album detail - most music-pipeline Phase 1 agents only need to know which
# artists are already owned (to avoid recommending them again), not the full
# discography. Only the wildcard-deep-cuts agent needs album names, since its
# whole job is picking deep cuts from an owned artist's back catalog - every
# other agent embedding the full dump was paying for detail it never used.

# Import necessary modules
import os
import sys

from organize_new_music import LIBRARY_DIR, SINGLES_ALBUM

# Reconfigure stdout to UTF-8 so odd artist/album names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# Build the "Artist: album1, album2, ..." summary of the whole library.
def library_summary():
    lines = []  # Accumulates one formatted line per artist.
    # Walk every artist folder in the library, alphabetically.
    for artist in sorted(os.listdir(LIBRARY_DIR)):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        # Skip anything that isn't actually a folder.
        if not os.path.isdir(artist_path):
            continue
        # Collect that artist's real albums, excluding the Singles catch-all folder.
        albums = sorted(
            a for a in os.listdir(artist_path)
            if a != SINGLES_ALBUM and os.path.isdir(os.path.join(artist_path, a))
        )
        # Append the formatted line, falling back to a note if only singles are owned.
        lines.append(f"{artist}: {', '.join(albums) or '(singles only)'}")
    return "\n".join(lines)


# Just the artist names, one per line, alphabetically - a much smaller stand-in
# for library_summary() when a caller only needs to check "is this artist
# already owned", not the full discography.
def library_artists_only():
    return "\n".join(
        artist for artist in sorted(os.listdir(LIBRARY_DIR))
        if os.path.isdir(os.path.join(LIBRARY_DIR, artist))
    )


# Entry point - print the summary to stdout.
if __name__ == "__main__":
    print(library_artists_only() if "--artists-only" in sys.argv else library_summary())
