# Music Quality - Bitrate Lookup + Cache
# SomeRandomStranger123
# 8/1/2026
# Backs the Library page's "Low quality only" filter. Same on-disk JSON cache
# pattern as music_age.py (config.QUALITY_CACHE_PATH) - reading an mp3's real
# bitrate means opening the file and parsing its header, and the real library
# has thousands of tracks, so redoing that on every page load would be slow.
# Unlike music_age.py there's no network call/rate limit here at all (mutagen
# reads straight off local disk), the cache exists purely to avoid re-opening
# every file on every request.
#
# Cache shape: {"tracks": {absolute_path: {"bitrate": int_or_None, "checked": unix_ts}}}.
# A cache HIT never touches disk. A cache MISS (only ever happens inside
# refresh_bitrates - see below) opens the file once via mutagen.
#
#     python music_quality.py --selftest

# Import necessary modules
import json
import os
import threading
import time

from mutagen.mp3 import MP3

import config

# ponytail: one flat kbps cutoff, not format/VBR-aware (a low-average-bitrate VBR file could read
# fine but still trip this). Ceiling: good enough for "flag the obviously bad rips" purposes.
# Upgrade path: switch to a per-codec/VBR-mode-aware threshold if that ever turns out to matter.
LOW_QUALITY_KBPS = 160  # Anything read below this is flagged "low quality" in the Library UI.

_cache = None  # Lazily-loaded singleton: {"tracks": {path: {"bitrate", "checked"}}}.
_cache_lock = threading.Lock()  # Guards every read-modify-write of _cache/the on-disk file.


# Whether one loaded "tracks" entry has the shape cached_track_bitrate/refresh_bitrates expect -
# a dict with a numeric-or-None bitrate. Guards against a hand-edited or corrupted cache file
# (e.g. an entry that's a bare number, or a bitrate that's a string) taking down every Library-
# or Stats-page read with an AttributeError/TypeError instead of just being skipped.
def _valid_track_entry(entry):
    return isinstance(entry, dict) and (entry.get("bitrate") is None or isinstance(entry.get("bitrate"), (int, float)))


# Load the persistent cache off disk the first time it's needed, same "missing/corrupt file just
# means starting fresh" contract as music_age.py's _load_cache. Also falls back to the empty-cache
# default if the file parsed but isn't shaped like {"tracks": {path: {...}}} at all (e.g. it's a
# JSON array) - same reasoning as the per-entry check above, one level up.
def _load_cache():
    global _cache
    if _cache is not None:
        return _cache
    _cache = {}
    if os.path.exists(config.QUALITY_CACHE_PATH):
        try:
            with open(config.QUALITY_CACHE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("tracks", {}), dict):
                data["tracks"] = {k: v for k, v in data["tracks"].items() if _valid_track_entry(v)}
                _cache = data
        except (OSError, json.JSONDecodeError):
            pass
    _cache.setdefault("tracks", {})
    return _cache


# Write `data` (the in-memory cache, or a snapshot of it) back out to disk, via a temp file +
# atomic rename - same convention music_age.py's _save_cache uses, so a crash or a concurrent
# reader never sees a half-written file. Defaults to the live global cache; refresh_bitrates
# passes in a snapshot copied out from under _cache_lock instead, so the actual (slower)
# json.dump+os.replace never blocks a concurrent cached_track_bitrate() call while it runs.
def _save_cache(data=None):
    if data is None:
        data = _cache
    os.makedirs(os.path.dirname(config.QUALITY_CACHE_PATH) or ".", exist_ok=True)
    tmp_path = config.QUALITY_CACHE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp_path, config.QUALITY_CACHE_PATH)


# Open one mp3 and read its real bitrate in kbps, or None on any failure (corrupt/unreadable
# file) - never raises, this is a "nice to show" signal, same spirit as music_age.py's iTunes lookup.
def _read_bitrate(path):
    try:
        return int(MP3(path).info.bitrate / 1000)
    except Exception:
        return None


# Cache-only bitrate lookup - never touches disk, safe to call on every page load. Returns None
# both for "not yet checked" and "checked, but unreadable".
def cached_track_bitrate(path):
    with _cache_lock:
        entry = _load_cache()["tracks"].get(path)
    return entry.get("bitrate") if entry else None


# Whether one track's cached bitrate is below LOW_QUALITY_KBPS. False (not flagged) for a track
# that hasn't been checked yet - same "no data yet" contract as the rest of the Library page's
# cache-only decorations, so a fresh install just shows nothing as low-quality until a refresh runs.
def is_low_quality(path):
    bitrate = cached_track_bitrate(path)
    return bitrate is not None and bitrate < LOW_QUALITY_KBPS


# Every .mp3 directly inside one folder (an album folder, or the Singles catch-all) - flat, not
# recursive, since that's the shape both of those actually are on disk.
def _track_paths_in(folder):
    if not os.path.isdir(folder):
        return []
    return [os.path.join(folder, f) for f in sorted(os.listdir(folder)) if f.lower().endswith(".mp3")]


# Every .mp3 under one artist's folder (every album subfolder, including Singles) - same walk
# shape as music_genre.py's own _all_track_paths.
def all_track_paths(artist_path):
    paths = []
    if not os.path.isdir(artist_path):
        return paths
    for sub in sorted(os.listdir(artist_path)):
        sub_path = os.path.join(artist_path, sub)
        if os.path.isdir(sub_path):
            paths.extend(_track_paths_in(sub_path))
    return paths


# Whether any track directly inside one album folder is cached as low quality - cache-only, used
# to decorate the Library page's per-album grid card / table row.
def album_is_low_quality(album_path):
    return any(is_low_quality(p) for p in _track_paths_in(album_path))


