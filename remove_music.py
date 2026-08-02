# Remove Music
# SomeRandomStranger123
# 7/26/2026
# Removes an artist (or one of their albums, or one specific track within an
# album/Singles) from the library - moves every matching file to Trash, exactly
# like undo_batch.py, nothing is ever hard-deleted. Also offers to blacklist
# the artist so the music-pipeline skill never recommends them again (see
# music_log.add_blacklisted_artist / fill_gaps.py's merged exclusion check).
#
# Logic is split from CLI/print, same as undo_batch.py, so webapp.py's
# /remove tab can call find_matches()/remove()/list_tracks() directly instead
# of shelling out or re-parsing printed text.
#
#     python remove_music.py "Some Artist"                       remove the whole artist
#     python remove_music.py "Some Artist" --album "Some Album"  remove just one album
#     python remove_music.py "Some Artist" --yes --blacklist     no prompts, scripted use
#     python remove_music.py "Some Artist" --yes --no-blacklist
#     python remove_music.py --selftest
#
# Track-level removal (find_matches()/remove()/list_tracks() all take an optional `track`)
# is only reachable through webapp.py's Remove tab for now - nothing in this CLI needs it yet.

# Import necessary modules
import os
import shutil
import sys

import music_log
from artist_info import get_artist_start_year
from mutagen.easyid3 import EasyID3
from organize_new_music import LIBRARY_DIR, TRASH_DIR, unique_path
from undo_batch import _remove_if_empty

HELP_TEXT = """Remove an artist (or one of their albums) from the library - moves every
matching file to Trash, nothing is ever hard-deleted.

    python remove_music.py "Some Artist"                       remove the whole artist
    python remove_music.py "Some Artist" --album "Some Album"   remove just one album
    python remove_music.py "Some Artist" --yes --blacklist      no prompts, scripted use
    python remove_music.py "Some Artist" --yes --no-blacklist"""  # Printed for -h/--help.


# Resolve `artist` (and optionally one `album` of theirs) to the folder actually
# on disk, matching case-insensitively like existing_match()/EXCLUDE_ARTISTS
# already do elsewhere in this project. Returns the real on-disk artist folder
# name, or None if there's no such artist in the library at all.
def _resolve_artist_folder(artist):
    # Bail out immediately if the library folder doesn't even exist yet.
    if not os.path.isdir(LIBRARY_DIR):
        return None
    # Walk every artist folder looking for a case-insensitive name match.
    for name in os.listdir(LIBRARY_DIR):
        if name.lower() == artist.strip().lower() and os.path.isdir(os.path.join(LIBRARY_DIR, name)):
            return name
    return None


# Same case-insensitive resolution, one level down, for an artist's album folder.
def _resolve_album_folder(artist_folder, album):
    artist_path = os.path.join(LIBRARY_DIR, artist_folder)
    # Walk every album folder under this artist looking for a case-insensitive name match.
    for name in os.listdir(artist_path):
        if name.lower() == album.strip().lower() and os.path.isdir(os.path.join(artist_path, name)):
            return name
    return None


# Every mp3 file path that would be removed for this artist (or just this
# album, or just this one track within it, if given). `track` is matched
# case-insensitively against the on-disk filename (as returned by list_tracks()
# below), narrowing the scope down to a single file. Returns [] if the
# artist/album/track doesn't actually exist - never raises, so a caller can
# show "nothing to remove" instead of a crash.
def find_matches(artist, album=None, track=None):
    # Resolve the artist to its real on-disk folder first - nothing to do if it isn't owned at all.
    artist_folder = _resolve_artist_folder(artist)
    if not artist_folder:
        return []

    # Scope the walk to just one album folder if one was given, otherwise the whole artist folder.
    if album:
        album_folder = _resolve_album_folder(artist_folder, album)
        if not album_folder:
            return []
        roots = [os.path.join(LIBRARY_DIR, artist_folder, album_folder)]
    else:
        roots = [os.path.join(LIBRARY_DIR, artist_folder)]

    # Walk every root and collect every mp3 file path found underneath it, further narrowing
    # to one exact filename if `track` was given.
    matches = []
    for root_dir in roots:
        for root, _dirs, files in os.walk(root_dir):
            for f in files:
                if not f.lower().endswith(".mp3"):
                    continue
                if track and f.lower() != track.strip().lower():
                    continue
                matches.append(os.path.join(root, f))
    return matches


