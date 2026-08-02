# Undo Batch
# SomeRandomStranger123
# 7/25/2026 (batch_id undo(), --list, CLI); 8/1/2026 (also restore a remove_music.py "remove" batch)
# Look back at what organize_new_music.py / fetch_recommendations.py added, and undo a batch you
# don't like (moves those library files to Trash - reversible, nothing is deleted outright). Also
# doubles as the revert for a remove_music.py removal batch (used by the webapp's post-delete
# "Undo" link) - same batch_id, opposite direction: restores files back OUT of Trash to where they
# came from, since remove()'s own log rows already record that.
#
#     python undo_batch.py --list              show recent "added" batches
#     python undo_batch.py 20260725-153000      revert everything "added" (or restore everything
#                                                "removed") in that batch

# Import necessary modules
import os
import shutil
import sys
import tempfile
from collections import defaultdict

import music_log
from organize_new_music import LIBRARY_DIR, TRASH_DIR, unique_path

HELP_TEXT = """Look back at what organize_new_music.py / fetch_recommendations.py added, and undo
a batch you don't like (moves those library files to Trash - reversible, nothing is deleted
outright). Also restores a remove_music.py removal batch back out of Trash, same batch_id,
opposite direction.

    python undo_batch.py --list              show recent "added" batches
    python undo_batch.py 20260725-153000      revert an "added" batch (or restore a "removed"
                                               one) with that id"""  # Printed for -h/--help.


# Walks up from `path` removing now-empty directories, stopping at the
# library root. Without this, reverting the last track in an album/artist
# leaves an empty folder behind - which then shows up as a real (but
# trackless) artist/album in any later library scan, including Navidrone.
def _remove_if_empty(path):
    # Keep climbing and removing empty folders until we hit the library root or a non-empty one.
    while path and os.path.normpath(path) != os.path.normpath(LIBRARY_DIR) and os.path.isdir(path) and not os.listdir(path):
        parent = os.path.dirname(path)
        os.rmdir(path)
        path = parent


# Whether `path`, once resolved through any symlinks, actually lands inside `root` - same
# realpath+commonpath containment idiom webapp.py's _path_within_library uses. Duplicated
# locally rather than imported since webapp.py itself imports undo_batch (importing back
# would be circular), and it's a two-line check, not worth restructuring imports over.
def _path_within(path, root):
    try:
        real_root = os.path.realpath(root)
        return os.path.commonpath([os.path.realpath(path), real_root]) == real_root
    except (OSError, ValueError):
        return False  # different drive/UNC root, or realpath itself failed - definitely not contained


# Whether `batch_id` actually has at least one "removed" row - used by webapp.py to decide
# whether a `?undo_batch=` query param is legit before showing a delete-flavored "Undo"
# banner off it (a stale/crafted id naming an unrelated "added" batch would otherwise still
# show one, and clicking it would revert that unrelated batch instead).
def is_removed_batch(batch_id):
    return any(r["batch_id"] == batch_id and r["stage"] == "remove" and r["status"] == "removed"
               for r in music_log.read_rows())


# Group every logged "added" or "removed" row by batch id, most recent batch first. Pure
# data - no printing - so both the CLI and the web app can consume it.
def get_batches():
    # Pull the "added" (organize) and "removed" (remove) rows out of the full log - the two
    # batch kinds undo() knows how to revert.
    rows = [r for r in music_log.read_rows()
            if (r["stage"] == "organize" and r["status"] == "added")
            or (r["stage"] == "remove" and r["status"] == "removed")]
    if not rows:
        return []

    # Group the rows by batch id.
    by_batch = defaultdict(list)
    for r in rows:
        by_batch[r["batch_id"]].append(r)

    # Build one summary dict per batch, most recent first, tagged with its kind ("organize" or
    # "remove") so callers can label rows differently - a batch is always one kind or the other,
    # never both (every caller mints a fresh batch_id per action), so the first row tells you.
    return [
        {"batch_id": batch_id, "entries": by_batch[batch_id],
         "kind": "remove" if by_batch[batch_id][0]["stage"] == "remove" else "organize"}
        for batch_id in sorted(by_batch, key=lambda b: by_batch[b][0]["timestamp"], reverse=True)
    ]


