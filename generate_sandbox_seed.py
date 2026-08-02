# Generate Sandbox Seed - One-Off Demo Data Builder
# SomeRandomStranger123
# 7/31/2026
# Fills _sandbox_data with a fuller, more lived-in demo library so clicking around
# sandbox_bootstrap.py's clone feels real instead of a near-empty stub: ~10-12 fake
# artist folders (2-3 albums each) under OrganizedMusic, a discovery_log.csv with
# real "organize"/"added" history spanning several batches for Undo to revert, a
# few more blacklist/size-history rows, and a seeded fake_navidrome_state.json
# (songs pool + a couple of pre-existing playlists) for the Playlist pages.
#
# One-off - not part of the normal app, just run it once to (re)populate
# _sandbox_data:
#
#     python generate_sandbox_seed.py

# Import necessary modules
import csv
import json
import os
import shutil
from datetime import datetime, timedelta

# Point MUSIC_ROOT at the same disposable folder sandbox_bootstrap.py uses, before
# importing anything that reads it at import time (config.py, organize_new_music.py, ...).
# Also pin every individually-overridable MUSIC_* path (see config.py's own docstring) the same
# way sandbox_bootstrap.py does - config.py falls back to a per-path HKCU\Environment registry
# value before its MUSIC_ROOT-derived default, so without this a stray MUSIC_LIBRARY_DIR
# registry entry could point this script's shutil.rmtree() below at a real folder.
_SANDBOX_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_sandbox_data")
os.environ["MUSIC_ROOT"] = _SANDBOX_ROOT
for _name, _rel in (
    ("MUSIC_LIBRARY_DIR", "OrganizedMusic"), ("MUSIC_INCOMING_DIR", "Incoming"), ("MUSIC_TRASH_DIR", "Trash"),
    ("MUSIC_LOG_PATH", "discovery_log.csv"), ("MUSIC_AGENT_LOG_PATH", "agent_usage.csv"),
    ("MUSIC_AGENT_DB_PATH", "agent_usage.db"), ("MUSIC_DASHBOARD_PATH", "dashboard.html"),
    ("MUSIC_BLACKLIST_PATH", "blacklist.csv"), ("MUSIC_AGE_CACHE_PATH", "age_cache.json"),
    ("MUSIC_SIZE_LOG_PATH", "size_history.csv"), ("MUSIC_QUALITY_CACHE_PATH", "quality_cache.json"),
    ("MUSIC_TOP_SONGS_CACHE_PATH", "top_songs_cache.json"),
):
    os.environ[_name] = os.path.join(_SANDBOX_ROOT, _rel)

from mutagen.easyid3 import EasyID3

import music_log
from config import LIBRARY_DIR, LOG_PATH, BLACKLIST_PATH, SIZE_LOG_PATH
from library_integrity_check import _make_track  # reuse the exact same tiny-real-mp3 builder used for tests
from organize_new_music import SINGLES_ALBUM

MUSIC_ROOT = os.environ["MUSIC_ROOT"]
STATE_PATH = os.path.join(MUSIC_ROOT, "fake_navidrome_state.json")  # matches sandbox_bootstrap.py's fixed filename