# Every track directly inside one album folder for this artist (or the
# Singles catch-all folder, when `album` is organize_new_music.SINGLES_ALBUM) -
# used by webapp.py's Remove tab to let a user drill down to individual
# tracks. Each entry is {"filename": on-disk name, "title": a display name} -
# the title comes from the file's own ID3 "title" tag, same fallback-to-filename
# convention find_incomplete_albums.local_titles() already uses, so a track
# with a plain numbered filename ("07 Track.mp3") still shows a normal-looking
# title on screen. Returns [] if the artist/album doesn't exist, never raises.
def list_tracks(artist, album):
    # Resolve the artist to its real on-disk folder first - nothing to list if it isn't owned at all.
    artist_folder = _resolve_artist_folder(artist)
    if not artist_folder:
        return []
    # Resolve the album (or Singles) folder the same way - nothing to list if it doesn't exist.
    album_folder = _resolve_album_folder(artist_folder, album)
    if not album_folder:
        return []

    # Walk every mp3 directly in the album folder, alphabetically, deriving a display title for each.
    album_path = os.path.join(LIBRARY_DIR, artist_folder, album_folder)
    tracks = []
    for f in sorted(os.listdir(album_path)):
        if not f.lower().endswith(".mp3"):
            continue
        try:
            title = EasyID3(os.path.join(album_path, f)).get("title", [os.path.splitext(f)[0]])[0]
        except Exception:
            title = os.path.splitext(f)[0]  # unreadable/malformed tags - filename is still a fine display name
        tracks.append({"filename": f, "title": title})
    return tracks


# Move every file in `matches` to Trash, cleaning up now-empty album/artist
# folders behind it, and log one "remove"/"removed" row per file. Returns the
# count actually moved. Files already gone (e.g. removed outside this tool,
# or already moved by an earlier overlapping call in the same batch) are
# skipped, not treated as an error.
def remove(artist, album=None, track=None, batch_id=None):
    # Find every file that needs to move before touching anything on disk.
    matches = find_matches(artist, album, track)
    if not matches:
        return 0

    # Mint a batch id if the caller didn't supply a shared one, and make sure Trash exists.
    batch_id = batch_id or music_log.new_batch_id()
    os.makedirs(TRASH_DIR, exist_ok=True)

    # Move each matched file to Trash one at a time, logging and cleaning up as we go.
    removed = 0
    for path in matches:
        # Skip anything already gone (removed outside this tool since find_matches ran).
        if not os.path.exists(path):
            continue
        trashed = unique_path(os.path.join(TRASH_DIR, os.path.basename(path)))
        size = os.path.getsize(path)  # logged so undo_batch.py can catch a reused Trash filename later.
        album_dir = os.path.dirname(path)
        shutil.move(path, trashed)
        _remove_if_empty(album_dir)  # clean up the now-empty album folder...
        _remove_if_empty(os.path.dirname(album_dir))  # ...and the artist folder, if it's empty too
        music_log.log_event(batch_id, "remove", "removed", artist=artist, album=album or "",
                             title=track or "", dest_path=trashed, note=f"was {path}", size=size)
        removed += 1
    return removed


