# Library Integrity Checker
# SomeRandomStranger123
# 7/30/2026
# Scans every mp3 already sitting in OrganizedMusic for damage - zero-byte or
# corrupt files, missing embedded cover art, and malformed or missing ID3
# tags. find_incomplete_albums.py only checks for tracks you don't have yet;
# this checks the ones you already own. scan()/check_file() are read-only -
# never move, delete, or rewrite a file, and make no network calls. repair()/
# repair_file() do write files and call the iTunes Search API, but only to
# fill in whatever's currently blank (missing cover art, missing/blank
# artist-title-album tags) - never touching a tag or cover that's already
# set, and never touched at all for anything flagged as corrupt data (see
# _NOT_FIXABLE).
#
#     python library_integrity_check.py
#     python library_integrity_check.py --artist "Waterparks"
#     python library_integrity_check.py --selftest

# Import necessary modules
import json
import os
import threading

from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, ID3NoHeaderError, APIC

import config
import organize_new_music
from organize_new_music import LIBRARY_DIR, SINGLES_ALBUM, get_cover

# Problem strings that mean the binary data itself (audio or embedded art) is bad, not just
# missing - there's no safe source to regenerate those from, so repair_file() never touches them.
_NOT_FIXABLE = {"zero-byte file", "unreadable (corrupt)", "cover art unreadable (corrupt)", "malformed ID3 tags (corrupt)"}

# Persistent "last scan's results" cache (config.INTEGRITY_CACHE_PATH), same on-disk JSON pattern
# music_age.py/music_quality.py use - lets webapp.py's Library page show "this artist/album has an
# integrity issue" on every page load without re-scanning the whole library inline. Only ever
# written by record_scan_results() below (called once a full, unfiltered scan() job finishes -
# see webapp.py's /library/check-integrity), and it's a full replace each time, not a merge: the
# cache always reflects exactly the most recent scan, so a fixed file stops being flagged the next
# time someone re-runs the scan instead of staying flagged forever.
_result_cache = None  # Lazily-loaded singleton: {"artists": [name.lower(), ...], "albums": ["artist|||album", ...]}.
_result_cache_lock = threading.Lock()  # Guards every read-modify-write of _result_cache/the on-disk file.


# Lowercase, strip whitespace - same normalization idea music_age.py's _normalize uses.
def _normalize(text):
    return (text or "").strip().lower()


# Build the on-disk cache's lookup key for one artist/album pair.
def _album_key(artist, album):
    return f"{_normalize(artist)}|||{_normalize(album)}"


# Load the persistent results cache off disk the first time it's needed - same "missing/corrupt
# file just means starting fresh, never crash" contract as music_age.py's _load_cache.
def _load_result_cache():
    global _result_cache
    if _result_cache is not None:
        return _result_cache
    _result_cache = {"artists": [], "albums": []}
    if os.path.exists(config.INTEGRITY_CACHE_PATH):
        try:
            with open(config.INTEGRITY_CACHE_PATH, encoding="utf-8") as f:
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
    os.makedirs(os.path.dirname(config.INTEGRITY_CACHE_PATH) or ".", exist_ok=True)
    tmp_path = config.INTEGRITY_CACHE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(_result_cache, f, indent=2, sort_keys=True)
    os.replace(tmp_path, config.INTEGRITY_CACHE_PATH)


# Persist one full scan()'s worth of (path, [problems]) results to disk, keyed by artist and by
# artist/album - a full replace of whatever was cached before, not a merge (see the cache's own
# docstring above for why). Meant to be called once a full, unfiltered scan() job finishes (see
# webapp.py's /library/check-integrity) - never from a --artist-filtered scan, which would
# otherwise wipe out every other artist's still-valid flags.
def record_scan_results(issues):
    artists, albums = set(), set()
    # Derive each flagged file's artist/album from its path, relative to the library root.
    for path, _problems in issues:
        rel = os.path.relpath(path, LIBRARY_DIR)
        parts = rel.split(os.sep)
        if len(parts) >= 2:
            artist, album = parts[0], parts[1]
            artists.add(_normalize(artist))
            albums.add(_album_key(artist, album))
    global _result_cache
    with _result_cache_lock:
        _result_cache = {"artists": sorted(artists), "albums": sorted(albums)}
        _save_result_cache()


