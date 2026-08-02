# Music Pipeline Configuration
# SomeRandomStranger123
# 7/25/2026
# Central place every script reads its folder/file locations from, so the
# repo doesn't hardcode one person's drive layout. Every path defaults to
# somewhere under MUSIC_ROOT, and MUSIC_ROOT itself defaults to a "Music"
# folder in the current user's home directory. Override any of these with
# environment variables to point at your own layout - set just MUSIC_ROOT
# to move everything at once, or set an individual one to move just that
# piece:
#
#     MUSIC_ROOT=D:\Music                          overrides every path below at once
#     MUSIC_LIBRARY_DIR=D:\Music\OrganizedMusic     overrides just the library
#     MUSIC_INCOMING_DIR=D:\Music\Incoming          overrides just the Incoming drop zone
#     MUSIC_TRASH_DIR=D:\Music\Trash                overrides just the Trash folder
#     MUSIC_LOG_PATH=D:\Music\discovery_log.csv     overrides just the track log
#     MUSIC_AGENT_LOG_PATH=D:\Music\agent_usage.csv overrides just the legacy estimated agent usage log
#     MUSIC_AGENT_DB_PATH=D:\Music\agent_usage.db   overrides just the exact per-agent cost database
#     MUSIC_DASHBOARD_PATH=D:\Music\dashboard.html  overrides just the dashboard output
#     MUSIC_BLACKLIST_PATH=D:\Music\blacklist.csv   overrides just the artist blacklist
#     MUSIC_AGE_CACHE_PATH=D:\Music\age_cache.json  overrides just the artist/album age cache
#     MUSIC_SIZE_LOG_PATH=D:\Music\size_history.csv overrides just the storage size history log
#     MUSIC_QUALITY_CACHE_PATH=D:\Music\quality_cache.json   overrides just the track bitrate cache
#     MUSIC_TOP_SONGS_CACHE_PATH=D:\Music\top_songs_cache.json  overrides just the Navidrome top-songs cache
#     MUSIC_INTEGRITY_CACHE_PATH=D:\Music\integrity_cache.json  overrides just the last integrity-scan results cache
#     MUSIC_DUPLICATE_CACHE_PATH=D:\Music\duplicate_cache.json  overrides just the last duplicate-scan results cache
#     YTDLP_COOKIES_FROM_BROWSER=chrome              use this browser's cookies for yt-dlp (better audio quality via YouTube's web client) - any browser yt-dlp supports (chrome, firefox, edge, brave, vivaldi, ...), optionally "browser:profile"
#     YTDLP_COOKIES_FILE=D:\Music\cookies.txt         or a static exported cookies.txt instead of a live browser session - ignored if YTDLP_COOKIES_FROM_BROWSER is also set, since a live browser session wins
#
# On Windows, a variable set with `setx` only reaches NEW processes - and
# some long-lived host/shell processes don't get recreated by what looks
# like a "restart" (see navidrome_top.py for the exact same issue). So on
# Windows every one of these is read from the process environment first
# and, if absent there, straight from HKCU\Environment, instead of silently
# falling back to the generic default because a stale process never saw the
# env var.

# Import necessary modules
import os
import subprocess
import sys

# Only import winreg on Windows - it doesn't exist anywhere else.
if sys.platform == "win32":
    import winreg


# Reads a user environment variable straight from the registry, bypassing
# whatever stale environment this process itself inherited at startup.
def _registry_env(name):
    # Bail out immediately on non-Windows - there's no registry to read.
    if sys.platform != "win32":
        return None
    try:
        # Open the current user's Environment key and pull the value out.
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
            return value
    except OSError:
        return None


# Get an optional env var, falling back to the registry, then to `default`.
def _env(name, default):
    return os.environ.get(name) or _registry_env(name) or default


# Set a persistent Windows user environment variable via setx. Shared by the
# one-time setup scripts (set_music_root.py, set_navidrome_credentials.py) so
# neither has to shell out to setx on its own.
def _setx(name, value):
    subprocess.run(["setx", name, value], check=True, capture_output=True)