# Ask a single y/n question at the terminal, defaulting to No on a blank/EOF answer.
def _confirm(prompt):
    try:
        return input(f"{prompt} [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


# Interactive CLI flow: show what would move to Trash (plus the artist's
# debut year, if MusicBrainz has one), confirm, remove, then separately ask
# about blacklisting. `force`/`blacklist_flag` (True/False/None) skip either
# prompt for scripted/webapp use - None means "ask interactively".
def run(artist, album=None, force=None, blacklist_flag=None):
    # Find what would actually be removed before asking anything - bail out early if nothing matches.
    matches = find_matches(artist, album)
    if not matches:
        target = f"{artist} / {album}" if album else artist
        print(f"Nothing found for {target!r} in the library.")
        return

    # Look up the artist's debut year and print the removal preview.
    year = get_artist_start_year(artist)
    era = f"active since {year}" if year else "debut year unknown"
    target = f"{artist} - {album}" if album else artist
    print(f"{target} ({era})")
    print(f"{len(matches)} file(s) will move to Trash:")
    for path in matches[:10]:
        print(f"  {path}")
    if len(matches) > 10:
        print(f"  ... and {len(matches) - 10} more")

    # Confirm the removal itself (or trust the --yes flag) before touching any files.
    proceed = force if force is not None else _confirm("Proceed?")
    if not proceed:
        print("Cancelled - nothing removed.")
        return

    # Actually move the files to Trash.
    removed = remove(artist, album)
    print(f"Removed {removed}/{len(matches)} file(s) to Trash.")

    # Ask separately about blacklisting - a different decision from the removal itself.
    should_blacklist = blacklist_flag if blacklist_flag is not None else _confirm(
        "Also stop recommending this artist in future runs?"
    )
    if should_blacklist:
        music_log.add_blacklisted_artist(artist)
        print(f"Blacklisted: {artist}")


# Run a handful of quick checks on the pure matching logic against a scratch library.
# Also exercises an actual remove() call (track-scoped), so TRASH_DIR and music_log's
# LOG_PATH are swapped to scratch locations too for the duration - otherwise that one
# real file-move/log-write would land in the user's real Trash folder and log CSV.
def _selftest():
    import tempfile
    global LIBRARY_DIR, TRASH_DIR

    # Swap LIBRARY_DIR/TRASH_DIR/music_log.LOG_PATH to scratch locations for the duration
    # of this test, then restore all three.
    real_library_dir = LIBRARY_DIR
    real_trash_dir = TRASH_DIR
    real_log_path = music_log.LOG_PATH
    with tempfile.TemporaryDirectory() as tmp:
        LIBRARY_DIR = os.path.join(tmp, "Library")
        TRASH_DIR = os.path.join(tmp, "Trash")
        music_log.LOG_PATH = os.path.join(tmp, "log.csv")
        os.makedirs(LIBRARY_DIR)
        # Build a fake artist with one album track and one Singles track.
        os.makedirs(os.path.join(LIBRARY_DIR, "Some Artist", "Album One"))
        os.makedirs(os.path.join(LIBRARY_DIR, "Some Artist", "Singles"))
        with open(os.path.join(LIBRARY_DIR, "Some Artist", "Album One", "Track 1.mp3"), "w") as f:
            f.write("x")
        with open(os.path.join(LIBRARY_DIR, "Some Artist", "Singles", "Track 2.mp3"), "w") as f:
            f.write("x")

        # Case-insensitive artist match finds every mp3 across both album folders.
        assert len(find_matches("some artist")) == 2
        # Scoping to one album only finds that album's file.
        assert len(find_matches("Some Artist", album="Album One")) == 1
        # A nonexistent artist/album returns an empty list, not an error.
        assert find_matches("Nobody Here") == []
        assert find_matches("Some Artist", album="No Such Album") == []

        # list_tracks() lists exactly what's in one album folder, deriving a display title
        # from the filename (no ID3 "title" tag on these scratch files, so it falls back).
        tracks = list_tracks("Some Artist", "Album One")
        assert [t["filename"] for t in tracks] == ["Track 1.mp3"]
        assert tracks[0]["title"] == "Track 1"
        # Singles is just another album folder as far as list_tracks() is concerned.
        assert [t["filename"] for t in list_tracks("Some Artist", "Singles")] == ["Track 2.mp3"]
        # A nonexistent artist/album returns an empty list, not an error.
        assert list_tracks("Nobody Here", "Album One") == []
        assert list_tracks("Some Artist", "No Such Album") == []

        # Scoping find_matches()/remove() down to one track only touches that single file.
        assert len(find_matches("Some Artist", album="Album One", track="Track 1.mp3")) == 1
        assert find_matches("Some Artist", album="Album One", track="No Such Track.mp3") == []
        removed = remove("Some Artist", album="Album One", track="Track 1.mp3")
        assert removed == 1
        # The album folder (now empty) was cleaned up, but the artist's other track survived.
        assert not os.path.exists(os.path.join(LIBRARY_DIR, "Some Artist", "Album One"))
        assert os.path.exists(os.path.join(LIBRARY_DIR, "Some Artist", "Singles", "Track 2.mp3"))
        # The file actually landed in the (scratch) Trash folder, not just vanished.
        assert len(os.listdir(TRASH_DIR)) == 1
    LIBRARY_DIR = real_library_dir
    TRASH_DIR = real_trash_dir
    music_log.LOG_PATH = real_log_path

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real removal flow.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(HELP_TEXT)
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        import argparse
        # Set up the CLI flags: which artist/album, and whether to skip either confirmation prompt.
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("artist")
        parser.add_argument("--album", default=None)
        parser.add_argument("--yes", action="store_true", help="skip the removal confirmation prompt")
        # --blacklist and --no-blacklist are mutually exclusive - only one answer makes sense.
        blacklist_group = parser.add_mutually_exclusive_group()
        blacklist_group.add_argument("--blacklist", action="store_true", help="skip the blacklist prompt, answer yes")
        blacklist_group.add_argument("--no-blacklist", action="store_true", help="skip the blacklist prompt, answer no")
        args = parser.parse_args()

        # Translate the two blacklist flags into a single True/False/None (ask) value.
        blacklist_flag = True if args.blacklist else (False if args.no_blacklist else None)
        run(args.artist, args.album, force=(True if args.yes else None), blacklist_flag=blacklist_flag)