# Cache-only "does this artist have a flagged file, per the last scan" check - never re-scans,
# safe to call on every Library page load. False both when nothing's been scanned yet and when
# the last scan found nothing wrong with this artist.
def artist_has_issue(artist_name):
    with _result_cache_lock:
        cache = _load_result_cache()
    return _normalize(artist_name) in cache["artists"]


# Same idea as artist_has_issue, scoped to one artist/album pair.
def album_has_issue(artist_name, album_name):
    with _result_cache_lock:
        cache = _load_result_cache()
    return _album_key(artist_name, album_name) in cache["albums"]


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


# Additive-only: fill in whatever's blank/missing on one already-flagged file - a cover pulled
# from iTunes, or an artist/title/album tag inferred from its folder names/filename - never
# touching a tag or cover that already has a value. See write_album_year_if_missing in
# organize_new_music.py for the same additive-only contract. A file whose problems include a
# corrupt/zero-byte flag is left alone entirely: there's no safe source to regenerate real audio
# data from, so tagging a broken file wouldn't accomplish anything. Returns a list of short
# labels for whatever actually got fixed, e.g. ["embedded cover art", "artist tag"].
def repair_file(path, problems):
    if any(p in _NOT_FIXABLE for p in problems):
        return []

    fixed = []  # Accumulates a label for each thing actually written to this file.
    artist_folder = os.path.basename(os.path.dirname(os.path.dirname(path)))
    album_folder = os.path.basename(os.path.dirname(path))
    title_guess = os.path.splitext(os.path.basename(path))[0]

    # Missing cover art - look it up on iTunes and embed it, unless nothing was found there either.
    if "missing embedded cover art" in problems and organize_new_music.get_cover(path) is None:
        if album_folder == SINGLES_ALBUM:
            term, entity = title_guess, "song"
        else:
            term, entity = album_folder, "album"
        art = organize_new_music.fetch_cover_art(artist_folder, term, entity)
        if art:
            mime, data = art
            organize_new_music.set_cover(path, mime, data)
            fixed.append("embedded cover art")

    # Missing or blank artist/title/album tags - infer them from the folder names and filename,
    # writing only whichever of the three is currently blank (Singles has no real album name).
    if "missing ID3 tags" in problems or any(p.startswith("missing tag(s)") for p in problems):
        tags = organize_new_music.read_tags(path)
        changed = False
        if not (tags.get("artist", [""])[0] or "").strip():
            tags["artist"] = artist_folder
            fixed.append("artist tag")
            changed = True
        if not (tags.get("title", [""])[0] or "").strip():
            tags["title"] = title_guess
            fixed.append("title tag")
            changed = True
        if album_folder != SINGLES_ALBUM and not (tags.get("album", [""])[0] or "").strip():
            tags["album"] = album_folder
            fixed.append("album tag")
            changed = True
        if changed:
            tags.save()

    return fixed


