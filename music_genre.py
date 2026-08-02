# Music Genre - Live Genre Read + One-Time Backfill
# SomeRandomStranger123
# 7/31/2026
# Backs the Library page's genre column/filter. Unlike music_age.py's debut/release-year
# lookups, genre already lives on the actual track files - fetch_recommendations.py already
# writes an ID3 genre tag (sourced from iTunes) onto every track it downloads - so there's no
# need for a separate JSON cache the way years have one: reading a file's own tag is already
# fast and local, no network, no rate limit, safe to do on every page load.
#
# Two halves:
#   - read_artist_genre(): cheap, synchronous, called on every /library page load. Peeks the
#     FIRST track found in an artist's folder (sorted, same "one representative track" idea as
#     the old _archive/clone_metadata_based_on_first_track.py script) and returns its genre
#     tag, or None if that track has none. Never touches the network.
#   - backfill_missing_genres(): a background job (same shape as music_age.populate_cache) for
#     artists whose representative track has no genre at all - looks the artist up via the
#     iTunes Search API (entity=musicArtist) and, if found, writes it onto every track under
#     that artist that doesn't already have a genre tag. Additive only - never overwrites a
#     tag that's already there, whatever its value, so a track someone genre-tagged by hand
#     (or that already came pre-tagged) is never clobbered.
#
#     python music_genre.py --selftest

# Import necessary modules
import json
import os
import time
import urllib.parse
import urllib.request

import organize_new_music as organizer  # read_tags() and ITUNES_SEARCH_URL

# No published limit, but Apple's search endpoint has historically been stricter about being
# hammered than MusicBrainz - same padding music_age.py uses for its own iTunes calls.
ITUNES_SLEEP_SECONDS = 3.0


# First .mp3 found under an artist's folder, sorted for determinism - each album subfolder in
# turn (including the Singles catch-all), each already sorted. None if the artist has no
# tracks at all.
def _first_track_path(artist_path):
    for track in _all_track_paths(artist_path):
        return track
    return None


# Every .mp3 under an artist's folder (every album subfolder plus Singles) - used by the
# backfill job below, which (unlike _first_track_path) needs the full set so a fresh genre can
# be written onto every track that's missing one, not just the representative first one.
def _all_track_paths(artist_path):
    paths = []
    if not os.path.isdir(artist_path):
        return paths
    for sub in sorted(os.listdir(artist_path)):
        sub_path = os.path.join(artist_path, sub)
        if not os.path.isdir(sub_path):
            continue
        for f in sorted(os.listdir(sub_path)):
            if f.lower().endswith(".mp3"):
                paths.append(os.path.join(sub_path, f))
    return paths


# Cache-free, network-free genre read - peeks the representative first track's ID3 genre tag.
# Returns None both for "no tracks yet" and "that track has no genre tag" - the Library page
# treats both the same way (shown as "Unknown"), same as music_age.py's cached_* accessors.
def read_artist_genre(artist_path):
    track = _first_track_path(artist_path)
    if track is None:
        return None
    try:
        tags = organizer.read_tags(track)
    except Exception:
        return None
    genre = tags.get("genre")
    return genre[0] if genre else None


# Query the iTunes Search API (entity=musicArtist, no key required - same keyless public
# endpoint music_age.py's own iTunes lookup uses) for `artist` and return its primary genre,
# or None on any failure or empty result. Never raises - this is a "nice to show" signal.
def _itunes_genre_lookup(artist):
    query = urllib.parse.urlencode({"term": artist, "entity": "musicArtist", "limit": 1})
    try:
        with urllib.request.urlopen(f"{organizer.ITUNES_SEARCH_URL}?{query}", timeout=8) as resp:
            data = json.load(resp)
    except Exception:
        return None
    results = data.get("results") or []
    return results[0].get("primaryGenreName") if results else None


# Write `genre` onto one track, but only if it doesn't already have a genre tag - additive
# only. Returns whether it actually wrote anything.
def _write_genre_if_missing(track_path, genre):
    tags = organizer.read_tags(track_path)
    if tags.get("genre"):
        return False
    tags["genre"] = genre
    tags.save()
    return True


# Overwrite arbitrary ID3 tags on one track file - NOT additive, unlike every other tag-writer in
# this codebase (see this module's docstring and organize_new_music.py/fetch_recommendations.py/
# music_age.py's own writers, all fill-if-missing only). Backs webapp.py's /library/edit bulk-edit
# form. A field mapped to a falsy value (empty string) clears that tag entirely rather than
# leaving it untouched; anything else overwrites it verbatim, whatever was already there. `path`
# must already have been resolved via webapp.py's _list_library_artists() - this function does no
# path validation of its own, since a raw user-typed artist/album string re-joined into a
# filesystem path here would be a path-traversal risk (see /library/edit's own docstring).
def overwrite_tags(path, **fields):
    tags = organizer.read_tags(path)
    for key, value in fields.items():
        if value:
            tags[key] = str(value)
        elif key in tags:
            del tags[key]
    tags.save()