# Format a batch's "Artist - Title, ... (+N more)" sample string, shown by both the CLI
# (list_batches, right below) and the web app's /undo page.
def format_sample(entries):
    sample = ", ".join(f"{e['artist']} - {e['title']}" for e in entries[:3])
    more = len(entries) - 3
    return sample + (f" (+{more} more)" if more > 0 else "")


# List every logged batch, most recent first, with a short sample of what it added.
def list_batches():
    batches = get_batches()
    if not batches:
        print("No batches logged yet.")
        return

    # Print one summary line per batch.
    for b in batches:
        entries = b["entries"]
        print(f"{b['batch_id']}  |  {entries[0]['timestamp']}  |  {len(entries)} track(s)  |  {format_sample(entries)}")


# Revert one batch, whichever kind it is: an "added" batch (organize_new_music.py /
# fetch_recommendations.py put files INTO the library - see _revert_added, the original
# behavior here) or a "removed" batch (remove_music.py's remove(), called from the webapp's
# Remove tab/quick-delete, moved files OUT to Trash - see _restore_removed). A given batch_id is
# always exactly one kind, never both, since every caller mints a fresh id per action - so
# whichever kind has matching rows is the one to revert.
def undo(batch_id):
    rows = [r for r in music_log.read_rows() if r["batch_id"] == batch_id]
    added_rows = [r for r in rows if r["stage"] == "organize" and r["status"] == "added"]
    removed_rows = [r for r in rows if r["stage"] == "remove" and r["status"] == "removed"]
    if not added_rows and not removed_rows:
        print(f"No 'added' or 'removed' entries found for batch {batch_id}. Try --list.")
        return
    if removed_rows:
        _restore_removed(batch_id, removed_rows)
    else:
        _revert_added(batch_id, added_rows)


# Revert every "added" file from a given batch back to Trash - the original undo() body.
def _revert_added(batch_id, rows):
    reverted = 0  # Count of tracks actually moved to Trash.
    # Move each track from the batch back to Trash, one at a time.
    for r in rows:
        dest_path = r["dest_path"]
        # Skip anything that's already gone (deleted or moved outside this tool).
        if not dest_path or not os.path.exists(dest_path):
            print(f"SKIP (already gone): {r['artist']} - {r['title']}")
            music_log.log_event(batch_id, "undo", "not_found", artist=r["artist"], title=r["title"],
                                 dest_path=dest_path)
            continue

        # Move the file to Trash under a unique name, then clean up the empty album folder.
        os.makedirs(TRASH_DIR, exist_ok=True)
        trashed = unique_path(os.path.join(TRASH_DIR, os.path.basename(dest_path)))
        album_dir = os.path.dirname(dest_path)
        shutil.move(dest_path, trashed)
        _remove_if_empty(album_dir)
        print(f"Reverted: {r['artist']} - {r['title']} -> Trash")
        music_log.log_event(batch_id, "undo", "reverted", artist=r["artist"], title=r["title"],
                             dest_path=trashed, note=f"was {dest_path}")
        reverted += 1

    print(f"\nReverted {reverted}/{len(rows)} track(s) from batch {batch_id} to {TRASH_DIR}.")