# Run repair_file() over a list of (path, [problems]) tuples - the same shape scan() returns, or
# a filtered subset of it - printing one line per file with whatever got fixed, same
# print-for-the-job-log convention scan() uses. Returns how many files were actually changed.
def repair(paths_and_problems):
    touched = 0  # How many files had at least one thing actually fixed.
    for path, problems in paths_and_problems:
        # One file erroring out (renamed/removed since the scan, locked by another process,
        # etc.) shouldn't take the rest of the batch down with it - report it and keep going.
        try:
            fixed = repair_file(path, problems)
        except Exception as e:
            print(f"{os.path.basename(path)}: ERROR - {e}")
            continue
        if fixed:
            touched += 1
            print(f"{os.path.basename(path)}: fixed {', '.join(fixed)}")
        else:
            print(f"{os.path.basename(path)}: nothing fixable")
    print(f"\n{touched} file(s) repaired.")
    return touched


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

        # repair_file() fills in blank artist/title/album tags from the Singles folder/filename,
        # without touching the cover art that file already has.
        real_fetch_cover_art = organize_new_music.fetch_cover_art
        organize_new_music.fetch_cover_art = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not fetch cover art - one is already embedded"))
        try:
            fixed = repair_file(no_tags_path, check_file(no_tags_path))
        finally:
            organize_new_music.fetch_cover_art = real_fetch_cover_art
        assert set(fixed) == {"artist tag", "title tag"}  # Singles folder has no real album name to fill in.
        tags = EasyID3(no_tags_path)
        assert tags["artist"][0] == "Some Artist"
        assert tags["title"][0] == "No Tags"
        assert "album" not in tags  # Singles folder has no real album name to fill in.

        # A zero-byte file is left completely alone - there's no real audio to attach tags to.
        assert repair_file(empty_path, check_file(empty_path)) == []

        # repair_file() doesn't crash on a genuinely missing cover, but stubbing
        # fetch_cover_art (no real HTTP in a selftest) to "nothing found" so it stays offline.
        organize_new_music.fetch_cover_art = lambda *a, **k: None
        try:
            assert repair_file(no_cover_path, check_file(no_cover_path)) == []
        finally:
            organize_new_music.fetch_cover_art = real_fetch_cover_art

        # record_scan_results/artist_has_issue/album_has_issue: cache round-trip against a scratch
        # cache file AND a small, self-contained library (so the surrounding fixtures' pre-existing
        # issues above don't complicate reasoning about which artist is/isn't flagged) - same
        # swap-and-restore convention music_age.py's own selftest uses for its own cache file.
        global _result_cache
        real_cache_path, real_result_cache = config.INTEGRITY_CACHE_PATH, _result_cache
        with tempfile.TemporaryDirectory() as cache_tmp:
            config.INTEGRITY_CACHE_PATH = os.path.join(cache_tmp, "integrity_cache.json")
            _result_cache = None

            with tempfile.TemporaryDirectory() as mini_tmp:
                LIBRARY_DIR = mini_tmp
                broken_dir = os.path.join(mini_tmp, "Broken Artist", "Broken Album")
                clean_dir = os.path.join(mini_tmp, "Clean Artist", "Clean Album")
                os.makedirs(broken_dir)
                os.makedirs(clean_dir)
                broken_path = os.path.join(broken_dir, "Broken.mp3")
                open(broken_path, "wb").close()  # zero-byte -> flagged
                _make_track(os.path.join(clean_dir, "Fine.mp3"), artist="Clean Artist", title="Fine", album="Clean Album", cover=True)

                # Nothing scanned yet - cache-only accessors return False without creating a file.
                assert artist_has_issue("Broken Artist") is False
                assert album_has_issue("Broken Artist", "Broken Album") is False

                record_scan_results(scan())
                assert artist_has_issue("Broken Artist") is True   # case-normalized lookup too
                assert artist_has_issue("broken artist") is True
                assert album_has_issue("Broken Artist", "Broken Album") is True
                assert artist_has_issue("Clean Artist") is False
                assert album_has_issue("Broken Artist", "Nonexistent Album") is False

                # A fresh scan of a now-healthy library fully replaces the old results, not merges -
                # a previously-flagged artist with no more issues must stop being flagged.
                os.remove(broken_path)
                record_scan_results(scan())
                assert artist_has_issue("Broken Artist") is False
                assert album_has_issue("Broken Artist", "Broken Album") is False

        config.INTEGRITY_CACHE_PATH = real_cache_path
        _result_cache = real_result_cache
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