# Walk `artist_paths` ((artist_name, artist_folder_path) pairs) and, for every artist whose
# representative track has no genre yet, look it up via iTunes and write it onto every track
# under that artist still missing one. Meant to run as a background job (see webapp.py's
# start_job) - same reasoning as music_age.populate_cache: rate-limit sleeps make a full pass
# take a while, so this must never run inline in a page request. Reports one line per artist
# actually looked up via `progress`.
def backfill_missing_genres(artist_paths, progress=print):
    looked_up = already_tagged = written = 0
    for artist, artist_path in artist_paths:
        if read_artist_genre(artist_path) is not None:
            already_tagged += 1
            continue
        genre = _itunes_genre_lookup(artist)
        looked_up += 1
        if genre:
            for track in _all_track_paths(artist_path):
                if _write_genre_if_missing(track, genre):
                    written += 1
            progress(f"Genre: {artist} -> {genre}")
        else:
            progress(f"Genre: {artist} -> not found")
        time.sleep(ITUNES_SLEEP_SECONDS)
    progress(f"\nDone. Looked up {looked_up} artist(s), tagged {written} track(s); "
             f"{already_tagged} artist(s) already had a genre.")
    return {"looked_up": looked_up, "tracks_tagged": written, "already_tagged": already_tagged}


# Run a handful of quick checks on the pure file-tag logic - never touches the real network or
# the real library, so this stays fast and side-effect-free.
def _selftest():
    import tempfile
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3

    def _make_track(path, genre=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "wb").close()
        ID3().save(path)
        if genre is not None:
            tags = EasyID3(path)
            tags["genre"] = genre
            tags.save()

    with tempfile.TemporaryDirectory() as tmp:
        # An artist with a genre on its first (alphabetically) album, none on its second -
        # read_artist_genre only needs to find the first one.
        artist_path = os.path.join(tmp, "Some Artist")
        _make_track(os.path.join(artist_path, "Album A", "Track.mp3"), genre="Hip-Hop")
        _make_track(os.path.join(artist_path, "Album B", "Track.mp3"), genre=None)
        assert read_artist_genre(artist_path) == "Hip-Hop"

        # An artist with no genre anywhere - read as None, not an exception.
        no_genre_path = os.path.join(tmp, "No Genre Artist")
        _make_track(os.path.join(no_genre_path, "Album", "Track.mp3"), genre=None)
        assert read_artist_genre(no_genre_path) is None

        # An artist with no tracks at all.
        empty_path = os.path.join(tmp, "Empty Artist")
        os.makedirs(empty_path)
        assert read_artist_genre(empty_path) is None

        # backfill_missing_genres: skips the already-tagged artist, looks up and tags every
        # missing track for the untagged one, and never touches the empty one.
        real_lookup = _itunes_genre_lookup
        globals()["_itunes_genre_lookup"] = lambda _artist: "Pop"
        try:
            progress_lines = []
            result = backfill_missing_genres(
                [("Some Artist", artist_path), ("No Genre Artist", no_genre_path), ("Empty Artist", empty_path)],
                progress=progress_lines.append,
            )
        finally:
            globals()["_itunes_genre_lookup"] = real_lookup

        assert result["already_tagged"] == 1  # "Some Artist" already had one
        assert result["looked_up"] == 2        # "No Genre Artist" + "Empty Artist"
        assert result["tracks_tagged"] == 1    # only No Genre Artist's one track
        assert read_artist_genre(no_genre_path) == "Pop"
        # Album B's untagged track under "Some Artist" is untouched - that artist was already
        # considered "tagged" via Album A, so the backfill never even looked at it.
        assert EasyID3(os.path.join(artist_path, "Album B", "Track.mp3")).get("genre") is None

        # overwrite_tags: NOT additive - overwrites an existing value, and clears a tag entirely
        # when handed a falsy one, unlike every write above this line in the test.
        track_path = os.path.join(artist_path, "Album A", "Track.mp3")
        overwrite_tags(track_path, genre="Reclassified", date="1999")
        tags = EasyID3(track_path)
        assert tags["genre"] == ["Reclassified"]  # overwrote "Hip-Hop", not left alone
        assert tags["date"] == ["1999"]
        overwrite_tags(track_path, genre="")
        assert EasyID3(track_path).get("genre") is None  # cleared, not set to a literal ""

    print("All self-tests passed.")


# Entry point - parse CLI args and run the self-test (this module has no standalone real-run
# mode of its own - the backfill is only ever driven from webapp.py's background job).
if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        _selftest()
    else:
        print("Usage: python music_genre.py --selftest")
