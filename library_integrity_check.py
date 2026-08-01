# Library Integrity Checker
# SomeRandomStranger123
# 7/30/2026
# Scans every mp3 already sitting in OrganizedMusic for damage - zero-byte or
# corrupt files, missing embedded cover art, and malformed or missing ID3
# tags. find_incomplete_albums.py only checks for tracks you don't have yet;
# this checks the ones you already own. Read-only - never moves, deletes, or
# rewrites a file, and makes no network calls.
#
#     python library_integrity_check.py
#     python library_integrity_check.py --artist "Waterparks"
#     python library_integrity_check.py --selftest

# Import necessary modules
import os

from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, ID3NoHeaderError, APIC

from organize_new_music import LIBRARY_DIR, SINGLES_ALBUM, get_cover


# Every problem found on one mp3 file. Never raises - a file that can't be
# read at all is itself reported as a problem, not an exception.
def check_file(path):
    problems = []  # Accumulates every distinct problem found on this one file.

    # Zero-byte (or otherwise unreadable) files are corrupt by definition.
    try:
        size = os.path.getsize(path)
    except OSError:
        problems.append("unreadable (corrupt)")
        size = -1
    if size == 0:
        problems.append("zero-byte file")

    # Missing embedded cover art - reuse organize_new_music's own reader.
    try:
        cover = get_cover(path)
    except Exception:
        problems.append("cover art unreadable (corrupt)")
    else:
        if cover is None:
            problems.append("missing embedded cover art")

    # Malformed or missing ID3 tags, or an artist/title/album tag left blank.
    try:
        tags = EasyID3(path)
    except ID3NoHeaderError:
        problems.append("missing ID3 tags")
    except Exception:
        problems.append("malformed ID3 tags (corrupt)")
    else:
        artist = (tags.get("artist", [""])[0] or "").strip()
        title = (tags.get("title", [""])[0] or "").strip()
        album = (tags.get("album", [""])[0] or "").strip()
        blank = [name for name, value in (("artist", artist), ("title", title), ("album", album)) if not value]
        if blank:
            problems.append(f"missing tag(s): {', '.join(blank)}")

    return problems


# Walk every artist/album folder under LIBRARY_DIR - including Singles, unlike
# find_incomplete_albums.py - and report every mp3 with at least one problem,
# grouped by artist/album. Returns a list of (path, [problems]) tuples so a
# caller (e.g. a future webapp.py route) can use the results directly instead
# of re-parsing printed output.
def scan(artist_filter=None):
    issues = []  # Accumulates (path, [problems]) for every damaged file found.

    # Walk every artist folder, alphabetically.
    for artist in sorted(os.listdir(LIBRARY_DIR)):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        # Skip artists that don't match the requested filter, if one was given.
        if artist_filter and artist.lower() != artist_filter.lower():
            continue

        # Walk every album folder for this artist, alphabetically - Singles included.
        for album in sorted(os.listdir(artist_path)):
            album_path = os.path.join(artist_path, album)
            if not os.path.isdir(album_path):
                continue

            # Check every mp3 in this album folder, alphabetically.
            album_issues = []
            for f in sorted(os.listdir(album_path)):
                if not f.lower().endswith(".mp3"):
                    continue
                path = os.path.join(album_path, f)
                problems = check_file(path)
                if problems:
                    album_issues.append((path, problems))

            # Report this album's damaged files as one group, then record them all.
            if album_issues:
                print(f"{artist} / {album}")
                for path, problems in album_issues:
                    print(f"    {os.path.basename(path)}: {', '.join(problems)}")
                issues.extend(album_issues)

    print(f"\n{len(issues)} file(s) with issues found.")
    return issues


# Build a tiny real mp3 file with the given ID3 tags/cover, for self-test fixtures only.
def _make_track(path, artist=None, title=None, album=None, cover=False):
    # Create the empty file first, then give it a bare ID3 header to write tags/cover into.
    open(path, "wb").close()
    ID3().save(path)

    # Write whichever of artist/title/album were actually given - leave the rest untagged.
    if artist is not None or title is not None or album is not None:
        tags = EasyID3(path)
        if artist is not None:
            tags["artist"] = artist
        if title is not None:
            tags["title"] = title
        if album is not None:
            tags["album"] = album
        tags.save()

    # Attach a fake cover image, same APIC frame shape organize_new_music.set_cover() writes.
    if cover:
        id3 = ID3(path)
        id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=b"fake-cover-bytes"))
        id3.save()


# Run a batch of quick checks on check_file()/scan() against a scratch library.
def _selftest():
    import tempfile
    global LIBRARY_DIR

    # Swap LIBRARY_DIR to a scratch folder for the duration of this test, then restore it.
    real_library_dir = LIBRARY_DIR
    with tempfile.TemporaryDirectory() as tmp:
        LIBRARY_DIR = tmp

        # A fully healthy track - tags and cover both present, nothing to report.
        good_dir = os.path.join(tmp, "Some Artist", "Album One")
        os.makedirs(good_dir)
        good_path = os.path.join(good_dir, "Good Track.mp3")
        _make_track(good_path, artist="Some Artist", title="Good Track", album="Album One", cover=True)
        assert check_file(good_path) == []

        # A zero-byte file - flagged as corrupt, without crashing on the follow-up reads.
        empty_path = os.path.join(good_dir, "Empty Track.mp3")
        open(empty_path, "wb").close()
        assert "zero-byte file" in check_file(empty_path)

        # Tags present but no embedded cover art.
        no_cover_path = os.path.join(good_dir, "No Cover.mp3")
        _make_track(no_cover_path, artist="Some Artist", title="No Cover", album="Album One", cover=False)
        assert check_file(no_cover_path) == ["missing embedded cover art"]

        # Cover present but every tag left blank - in the Singles folder, which must
        # still get scanned (unlike find_incomplete_albums.py, which skips it).
        singles_dir = os.path.join(tmp, "Some Artist", SINGLES_ALBUM)
        os.makedirs(singles_dir)
        no_tags_path = os.path.join(singles_dir, "No Tags.mp3")
        _make_track(no_tags_path, cover=True)
        assert "missing tag(s): artist, title, album" in check_file(no_tags_path)

        # scan() finds every damaged file (and only the damaged ones) and returns
        # matching (path, [problems]) tuples.
        found_paths = {path for path, _ in scan()}
        assert empty_path in found_paths
        assert no_cover_path in found_paths
        assert no_tags_path in found_paths
        assert good_path not in found_paths

        # --artist filtering scopes the scan to just that artist's folder.
        other_dir = os.path.join(tmp, "Other Artist", "Other Album")
        os.makedirs(other_dir)
        _make_track(os.path.join(other_dir, "Other Track.mp3"), cover=False)
        filtered = scan(artist_filter="Some Artist")
        assert all(os.path.join(tmp, "Some Artist") in path for path, _ in filtered)
    LIBRARY_DIR = real_library_dir

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real scan.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--artist", default=None, help="only scan this artist's folder")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        scan(args.artist)
