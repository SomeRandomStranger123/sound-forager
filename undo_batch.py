# Undo Batch
# SomeRandomStranger123
# 7/25/2026
# Look back at what organize_new_music.py / fetch_recommendations.py added, and
# undo a batch you don't like (moves those library files to Trash - reversible,
# nothing is deleted outright).
#
#     python undo_batch.py --list              show recent batches
#     python undo_batch.py 20260725-153000      revert everything "added" in that batch

# Import necessary modules
import os
import shutil
import sys
from collections import defaultdict

import music_log
from organize_new_music import LIBRARY_DIR, TRASH_DIR, unique_path

HELP_TEXT = """Look back at what organize_new_music.py / fetch_recommendations.py added, and
undo a batch you don't like (moves those library files to Trash - reversible,
nothing is deleted outright).

    python undo_batch.py --list              show recent batches
    python undo_batch.py 20260725-153000      revert everything "added" in that batch"""  # Printed for -h/--help.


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


# Group every logged "added" row by batch id, most recent batch first. Pure
# data - no printing - so both the CLI and the web app can consume it.
def get_batches():
    # Pull only the "added" rows out of the full log.
    rows = [r for r in music_log.read_rows() if r["stage"] == "organize" and r["status"] == "added"]
    if not rows:
        return []

    # Group the rows by batch id.
    by_batch = defaultdict(list)
    for r in rows:
        by_batch[r["batch_id"]].append(r)

    # Build one summary dict per batch, most recent first.
    return [
        {"batch_id": batch_id, "entries": by_batch[batch_id]}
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


# Revert every "added" file from a given batch id back to Trash.
def undo(batch_id):
    # Find only this batch's "added" rows.
    rows = [
        r for r in music_log.read_rows()
        if r["stage"] == "organize" and r["status"] == "added" and r["batch_id"] == batch_id
    ]
    if not rows:
        print(f"No 'added' entries found for batch {batch_id}. Try --list.")
        return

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


# Run a batch of quick checks on the pure sample-formatting logic.
def _selftest():
    # Check the "+N more" cutoff kicks in past 3 entries, and stays quiet at or under it.
    entries = [{"artist": "A", "title": "1"}, {"artist": "B", "title": "2"},
               {"artist": "C", "title": "3"}, {"artist": "D", "title": "4"}]
    assert format_sample(entries) == "A - 1, B - 2, C - 3 (+1 more)"
    assert format_sample(entries[:2]) == "A - 1, B - 2"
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