# Fake artists, each with 1-2 albums (+ one Singles track for variety) - plausible-sounding
# but clearly made-up names/titles, no real bands. genre feeds music_genre.py's Library page
# column via a real ID3 tag, same as organize_new_music.py writes on real tracks.
LIBRARY_PLAN = [
    ("Crimson Static", "Rock", [
        ("Wire and Bone", ["Copper Skyline", "Static Bloom"]),
        ("Nocturne Radio", ["Midnight Frequency"]),
    ]),
    ("The Paper Cranes", "Indie", [
        ("Low Tide", ["Salt and Chalk", "Undertow"]),
        ("Origami Heart", ["Paper Heart"]),
    ]),
    ("Velvet Ashcroft", "Jazz", [
        ("Midnight Sessions", ["Blue Room", "Smoke Signal"]),
        ("Autumn Sketches", ["Rust Colored"]),
    ]),
    ("Glass Horizon", "Electronic", [
        ("Neon Fields", ["Chrome Static", "Glass Skyline"]),
        ("Static Bloom", ["Wireframe"]),
    ]),
    ("Echo and the Wanderers", "Folk", [
        ("Roadside Hymns", ["Dust Road", "Wanderer's Hymn"]),
        ("Campfire Static", ["Campfire Static"]),
    ]),
    ("Nova Kestrel", "Pop", [
        ("Bright Static", ["Neon Heartbeat", "Bright Static"]),
        (SINGLES_ALBUM, ["Solar Flare"]),
    ]),
    ("The Hollow Pines", "Alternative", [
        ("Ash and Amber", ["Ash and Amber", "Hollow Bell"]),
        ("Winter Static", ["Winter Static"]),
    ]),
    ("Marigold Static", "Indie Rock", [
        ("Slow Bloom", ["Marigold", "Slow Bloom"]),
    ]),
    ("Kilo Delta", "Hip-Hop", [
        ("Concrete Season", ["Concrete Season", "Night Shift Freestyle"]),
        ("Night Shift", ["Night Shift"]),
    ]),
    ("Saltwater Radio", "Alt-Pop", [
        ("Driftwood", ["Driftwood", "Coastline Static"]),
    ]),
    ("The Quiet Machines", "Electronic", [
        ("Analog Dreams", ["Analog Dreams", "Circuit Bloom"]),
    ]),
]

# Historical batch ids ("organize" runs), oldest first - the 30 seeded tracks below get
# split across these so Undo's batch list has several distinct batches to revert.
BATCH_IDS = ["20260705-091500", "20260714-140000", "20260722-101000", "20260729-163000"]


# Build every artist/album/track folder+file under LIBRARY_DIR, tagging each with real
# ID3 artist/title/album/genre via mutagen (EasyID3) plus a fake cover, so list_tracks()
# and the Library page both show real-looking data instead of filename/None fallbacks.
# Returns one dict per track (artist/album/title/path), in creation order.
def build_library():
    # Enforced, not just assumed: refuse to rmtree anything outside the sandbox, regardless of
    # what LIBRARY_DIR resolved to (belt-and-suspenders on top of the env-var pinning above).
    real_library = os.path.realpath(LIBRARY_DIR)
    real_root = os.path.realpath(_SANDBOX_ROOT)
    try:
        inside = os.path.commonpath([real_library, real_root]) == real_root
    except ValueError:
        inside = False
    if not inside:
        raise RuntimeError(f"refusing to rmtree LIBRARY_DIR outside sandbox: {LIBRARY_DIR!r}")
    shutil.rmtree(LIBRARY_DIR, ignore_errors=True)
    os.makedirs(LIBRARY_DIR, exist_ok=True)

    tracks = []
    for artist, genre, albums in LIBRARY_PLAN:
        for album, titles in albums:
            album_dir = os.path.join(LIBRARY_DIR, artist, album)
            os.makedirs(album_dir, exist_ok=True)
            for n, title in enumerate(titles, start=1):
                fname = f"{n:02d} - {title}.mp3" if album != SINGLES_ALBUM else f"{title}.mp3"
                path = os.path.join(album_dir, fname)
                _make_track(path, artist=artist, title=title, album=album, cover=True)
                # _make_track doesn't take a genre kwarg - add it the same way organize_new_music
                # itself writes genre onto every track it organizes.
                tags = EasyID3(path)
                tags["genre"] = genre
                tags.save()
                tracks.append({"artist": artist, "album": album, "title": title, "path": path, "genre": genre})
    return tracks


