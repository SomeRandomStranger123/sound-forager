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
import shutil
import subprocess
import sys

# Only import winreg on Windows - it doesn't exist anywhere else.
if sys.platform == "win32":
    import winreg

# Force keyring's Windows Credential Manager backend when frozen into a PyInstaller exe - keyring's
# normal auto-detection (scanning installed backends by priority) doesn't reliably find it once
# bundled, which would otherwise break Navidrome password lookups only in the packaged exe.
if getattr(sys, "frozen", False):
    import keyring
    import keyring.backends.Windows
    keyring.set_keyring(keyring.backends.Windows.WinVaultKeyring())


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


# Get an optional env var, falling back to `default`.
#
# The REGISTRY is checked first, not os.environ - the registry is what this app's own Settings
# page writes (via _setx), so it's the authoritative "what did the user configure" source, while
# os.environ is just whatever snapshot this process happened to inherit at launch. Checking
# os.environ first meant a stale inherited value silently beat a freshly-saved setting forever:
# every terminal open at save time keeps the old copy and passes it to anything launched from it,
# so even "restart the app" didn't help unless the user also closed that terminal. os.environ is
# still honored as an override when the registry has nothing, which keeps a deliberate
# `set VAR=... && python webapp.py` (and non-Windows, where _registry_env always returns None)
# working exactly as before.
def _env(name, default):
    return _registry_env(name) or os.environ.get(name) or default


# Look up an executable on PATH only - deliberately not shutil.which(), which always implicitly
# prepends the current directory to the search on Windows even when you pass an explicit `path`.
# That's fine for a normal `python webapp.py` run (cwd is wherever a dev's terminal happens to be),
# but this app is also shipped as a shared, unzip-anywhere `dist\MusicRedesign\` folder - so cwd (or
# this folder itself) becomes a plantable spot for a same-named yt-dlp/claude/setx to get silently
# run instead of the real one. Manual PATH-dir scan with PATHEXT support sidesteps that entirely.
def _safe_which(name):
    if sys.platform == "win32":
        exts = os.environ.get("PATHEXT", ".EXE;.COM;.BAT;.CMD").split(os.pathsep)
        has_ext = any(name.lower().endswith(e.lower()) for e in exts)
        names = [name] if has_ext else [name + ext for ext in exts]
    else:
        names = [name]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        for n in names:
            candidate = os.path.join(d, n)
            if os.path.isfile(candidate):
                return candidate
    return None


# Set a persistent Windows user environment variable via setx. Shared by the
# one-time setup scripts (set_music_root.py, set_navidrome_credentials.py) so
# neither has to shell out to setx on its own. Resolved via _safe_which, not a
# bare "setx", for the same binary-planting reason - falls back to the bare
# name only if PATH-scan genuinely finds nothing (setx.exe lives in System32,
# normally on PATH, so that fallback should be rare).
def _setx(name, value):
    exe = _safe_which("setx") or "setx"
    subprocess.run([exe, name, value], check=True, capture_output=True)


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
YTDLP_PATH = _env("YTDLP_PATH", None)  # Explicit yt-dlp executable to use, overriding the PATH scan - see resolve_ytdlp() below.


# The yt-dlp executable to actually run. An explicit YTDLP_PATH wins, so the app can be pointed at
# a yt-dlp installed under a DIFFERENT Python than the one running this app - which matters a lot:
# yt-dlp drops old Python versions quickly, so whichever copy sits on PATH can be pinned months
# behind by an old interpreter, and a stale yt-dlp silently loses access to YouTube's real
# audio-only formats (falling back to the ~96kbps audio inside a 360p video stream) long before it
# fails outright. Falls back to the PATH scan, then the bare name, exactly as before.
def resolve_ytdlp():
    if YTDLP_PATH and os.path.isfile(YTDLP_PATH):
        return YTDLP_PATH
    return _safe_which("yt-dlp") or "yt-dlp"


# True if yt-dlp cookies are usable right now - a live browser session is trusted as-is (nothing
# cheap to check ahead of time), but a static file path is actually verified to exist. Without
# this, a stale/typo'd YTDLP_COOKIES_FILE (e.g. a moved drive, a bad path saved via Settings)
# reads as "configured" everywhere that just checks truthiness, and every track in a fetch batch
# fails identically at shutil.copyfile() with no indication the cookies file itself is the problem.
def ytdlp_cookies_ok():
    if YTDLP_COOKIES_FROM_BROWSER:
        return True
    if YTDLP_COOKIES_FILE:
        return os.path.isfile(YTDLP_COOKIES_FILE)
    return False
