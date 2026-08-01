# Blacklist Manager
# SomeRandomStranger123
# 7/30/2026
# Lists and un-blacklists artists - remove_music.py can only add to blacklist.csv
# (via music_log.add_blacklisted_artist), nothing until now read it back for
# humans or reversed an entry. This is that missing read/undo side.
#
# Logic is split from CLI/print, same as remove_music.py, so a future caller
# can call list_blacklisted()/remove_artist() directly instead of shelling out.
#
#     python blacklist_manager.py --list                  show every blacklisted artist
#     python blacklist_manager.py --remove "Some Artist"   un-blacklist one artist
#     python blacklist_manager.py --remove "Some Artist" --yes   no prompt, scripted use
#     python blacklist_manager.py --selftest

# Import necessary modules
import sys
from datetime import datetime

import music_log

HELP_TEXT = """Lists and un-blacklists artists - the read/undo side of
music_log.add_blacklisted_artist (see remove_music.py's --blacklist flag).

    python blacklist_manager.py --list                  show every blacklisted artist
    python blacklist_manager.py --remove "Some Artist"   un-blacklist one artist
    python blacklist_manager.py --remove "Some Artist" --yes   no prompt, scripted use"""  # Printed for -h/--help.


# Collapse the raw (possibly repeated) blacklist rows down to one entry per
# distinct artist - original casing preserved from whichever row has the
# earliest timestamp - sorted alphabetically. Shared by --list and by
# --remove's name resolution below.
def _blacklist_summary():
    earliest = {}  # lower-case artist -> (original casing, earliest timestamp) seen so far
    # Walk every raw blacklist row, keeping only the earliest-timestamped one per artist.
    for row in music_log.read_blacklist_rows():
        artist = row["artist"].strip()  # Original-casing artist name for this row.
        if not artist:
            continue  # Skip any blank artist field.
        key = artist.lower()  # Case-insensitive dedup key.
        ts = row["timestamp"]  # This row's timestamp string, ISO format so it sorts lexically.
        # Only overwrite if this row is blank so far, or older than what's already stored.
        if key not in earliest or ts < earliest[key][1]:
            earliest[key] = (artist, ts)
    # Sort the deduped entries alphabetically by artist name (case-insensitive).
    return sorted(earliest.values(), key=lambda pair: pair[0].lower())


# Resolve `artist` case-insensitively against currently-blacklisted artists,
# same approach as remove_music.py's _resolve_artist_folder just against
# blacklist entries instead of library folders. Returns the original-casing
# name on file, or None if that artist isn't currently blacklisted.
def _resolve_blacklisted_artist(artist):
    target = artist.strip().lower()  # Name to match against, lowercased for comparison.
    # Walk every raw blacklist row looking for a case-insensitive artist match.
    for row in music_log.read_blacklist_rows():
        if row["artist"].strip().lower() == target:
            return row["artist"].strip()  # Return the original on-file casing, not the search term.
    return None


# Print every distinct blacklisted artist, alphabetically, with the date it
# was first blacklisted.
def list_blacklisted():
    summary = _blacklist_summary()  # Deduped (artist, earliest timestamp) pairs, alphabetical.
    # Bail out with a friendly message if nothing's blacklisted at all.
    if not summary:
        print("No artists are currently blacklisted.")
        return
    # Print one line per artist, with the earliest blacklist date formatted M/D/YYYY.
    for artist, ts in summary:
        dt = datetime.fromisoformat(ts)  # Parse the stored ISO timestamp back into a datetime.
        print(f"{artist} (blacklisted {dt.month}/{dt.day}/{dt.year})")


# Ask a single y/n question at the terminal, defaulting to No on a blank/EOF answer.
def _confirm(prompt):
    try:
        return input(f"{prompt} [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


# Interactive CLI flow: resolve the artist against current blacklist entries,
# confirm, then remove. `force` (True/False/None) skips the prompt for
# scripted use - None means "ask interactively".
def remove_artist(artist, force=None):
    # Resolve the given name to an actual on-file blacklist entry before asking anything.
    resolved = _resolve_blacklisted_artist(artist)
    if not resolved:
        print(f"{artist!r} is not currently blacklisted.")
        return

    # Confirm the removal (or trust the --yes flag) before touching the file.
    proceed = force if force is not None else _confirm(f"Remove {resolved!r} from the blacklist?")
    if not proceed:
        print("Cancelled - nothing removed.")
        return

    # Actually rewrite the blacklist file with this artist's rows dropped.
    removed = music_log.remove_blacklisted_artist(resolved)
    if removed:
        print(f"Removed from blacklist: {resolved}")
    else:
        print(f"{resolved!r} was not found in the blacklist.")


# Run a handful of quick checks on the list/remove logic against a scratch blacklist file.
def _selftest():
    import os
    import tempfile

    # Swap BLACKLIST_PATH to a scratch file for the duration of this test, then restore it.
    real_path = music_log.BLACKLIST_PATH
    with tempfile.TemporaryDirectory() as tmp:
        music_log.BLACKLIST_PATH = os.path.join(tmp, "blacklist.csv")

        # Nothing blacklisted yet - --list has nothing to show, --remove finds nothing.
        assert _blacklist_summary() == []
        assert _resolve_blacklisted_artist("Blue October") is None

        # Blacklist the same artist twice (different casing) plus one other artist.
        music_log.add_blacklisted_artist("Blue October")
        music_log.add_blacklisted_artist("blue october")
        music_log.add_blacklisted_artist("Some Other Artist")

        # Summary dedupes case-insensitively, keeps original casing, sorted alphabetically.
        summary = _blacklist_summary()
        assert [artist for artist, _ts in summary] == ["Blue October", "Some Other Artist"]

        # Resolution is case-insensitive and returns the on-file casing.
        assert _resolve_blacklisted_artist("BLUE OCTOBER") == "Blue October"
        assert _resolve_blacklisted_artist("Nobody Here") is None

        # Removing an unblacklisted artist changes nothing.
        assert music_log.remove_blacklisted_artist("Nobody Here") is False
        assert len(music_log.read_blacklist_rows()) == 3

        # Removing "blue october" drops both of its rows (both casings), keeps the other artist.
        assert music_log.remove_blacklisted_artist("blue october") is True
        remaining = music_log.read_blacklist_rows()
        assert len(remaining) == 1
        assert remaining[0]["artist"] == "Some Other Artist"
        assert _resolve_blacklisted_artist("Blue October") is None

        # A header row survives even once every artist has been removed.
        assert music_log.remove_blacklisted_artist("Some Other Artist") is True
        assert music_log.read_blacklist_rows() == []
        with open(music_log.BLACKLIST_PATH, newline="", encoding="utf-8") as f:
            assert f.readline().strip() == ",".join(music_log.BLACKLIST_FIELDS)
    music_log.BLACKLIST_PATH = real_path

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real list/remove flow.
if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(HELP_TEXT)
    elif sys.argv[1] == "--selftest":
        _selftest()
    else:
        import argparse
        # Set up the CLI flags: --list and --remove are mutually exclusive actions.
        parser = argparse.ArgumentParser(add_help=False)
        action_group = parser.add_mutually_exclusive_group(required=True)
        action_group.add_argument("--list", action="store_true", help="show every blacklisted artist")
        action_group.add_argument("--remove", metavar="ARTIST", help="un-blacklist one artist")
        parser.add_argument("--yes", action="store_true", help="skip the removal confirmation prompt")
        args = parser.parse_args()

        # Dispatch to whichever action flag was actually passed.
        if args.list:
            list_blacklisted()
        else:
            remove_artist(args.remove, force=(True if args.yes else None))