# Overwrite discovery_log.csv with real "organize"/"added" rows for every seeded track,
# spread across BATCH_IDS with increasing historical timestamps, so /undo has several
# real batches to revert (dest_path points at the actual file build_library() just made).
def write_discovery_log(tracks):
    per_batch = -(-len(tracks) // len(BATCH_IDS))  # ceil-divide tracks evenly across batches
    with open(LOG_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=music_log.FIELDS)
        writer.writeheader()
        for i, t in enumerate(tracks):
            batch_id = BATCH_IDS[min(i // per_batch, len(BATCH_IDS) - 1)]
            batch_start = datetime.strptime(batch_id, "%Y%m%d-%H%M%S")
            timestamp = (batch_start + timedelta(seconds=(i % per_batch) * 5)).isoformat(timespec="seconds")
            writer.writerow({
                "timestamp": timestamp, "batch_id": batch_id, "stage": "organize", "status": "added",
                "query": f"{t['artist']} - {t['title']}", "artist": t["artist"], "title": t["title"],
                "album": t["album"], "dest_path": t["path"], "note": "",
            })


# Overwrite blacklist.csv with a handful of excluded-artist rows.
def write_blacklist():
    rows = [
        ("2026-07-10T12:00:00", "Generic Cover Band"),
        ("2026-07-16T09:15:00", "Overplayed Radio Hits"),
        ("2026-07-24T18:40:00", "Sandbox Excluded Artist"),
    ]
    with open(BLACKLIST_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=music_log.BLACKLIST_FIELDS)
        writer.writeheader()
        for timestamp, artist in rows:
            writer.writerow({"timestamp": timestamp, "artist": artist})


# Overwrite size_history.csv with a plausible growth curve ending at the library's real
# on-disk size, so the dashboard's storage chart has real-looking history instead of two flat points.
def write_size_history(tracks):
    total_bytes = sum(os.path.getsize(t["path"]) for t in tracks)
    artist_count = len({t["artist"] for t in tracks})
    album_count = len({(t["artist"], t["album"]) for t in tracks if t["album"] != SINGLES_ALBUM})
    # Snapshot dates line up with the batch history above - library grows as each batch lands.
    snapshots = [
        ("2026-07-05T09:20:00", 0.35), ("2026-07-14T14:05:00", 0.55),
        ("2026-07-22T10:15:00", 0.8), ("2026-07-29T16:35:00", 1.0),
    ]
    with open(SIZE_LOG_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=music_log.SIZE_FIELDS)
        writer.writeheader()
        for timestamp, fraction in snapshots:
            writer.writerow({
                "timestamp": timestamp,
                "total_bytes": int(total_bytes * fraction),
                "artist_count": max(1, round(artist_count * fraction)),
                "album_count": max(1, round(album_count * fraction)),
            })


# Seed fake_navidrome_state.json with a song pool (mirroring the owned library, so search3/
# getRandomSongs return recognizable results) and a couple of pre-existing playlists, so
# Playlist Manage looks lived-in immediately instead of empty until the user creates something.
def write_navidrome_state(tracks):
    songs = [
        {"id": f"s{i}", "title": t["title"], "artist": t["artist"], "album": t["album"], "genre": t["genre"]}
        for i, t in enumerate(tracks, start=1)
    ]
    playlists = [
        {"id": "pl-1", "name": "Late Night Drive", "songIds": [s["id"] for s in songs[0:6:2]]},
        {"id": "pl-2", "name": "Focus Mix", "songIds": [s["id"] for s in songs[10:16:2]]},
        {"id": "pl-3", "name": "Old Favorites", "songIds": [s["id"] for s in songs[20:26:2]]},
    ]
    # Atomic write (tmp file + os.replace), matching sandbox_bootstrap.py's own _save_state -
    # only matters if this script is re-run while the demo server is live, but a reader mid-write
    # would otherwise see a truncated file and 500.
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"playlists": playlists, "songs": songs}, f, indent=2)
    os.replace(tmp_path, STATE_PATH)


# Build the whole sandbox in one go - library, discovery log, blacklist, size
# history, and Navidrome state - then print a short summary of what got seeded.
def main():
    # Build the fake library on disk first - every other file below derives from its tracks.
    tracks = build_library()
    write_discovery_log(tracks)
    write_blacklist()
    write_size_history(tracks)
    write_navidrome_state(tracks)

    # Print a short summary of what got seeded, for a human running this by hand.
    artist_count = len({t["artist"] for t in tracks})
    album_count = len({(t["artist"], t["album"]) for t in tracks if t["album"] != SINGLES_ALBUM})
    print(f"Seeded {artist_count} artist(s), {album_count} album(s), {len(tracks)} track(s) under {LIBRARY_DIR}")
    print(f"Wrote {len(tracks)} discovery_log.csv row(s) across {len(BATCH_IDS)} batch(es)")
    print("Wrote blacklist.csv, size_history.csv, fake_navidrome_state.json")


# Entry point - just run the whole seed build.
if __name__ == "__main__":
    main()