# Restore every "removed" file from a given batch back out of Trash to where it came from.
# remove_music.remove() already logs exactly what this needs - dest_path is where the file
# landed in Trash, note is f"was {original_path}", and size is the file's byte size at
# removal time - so restoring is mostly just walking that back, plus the sanity/containment
# checks below before trusting any of it enough to actually move a file.
def _restore_removed(batch_id, rows):
    restored = 0  # Count of files actually moved back into the library.
    for r in rows:
        trash_path = r["dest_path"]
        note = r["note"]
        original_path = note[len("was "):] if note.startswith("was ") else ""
        # Skip anything already gone from Trash (emptied manually) or missing its origin note.
        if not trash_path or not os.path.exists(trash_path) or not original_path:
            print(f"SKIP (already gone): {r['artist']} - {r['album'] or r['title']}")
            music_log.log_event(batch_id, "undo", "not_found", artist=r["artist"], album=r["album"],
                                 title=r["title"], dest_path=trash_path)
            continue

        # log_event truncates note at 300 chars - if it's sitting right at that ceiling,
        # original_path was very likely cut off mid-path, and moving to it would silently
        # write to a broken destination. ponytail: this treats "note is exactly 300 chars"
        # as "truncated", which would also (harmlessly) flag a genuine 300-char path - fine
        # here since the fallback is just a skip, not a crash or a bad move.
        if len(note) == 300:
            print(f"SKIP (path may be truncated in the log): {r['artist']} - {r['album'] or r['title']}")
            music_log.log_event(batch_id, "undo", "skipped", artist=r["artist"], album=r["album"],
                                 title=r["title"], dest_path=trash_path,
                                 note="skipped: original path may be truncated in the log")
            continue

        # Containment: the log is a plain CSV sitting in MUSIC_ROOT, so a hand-edited or
        # corrupted row shouldn't be able to move files to/from anywhere outside Trash/library.
        if not _path_within(trash_path, TRASH_DIR) or not _path_within(original_path, LIBRARY_DIR):
            print(f"SKIP (path outside Trash/library): {r['artist']} - {r['album'] or r['title']}")
            music_log.log_event(batch_id, "undo", "skipped", artist=r["artist"], album=r["album"],
                                 title=r["title"], dest_path=trash_path,
                                 note="skipped: path resolved outside Trash/library")
            continue

        # A Trash filename is only unique against what was already in Trash at removal time -
        # once that slot frees up (an earlier undo, or cleanup_trash.py purging it), a later
        # removal of a different file can land on this exact same path. Compare the logged
        # size (remove_music.remove() logs it on every "removed" row) against what's actually
        # there now before trusting it's still the same file. Old rows with no logged size
        # (blank) can't be checked this way - restore proceeds for those as before.
        logged_size = r.get("size", "")
        if logged_size and str(os.path.getsize(trash_path)) != logged_size:
            print(f"SKIP (Trash slot reused by another file): {r['artist']} - {r['album'] or r['title']}")
            music_log.log_event(
                batch_id, "undo", "skipped", artist=r["artist"], album=r["album"], title=r["title"],
                dest_path=trash_path,
                note="skipped: file at this Trash path no longer matches what was removed (already reused)",
            )
            continue

        # Recreate the album/artist folder if it got cleaned up as empty on removal, then move
        # the file back - under a unique name if something else already occupies that exact path.
        os.makedirs(os.path.dirname(original_path), exist_ok=True)
        restored_path = unique_path(original_path)
        shutil.move(trash_path, restored_path)
        print(f"Restored: {r['artist']} - {r['title'] or r['album']} -> {restored_path}")
        music_log.log_event(batch_id, "undo", "restored", artist=r["artist"], album=r["album"],
                             title=r["title"], dest_path=restored_path, note=f"was {trash_path}")
        restored += 1

    print(f"\nRestored {restored}/{len(rows)} file(s) from batch {batch_id} back to the library.")


