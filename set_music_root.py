# Set Music Root
# SomeRandomStranger123
# 7/26/2026
# One-time (or whenever-you-move-drives) setup: sets MUSIC_ROOT as a
# persistent Windows user environment variable, so you don't have to run
# `[Environment]::SetEnvironmentVariable` by hand. Covers the common case of
# pointing the whole layout at one folder - if you need to override just one
# piece (MUSIC_LIBRARY_DIR, etc.), set that one yourself; see config.py.
#
# Run this yourself, in your own terminal, then open a new terminal (or
# restart Claude Code) so the new MUSIC_ROOT value is picked up - existing
# terminal sessions won't see it until then.
#
#     python set_music_root.py D:\Music
#     python set_music_root.py             (prompts for the path instead)

# Import necessary modules
import os
import sys

from config import _setx


# Set MUSIC_ROOT to `path` (prompting for it first if not given) and confirm.
def main(path=None):
    # Prompt for the path if it wasn't passed on the command line.
    path = (path or input("Music root folder (e.g. D:\\Music): ")).strip()

    # Bail out if nothing was entered - don't save a blank override.
    if not path:
        print("No path given. Nothing was saved.")
        sys.exit(1)

    # Warn, but don't block, if the folder doesn't exist yet - config.py's
    # consumers create subfolders on demand, so a not-yet-existing drop
    # target is normal (e.g. a new external drive you're about to set up).
    if not os.path.isdir(path):
        print(f"Note: {path!r} doesn't exist yet - it'll be used as given anyway.")

    # Save the path as a persistent Windows user environment variable.
    _setx("MUSIC_ROOT", path)
    print(f"\nSaved: MUSIC_ROOT -> {path} (persistent user environment variable)")
    print("Open a new terminal (or restart Claude Code) before running other scripts.")


# Entry point - use the CLI arg if one was given, otherwise prompt for it.
if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