# Whether any track anywhere under one artist (any album, or Singles) is cached as low quality -
# cache-only, used to decorate the Library page's per-artist table row.
def artist_is_low_quality(artist_path):
    return any(is_low_quality(p) for p in all_track_paths(artist_path))


# How many freshly-checked tracks accumulate in memory before a batch write to disk. Balances two
# extremes: writing to disk on every single track (the old behavior - a full cache-file read+write
# per track, holding _cache_lock for the write too, contending with the Library page's own
# cached_track_bitrate() calls) versus holding the whole run in memory with nothing saved until the
# very end (a crash/kill partway through a big library would then lose the entire run instead of
# just the current batch).
_SAVE_BATCH_SIZE = 50


# Walk `track_paths` and read+cache the real bitrate for whichever ones aren't already cached.
# Meant to run as a background job (see webapp.py's start_job) - a full pass over a large library
# opens thousands of files, which is fast per-file but adds up, so this must never run inline in a
# page request. Reports one line per freshly-checked track via `progress`.
def refresh_bitrates(track_paths, progress=print):
    checked = already_cached = 0
    for path in track_paths:
        with _cache_lock:
            already = path in _load_cache()["tracks"]
        if already:
            already_cached += 1
            continue
        bitrate = _read_bitrate(path)
        with _cache_lock:
            _load_cache()["tracks"][path] = {"bitrate": bitrate, "checked": time.time()}
        checked += 1
        flag = " (low quality)" if bitrate is not None and bitrate < LOW_QUALITY_KBPS else ""
        progress(f"{os.path.basename(path)}: {bitrate if bitrate is not None else 'unreadable'} kbps{flag}")
        # Flush to disk every _SAVE_BATCH_SIZE tracks - copy what's needed out of the lock first
        # (cheap: track entries are never mutated in place after insertion, only replaced, so a
        # shallow copy of the "tracks" dict is a safe snapshot), then do the actual slow
        # json.dump+os.replace outside it.
        if checked % _SAVE_BATCH_SIZE == 0:
            with _cache_lock:
                snapshot = {"tracks": dict(_cache["tracks"])}
            _save_cache(snapshot)
    if checked % _SAVE_BATCH_SIZE:
        with _cache_lock:
            snapshot = {"tracks": dict(_cache["tracks"])}
        _save_cache(snapshot)
    progress(f"\nDone. Checked {checked} track(s); {already_cached} already cached.")
    return {"checked": checked, "already_cached": already_cached}


# Remove one track's cached bitrate entirely, turning it back into a genuine gap so the next
# refresh re-checks it - for when a file's been replaced with a better rip since the last check.
def clear_track_entry(path):
    with _cache_lock:
        cache = _load_cache()
        removed = cache["tracks"].pop(path, None) is not None
        if removed:
            _save_cache()
    return removed


# Run a handful of quick checks on the pure cache/threshold logic - never touches the real
# library or the real cache file, so this stays fast and side-effect-free.
def _selftest():
    import tempfile

    assert LOW_QUALITY_KBPS == 160

    global _cache
    real_cache_path, real_cache = config.QUALITY_CACHE_PATH, _cache
    with tempfile.TemporaryDirectory() as tmp:
        config.QUALITY_CACHE_PATH = os.path.join(tmp, "quality_cache.json")
        _cache = None

        # Nothing cached yet - cache-only accessors return None/False without creating a file.
        assert cached_track_bitrate("some/track.mp3") is None
        assert is_low_quality("some/track.mp3") is False

        # Fake a mixed-quality album (one low-bitrate track, one fine) by seeding the cache
        # directly, as if refresh_bitrates had already run for real once.
        album_dir = os.path.join(tmp, "Artist", "Album")
        os.makedirs(album_dir)
        low_path = os.path.join(album_dir, "01 - Low.mp3")
        fine_path = os.path.join(album_dir, "02 - Fine.mp3")
        open(low_path, "wb").close()
        open(fine_path, "wb").close()
        cache = _load_cache()
        cache["tracks"][low_path] = {"bitrate": 128, "checked": 0}
        cache["tracks"][fine_path] = {"bitrate": 320, "checked": 0}
        _save_cache()
        _cache = None  # force a real reload off disk

        assert cached_track_bitrate(low_path) == 128
        assert is_low_quality(low_path) is True
        assert is_low_quality(fine_path) is False
        assert album_is_low_quality(album_dir) is True  # one bad track is enough to flag the album

        artist_dir = os.path.join(tmp, "Artist")
        assert artist_is_low_quality(artist_dir) is True

        # A second, all-fine album keeps the artist-level flag off if the flagged one is removed.
        assert clear_track_entry(low_path) is True
        assert clear_track_entry(low_path) is False  # already gone
        assert album_is_low_quality(album_dir) is False

        # refresh_bitrates skips anything already cached and reports real counts for the rest -
        # the real mutagen read on the empty stub files above will fail (not a real mp3), which
        # must surface as bitrate=None/"unreadable", never raise.
        progress_lines = []
        result = refresh_bitrates([fine_path, os.path.join(album_dir, "03 - New.mp3")], progress=progress_lines.append)
        assert result["already_cached"] == 1  # fine_path
        assert result["checked"] == 1          # the never-seen-before path
        assert cached_track_bitrate(os.path.join(album_dir, "03 - New.mp3")) is None  # unreadable stub, cached as None

    config.QUALITY_CACHE_PATH = real_cache_path
    _cache = real_cache

    print("All self-tests passed.")


# Entry point - parse CLI args and run the self-test (this module has no standalone real-run mode
# of its own - the refresh is only ever driven from webapp.py's background job).
if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        _selftest()
    else:
        print("Usage: python music_quality.py --selftest")