# Run a batch of quick checks on the pure sample-formatting logic, plus a real
# file-move round-trip proving undo() actually restores a "remove" batch (not just an
# "added" one) - the whole reason _restore_removed exists.
def _selftest():
    global LIBRARY_DIR, TRASH_DIR

    # Check the "+N more" cutoff kicks in past 3 entries, and stays quiet at or under it.
    entries = [{"artist": "A", "title": "1"}, {"artist": "B", "title": "2"},
               {"artist": "C", "title": "3"}, {"artist": "D", "title": "4"}]
    assert format_sample(entries) == "A - 1, B - 2, C - 3 (+1 more)"
    assert format_sample(entries[:2]) == "A - 1, B - 2"

    # Swap LIBRARY_DIR/TRASH_DIR/music_log.LOG_PATH to scratch locations for the rest of this
    # test - _restore_removed's containment checks (Issue 2) resolve real paths against these
    # globals, so the fake rows below need to actually live under them.
    real_library_dir = LIBRARY_DIR
    real_trash_dir = TRASH_DIR
    real_log_path = music_log.LOG_PATH
    with tempfile.TemporaryDirectory() as tmp:
        LIBRARY_DIR = os.path.join(tmp, "Library")
        TRASH_DIR = os.path.join(tmp, "Trash")
        music_log.LOG_PATH = os.path.join(tmp, "log.csv")
        os.makedirs(TRASH_DIR)

        # "Removed batch" restore round-trip: log a fake remove_music.remove()-style row (dest_path
        # in Trash, note recording the original path) against a scratch log file, then confirm
        # undo() moves the file back to that original path - not the "No 'added' entries found"
        # no-op this used to be before undo() learned to also handle stage="remove" rows.
        original_path = os.path.join(LIBRARY_DIR, "Artist", "Album", "01 Track.mp3")
        os.makedirs(os.path.dirname(original_path))
        trashed_path = os.path.join(TRASH_DIR, "01 Track.mp3")
        with open(trashed_path, "w") as f:
            f.write("fake audio")
        music_log.log_event("batch-remove-test", "remove", "removed", artist="Artist", album="Album",
                             title="01 Track.mp3", dest_path=trashed_path, note=f"was {original_path}",
                             size=os.path.getsize(trashed_path))
        undo("batch-remove-test")
        assert os.path.exists(original_path), "restore didn't move the file back to its original path"
        assert not os.path.exists(trashed_path), "restore left the file behind in Trash"

        # Issue 1 regression: a Trash filename is only unique against what's in Trash at removal
        # time, so a freed slot (here, freed by the undo() just above) can get reused by a later,
        # unrelated removal. Remove file A (batch1, logging its size), undo batch1 (restores A,
        # freeing its Trash path), remove unrelated file B with the same basename into that now-free
        # slot (batch2), then undo batch1 again - a stale/replayed Undo click, exactly what a
        # crafted/stale `?undo_batch=` URL or a re-run `python undo_batch.py <old_batch_id>` would
        # trigger. It must NOT move file B into file A's old folder, and must not crash.
        album_dir_a = os.path.join(LIBRARY_DIR, "ArtistA", "AlbumA")
        os.makedirs(album_dir_a)
        file_a = os.path.join(album_dir_a, "song.mp3")
        with open(file_a, "w") as f:
            f.write("AAAA")  # 4 bytes
        trash_slot = os.path.join(TRASH_DIR, "song.mp3")  # the Trash path both A and B will occupy
        shutil.move(file_a, trash_slot)
        music_log.log_event("batch1", "remove", "removed", artist="ArtistA", album="AlbumA",
                             title="song.mp3", dest_path=trash_slot, note=f"was {file_a}",
                             size=os.path.getsize(trash_slot))
        undo("batch1")  # restores file A, freeing trash_slot again
        assert os.path.exists(file_a)
        assert not os.path.exists(trash_slot)

        album_dir_b = os.path.join(LIBRARY_DIR, "ArtistB", "AlbumB")
        os.makedirs(album_dir_b)
        file_b = os.path.join(album_dir_b, "song.mp3")
        with open(file_b, "w") as f:
            f.write("BBBBBBBBBB")  # 10 bytes - deliberately a different size than file A
        shutil.move(file_b, trash_slot)  # lands on the exact same path file A used to occupy
        music_log.log_event("batch2", "remove", "removed", artist="ArtistB", album="AlbumB",
                             title="song.mp3", dest_path=trash_slot, note=f"was {file_b}",
                             size=os.path.getsize(trash_slot))

        undo("batch1")  # stale replay - must skip, not mis-file file B into file A's old spot
        assert os.path.exists(trash_slot), "file B should still be sitting in Trash, untouched"
        assert sorted(os.listdir(album_dir_a)) == ["song.mp3"], "a mis-filed file landed in file A's folder"
    LIBRARY_DIR = real_library_dir
    TRASH_DIR = real_trash_dir
    music_log.LOG_PATH = real_log_path

    print("All self-tests passed.")


# Entry point - dispatch on the CLI argument (help, --list, --selftest, or a batch id).
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(HELP_TEXT)
    elif sys.argv[1] == "--selftest":
        _selftest()
    elif sys.argv[1] == "--list":
        list_batches()
    else:
        undo(sys.argv[1])