# Set global variables - root directory every other path defaults under
MUSIC_ROOT = _env("MUSIC_ROOT", os.path.join(os.path.expanduser("~"), "Music"))  # Base music folder, unless overridden.

# Set global variables - individual paths, each overridable on its own
LIBRARY_DIR = _env("MUSIC_LIBRARY_DIR", os.path.join(MUSIC_ROOT, "OrganizedMusic"))          # Final organized library root.
INCOMING_DIR = _env("MUSIC_INCOMING_DIR", os.path.join(MUSIC_ROOT, "Incoming"))               # Drop zone for new mp3s awaiting organize.
TRASH_DIR = _env("MUSIC_TRASH_DIR", os.path.join(MUSIC_ROOT, "Trash"))                        # Where duplicates/reverted files go instead of being deleted.
LOG_PATH = _env("MUSIC_LOG_PATH", os.path.join(MUSIC_ROOT, "discovery_log.csv"))              # Track-level add/organize/fetch log.
AGENT_LOG_PATH = _env("MUSIC_AGENT_LOG_PATH", os.path.join(MUSIC_ROOT, "agent_usage.csv"))    # Legacy per-agent token/estimated-cost log - frozen, kept for history.
AGENT_DB_PATH = _env("MUSIC_AGENT_DB_PATH", os.path.join(MUSIC_ROOT, "agent_usage.db"))        # Exact per-agent cost DB (SQLite), computed from real transcript token usage.
DASHBOARD_PATH = _env("MUSIC_DASHBOARD_PATH", os.path.join(MUSIC_ROOT, "dashboard.html"))     # Generated dashboard HTML output.
BLACKLIST_PATH = _env("MUSIC_BLACKLIST_PATH", os.path.join(MUSIC_ROOT, "blacklist.csv"))      # Artists excluded from future recommendations.
AGE_CACHE_PATH = _env("MUSIC_AGE_CACHE_PATH", os.path.join(MUSIC_ROOT, "age_cache.json"))      # Persistent artist debut year / album release year lookup cache.
SIZE_LOG_PATH = _env("MUSIC_SIZE_LOG_PATH", os.path.join(MUSIC_ROOT, "size_history.csv"))      # Storage/disk usage snapshot history log.
QUALITY_CACHE_PATH = _env("MUSIC_QUALITY_CACHE_PATH", os.path.join(MUSIC_ROOT, "quality_cache.json"))       # Persistent per-track bitrate cache (see music_quality.py).
TOP_SONGS_CACHE_PATH = _env("MUSIC_TOP_SONGS_CACHE_PATH", os.path.join(MUSIC_ROOT, "top_songs_cache.json")) # Persistent Navidrome most-played cache (see /stats).
INTEGRITY_CACHE_PATH = _env("MUSIC_INTEGRITY_CACHE_PATH", os.path.join(MUSIC_ROOT, "integrity_cache.json"))   # Persistent last-integrity-scan results cache (see library_integrity_check.py).
DUPLICATE_CACHE_PATH = _env("MUSIC_DUPLICATE_CACHE_PATH", os.path.join(MUSIC_ROOT, "duplicate_cache.json"))   # Persistent last-duplicate-scan results cache (see find_duplicate_albums.py).
MIN_ARTIST_YEAR = _env("MUSIC_MIN_ARTIST_YEAR", None)  # Optional "don't recommend artists older than this" cutoff for music-pipeline's Phase 1, as a string year or None if unset.
MUSIC_COST_BUDGET = _env("MUSIC_COST_BUDGET", None)  # Optional soft daily dollar budget for music-pipeline's subagents (exact cost, not tokens), as a string dollar amount or None if unset (feature off, same as today).
YTDLP_COOKIES_FROM_BROWSER = _env("YTDLP_COOKIES_FROM_BROWSER", None)  # Browser to pull yt-dlp cookies from (e.g. "chrome", "firefox", "chrome:Default"), or None if unset (feature off, same as today).
YTDLP_COOKIES_FILE = _env("YTDLP_COOKIES_FILE", None)  # Path to a static exported cookies.txt (Netscape format), for when a live browser session isn't wanted.
