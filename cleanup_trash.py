# Cleanup Trash
# SomeRandomStranger123
# 7/26/2026
# Permanently deletes files sitting in the configured Trash folder (TRASH_DIR,
# see config.py) older than a cutoff. Trash is a safety net for
# organize_new_music.py's duplicate handling and undo_batch.py's reverts, not
# permanent storage - without this it grows forever.
#
# Defaults to a dry run - lists what WOULD be deleted without touching
# anything. Pass --yes to actually delete. Unlike everywhere else in this
# project, this really does permanently delete files - that's the whole
# point of the script, so run it deliberately.
#
#     python cleanup_trash.py                     dry run, 30-day cutoff
#     python cleanup_trash.py --days 14 --yes      actually delete anything older than 14 days

# Import necessary modules
import argparse
import os
import time

from config import TRASH_DIR

DEFAULT_DAYS = 30  # Default cutoff age, in days, for --days.


# Every file under trash_dir whose modified time is older than `days` days ago.
def find_old_files(trash_dir, days):
    if not os.path.isdir(trash_dir):
        return []
    cutoff = time.time() - days * 86400
    old = []
    # Walk every file at any depth under Trash, checking its age against the cutoff.
    for root, _, files in os.walk(trash_dir):
        for fname in files:
            path = os.path.join(root, fname)
            try:
                if os.path.getmtime(path) < cutoff:
                    old.append(path)
            except OSError:
                continue
    return old


# Remove any now-empty subfolders left behind after deleting their contents.
def _remove_empty_dirs(trash_dir):
    # Walk bottom-up so a folder's children are handled before the folder itself.
    for root, dirs, files in os.walk(trash_dir, topdown=False):
        if root == trash_dir:
            continue
        if not dirs and not files:
            try:
                os.rmdir(root)
            except OSError:
                pass


# List (or, with confirm=True, actually delete) everything in Trash older than `days`.
def main(days, confirm):
    old_files = find_old_files(TRASH_DIR, days)
    if not old_files:
        print(f"Nothing in {TRASH_DIR} is older than {days} day(s).")
        return

    # Dry run by default - show what would go, touch nothing.
    if not confirm:
        print(f"Would permanently delete {len(old_files)} file(s) older than {days} day(s) from {TRASH_DIR}:")
        for path in old_files:
            print(f"  {path}")
        print("\nRe-run with --yes to actually delete. Nothing was touched.")
        return

    # Actually delete, one file at a time, tallying failures separately from successes.
    deleted = 0
    for path in old_files:
        try:
            os.remove(path)
            deleted += 1
        except OSError as e:
            print(f"FAILED to delete {path}: {e}")
    _remove_empty_dirs(TRASH_DIR)
    print(f"Permanently deleted {deleted}/{len(old_files)} file(s) from {TRASH_DIR}.")


# Entry point - parse CLI args and run.
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS,
                         help=f"delete anything older than this many days (default {DEFAULT_DAYS})")
    parser.add_argument("--yes", action="store_true", help="actually delete instead of a dry run")
    args = parser.parse_args()
    main(args.days, args.yes)
