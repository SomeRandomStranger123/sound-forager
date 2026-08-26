# Upgrade Low Quality
# SomeRandomStranger123
# 8/4/2026
# Backs the Library page's "Upgrade low quality" section. music_quality.py already flags
# any track under LOW_QUALITY_KBPS and caches it; this module lets the user pick some of
# those flagged tracks and re-fetch them via yt-dlp now that config.py's YTDLP_COOKIES_FROM_
# BROWSER/YTDLP_COOKIES_FILE unlock the web client's higher-bitrate formats (see
# fetch_recommendations.download_audio's own docstring on that fallback). The re-fetch only
# replaces the track in place if it actually came back higher bitrate than what's already
# owned - otherwise the original file is left alone. The old file is always moved to Trash,
# never deleted, same convention as remove_music.py/organize_new_music.py.
#
# Runs sequentially, not in parallel like fetch_recommendations' fetch stage - this is a
# one-off cleanup action on a handful of user-picked tracks, not a big batch fetch, so the
# extra complexity of a thread pool isn't worth it here.
#
#     python upgrade_quality.py --selftest

# Import necessary modules
import os
import shutil
import tempfile

from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, ID3NoHeaderError

import config
import fetch_recommendations
import music_log
import music_quality
from organize_new_music import LIBRARY_DIR, TRASH_DIR, get_cover, set_cover, unique_path

# ID3 tag keys copied straight from the original file onto a successful upgrade's replacement -
# same fields fetch_recommendations.tag_and_stage writes, minus the ones that don't apply here
# (there's no fresh iTunes lookup involved, the original file is already correctly tagged).
_PRESERVED_TAG_KEYS = ("artist", "title", "album", "albumartist", "genre")


# A track's display title - its own ID3 "title" tag if it has one, else the filename without
# the extension, same fallback fetch_recommendations.fetch_one uses for query_title.
def _track_title(path):
    try:
        title = (EasyID3(path).get("title", [""])[0] or "").strip()
    except Exception:
        title = ""
    return title or os.path.splitext(os.path.basename(path))[0]


# Whether `path`, once resolved through any symlinks/junctions, is still actually inside
# LIBRARY_DIR - same realpath+commonpath containment idiom webapp.py's _path_within_library and
# undo_batch.py's _path_within use, duplicated locally rather than imported (webapp.py imports
# this module, so importing back would be circular). A junction planted under the library root
# could otherwise let a flagged "track" resolve to a file outside it, which would then get moved
# to Trash and replaced like any other selected track.
def _path_within_library(path):
    try:
        real_root = os.path.realpath(LIBRARY_DIR)
        return os.path.commonpath([os.path.realpath(path), real_root]) == real_root
    except (OSError, ValueError):
        return False


# Every track currently flagged low-quality (music_quality.is_low_quality), across the whole
# library including Singles - cache-only, same as the rest of the Library page's decorations,
# so this never re-reads bitrates itself (run "Check Bitrates" first if the cache is stale/empty).
def list_low_quality_tracks():
    tracks = []
    if not os.path.isdir(LIBRARY_DIR):
        return tracks
    for artist in sorted(os.listdir(LIBRARY_DIR)):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        for path in music_quality.all_track_paths(artist_path):
            if not music_quality.is_low_quality(path) or not _path_within_library(path):
                continue
            tracks.append({
                "path": path,
                "artist": artist,
                "album": os.path.basename(os.path.dirname(path)),
                "title": _track_title(path),
                "bitrate": music_quality.cached_track_bitrate(path),
            })
    return tracks


# Copy the original file's tags onto the newly-downloaded candidate, preserving whatever's
# already correct rather than re-deriving via a fresh iTunes lookup (which risks picking a
# different variant of the track than the one actually owned). Guarded the same defensive way
# library_integrity_check.check_file reads tags - an unreadable/missing-header original just
# means nothing gets preserved, never a crash.
def _preserve_tags(old_path, new_path):
    try:
        old_tags = EasyID3(old_path)
    except Exception:
        return
    try:
        new_tags = EasyID3(new_path)
    except ID3NoHeaderError:
        ID3().save(new_path)
        new_tags = EasyID3(new_path)
    for key in _PRESERVED_TAG_KEYS:
        if old_tags.get(key):
            new_tags[key] = old_tags[key]
    new_tags.save()


# Re-fetch every track in `tracks` (shaped like list_low_quality_tracks()'s output) via yt-dlp,
# sequentially, swapping the on-disk file only when the re-fetch is a genuine bitrate improvement.
# `progress` gets one line per track, same convention as music_quality.refresh_bitrates. Every
# track is wrapped so one unexpected exception never kills the rest of the batch - same spirit as
# fetch_recommendations._fetch_safe.
#
# `video_ids` (path -> YouTube video id) forces specific videos instead of searching for them,
# which is how webapp.py's upgrade_quality_confirm re-runs a track the matcher rejected once the
# user has listened to a candidate and confirmed it by hand. Rather than duplicating the
# compare-bitrate/preserve-tags/trash/swap body somewhere else, the same loop just skips the
# search step for those tracks - everything downstream of the download is identical either way.
#
# Returns the same counts dict as before (callers read those keys) plus a "failures" list of
# {artist, album, title, path, bitrate, query, error, candidates}, so the job page can show WHAT
# yt-dlp actually found for a track that failed to match and let the user pick from it.
def upgrade_tracks(tracks, batch_id, progress=print, video_ids=None):
    counts = {"upgraded": 0, "no_improvement": 0, "failed": 0, "skipped": 0, "failures": []}
    video_ids = video_ids or {}
    for track in tracks:
        try:
            # Skip anything that's vanished since the list was built (removed/moved by something else).
            if not os.path.exists(track["path"]):
                progress(f"SKIPPED: {track['artist']} - {track['title']} (file no longer exists)")
                music_log.log_event(batch_id, "upgrade_quality", "skipped", artist=track["artist"],
                                     title=track["title"], album=track["album"], note="file no longer exists")
                counts["skipped"] += 1
                continue

            query = f"{track['artist']} - {track['title']}"
            with tempfile.TemporaryDirectory(prefix="upgrade_") as tmp:
                # yt-dlp truncates+rewrites whatever cookies file it's given - never hand it the
                # real one directly, same reasoning as fetch_recommendations.fetch_one. Skipped
                # entirely when a browser session is configured (it wins over a static file - same
                # precedence fetch_recommendations._cookie_args uses) and only actually copied if
                # the configured path exists - a stale/typo'd YTDLP_COOKIES_FILE should fall back
                # to fetching without cookies, not crash every track in the batch.
                cookies_file = None
                if not config.YTDLP_COOKIES_FROM_BROWSER and config.YTDLP_COOKIES_FILE \
                        and os.path.isfile(config.YTDLP_COOKIES_FILE):
                    cookies_file = os.path.join(tmp, "cookies.txt")
                    shutil.copyfile(config.YTDLP_COOKIES_FILE, cookies_file)
                # Either download the exact video the user confirmed by hand, or search for one the
                # normal way - collecting the rejected candidates as we go, so a match failure can
                # be reviewed instead of just reported.
                candidates = []
                forced_id = video_ids.get(track["path"])
                if forced_id:
                    mp3_path, err = fetch_recommendations.download_video_id(
                        forced_id, tmp, cookies_file=cookies_file
                    )
                else:
                    mp3_path, err = fetch_recommendations.download_audio(
                        query, track["artist"], track["title"], tmp, cookies_file=cookies_file,
                        candidates_out=candidates
                    )
                if not mp3_path:
                    progress(f"FAILED: {query} -> {err}")
                    music_log.log_event(batch_id, "upgrade_quality", "failed", query=query, artist=track["artist"],
                                         title=track["title"], album=track["album"], note=err)
                    counts["failed"] += 1
                    counts["failures"].append({
                        "artist": track["artist"], "album": track["album"], "title": track["title"],
                        "path": track["path"],
                        "bitrate": track.get("bitrate") or 0,  # carried so a confirmed retry can re-run this exact track
                        "query": query, "error": err, "candidates": candidates,
                    })
                    continue

                # Compare against the bitrate actually on disk right now, not the (possibly stale)
                # cached value the checklist was built from - the real file may have been swapped
                # out from under the cache since "Check Bitrates" last ran. Falls back to the
                # cached figure only if the on-disk file itself can't be read.
                current_bitrate = music_quality.read_bitrate(track["path"]) or track["bitrate"]

                # Only swap the file in if the re-fetch is an actual bitrate improvement.
                new_bitrate = music_quality.read_bitrate(mp3_path)
                if new_bitrate is None or new_bitrate <= current_bitrate:
                    progress(f"NO IMPROVEMENT: {query}: still {new_bitrate or 'unreadable'}kbps "
                             f"(was {current_bitrate}kbps) - keeping the original file")
                    music_log.log_event(batch_id, "upgrade_quality", "no_improvement", artist=track["artist"],
                                         title=track["title"], album=track["album"],
                                         note=f"{current_bitrate}kbps -> {new_bitrate}kbps")
                    counts["no_improvement"] += 1
                    continue

                # Genuine improvement - preserve the original's tags/cover onto the new file...
                _preserve_tags(track["path"], mp3_path)
                cover = get_cover(track["path"])
                if cover is not None:
                    set_cover(mp3_path, *cover)

                # ...move the old file to Trash (never delete)...
                os.makedirs(TRASH_DIR, exist_ok=True)
                trashed = unique_path(os.path.join(TRASH_DIR, os.path.basename(track["path"])))
                shutil.move(track["path"], trashed)
                # ...move the upgraded file next to its final destination (same directory, so the
                # rename below is a same-volume, atomic swap rather than a cross-device copy that
                # could leave a half-written file at track["path"] if it's interrupted)...
                swap_tmp = os.path.join(os.path.dirname(track["path"]), f".upgrade_tmp_{os.path.basename(track['path'])}")
                shutil.move(mp3_path, swap_tmp)
                # ...then atomically rename it into the exact original path.
                os.replace(swap_tmp, track["path"])

            progress(f"UPGRADED: {query}: {current_bitrate}kbps -> {new_bitrate}kbps")
            music_log.log_event(batch_id, "upgrade_quality", "upgraded", artist=track["artist"],
                                 title=track["title"], album=track["album"], dest_path=track["path"],
                                 note=f"{current_bitrate}kbps -> {new_bitrate}kbps; original moved to {trashed}")
            counts["upgraded"] += 1

            # Re-cache the new bitrate now the file's changed - best-effort and deliberately AFTER
            # the success line above: a failure here (e.g. a locked cache file) just means the
            # Library page shows a stale bitrate until the next "Check Bitrates" run, not a failed
            # upgrade - the swap itself already succeeded and must not get logged as "failed".
            try:
                music_quality.clear_track_entry(track["path"])
                music_quality.refresh_bitrates([track["path"]], progress=lambda *_: None)
            except Exception as cache_err:
                progress(f"  (bitrate cache refresh failed for {query}: {cache_err} - rerun Check Bitrates later)")
        except Exception as e:
            progress(f"FAILED: {track.get('artist', '')} - {track.get('title', '')} -> {e}")
            music_log.log_event(batch_id, "upgrade_quality", "failed", artist=track.get("artist", ""),
                                 title=track.get("title", ""), album=track.get("album", ""), note=str(e))
            counts["failed"] += 1

    progress(f"\nDone. Upgraded {counts['upgraded']}, no improvement on {counts['no_improvement']}, "
             f"failed {counts['failed']}, skipped {counts['skipped']}.")
    return counts


# Run a handful of quick checks against a scratch library - no real network/yt-dlp call, same
# "swap the module-level paths to a temp dir, restore after" convention music_quality.py's/
# remove_music.py's own _selftest() use for LIBRARY_DIR/TRASH_DIR/QUALITY_CACHE_PATH/LOG_PATH.
def _selftest():
    global LIBRARY_DIR, TRASH_DIR

    real_library_dir = LIBRARY_DIR
    real_trash_dir = TRASH_DIR
    real_cache_path, real_cache = config.QUALITY_CACHE_PATH, music_quality._cache
    real_log_path = music_log.LOG_PATH
    real_cookies_file = config.YTDLP_COOKIES_FILE
    with tempfile.TemporaryDirectory() as tmp:
        LIBRARY_DIR = os.path.join(tmp, "Library")
        TRASH_DIR = os.path.join(tmp, "Trash")
        config.QUALITY_CACHE_PATH = os.path.join(tmp, "quality_cache.json")
        music_quality._cache = None
        music_log.LOG_PATH = os.path.join(tmp, "log.csv")
        config.YTDLP_COOKIES_FILE = None  # keep the run deterministic regardless of the host's real settings

        # Seed one low-quality track into the scratch library, cached the same way a real
        # "Check Bitrates" run would have left it.
        album_dir = os.path.join(LIBRARY_DIR, "Some Artist", "Some Album")
        os.makedirs(album_dir)
        low_path = os.path.join(album_dir, "Low Track.mp3")
        with open(low_path, "wb") as f:
            f.write(b"original file bytes")
        music_quality._load_cache()["tracks"][low_path] = {"bitrate": 96, "checked": 0}
        music_quality._save_cache()
        music_quality._cache = None  # force a real reload off the scratch cache file

        # list_low_quality_tracks() finds it, with the right artist/album/title/bitrate.
        found = list_low_quality_tracks()
        assert len(found) == 1
        track = found[0]
        assert track["path"] == low_path
        assert track["artist"] == "Some Artist"
        assert track["album"] == "Some Album"
        assert track["title"] == "Low Track"  # no ID3 title tag on the stub file - falls back to the filename
        assert track["bitrate"] == 96

        # Fake a re-fetch that comes back LOWER bitrate than the original - upgrade_tracks must
        # leave the original file completely untouched and never move anything to Trash.
        real_download_audio = fetch_recommendations.download_audio
        real_read_bitrate = music_quality.read_bitrate

        def _fake_download_audio(query, artist, title, dest_dir, cookies_file=None, candidates_out=None):
            fake_path = os.path.join(dest_dir, "fake.mp3")
            with open(fake_path, "wb") as f:
                f.write(b"lower quality fake download")
            return fake_path, None

        fetch_recommendations.download_audio = _fake_download_audio
        music_quality.read_bitrate = lambda path: 64  # lower than the seeded 96kbps original
        try:
            progress_lines = []
            result = upgrade_tracks([track], "selftest-batch", progress=progress_lines.append)
        finally:
            fetch_recommendations.download_audio = real_download_audio
            music_quality.read_bitrate = real_read_bitrate

        assert result == {"upgraded": 0, "no_improvement": 1, "failed": 0, "skipped": 0, "failures": []}
        with open(low_path, "rb") as f:
            assert f.read() == b"original file bytes"  # untouched, byte-for-byte
        assert not os.path.isdir(TRASH_DIR) or os.listdir(TRASH_DIR) == []  # nothing trashed
        assert music_quality.cached_track_bitrate(low_path) == 96  # cache entry untouched too

        # Fake a re-fetch that comes back HIGHER bitrate than the original - upgrade_tracks must
        # trash the old file and atomically swap the new one into place at the exact same path,
        # logging success (not failure) even though the post-swap cache refresh can't get a real
        # bitrate off these non-mp3 stub files.
        bitrate_sequence = iter([96, 256])  # current_bitrate read, then new_bitrate read, in that order
        fetch_recommendations.download_audio = _fake_download_audio
        music_quality.read_bitrate = lambda path: next(bitrate_sequence, None)
        try:
            progress_lines = []
            result = upgrade_tracks([track], "selftest-batch-2", progress=progress_lines.append)
        finally:
            fetch_recommendations.download_audio = real_download_audio
            music_quality.read_bitrate = real_read_bitrate

        assert result == {"upgraded": 1, "no_improvement": 0, "failed": 0, "skipped": 0, "failures": []}
        with open(low_path, "rb") as f:
            assert f.read() == b"lower quality fake download"  # the "new" file swapped into place atomically
        assert os.listdir(TRASH_DIR) == [os.path.basename(low_path)]  # original preserved in Trash, not deleted
        with open(os.path.join(TRASH_DIR, os.path.basename(low_path)), "rb") as f:
            assert f.read() == b"original file bytes"
        assert any("UPGRADED" in line for line in progress_lines)  # logged as a success, not a failure
        assert not any("FAILED" in line for line in progress_lines)

        # A track whose file has since vanished is skipped, not treated as a failure.
        gone = dict(track, path=os.path.join(album_dir, "Nope.mp3"))
        result = upgrade_tracks([gone], "selftest-batch", progress=lambda *_: None)
        assert result == {"upgraded": 0, "no_improvement": 0, "failed": 0, "skipped": 1, "failures": []}

        # A failed match reports the candidates yt-dlp did return, so the job page can offer them
        # up for review instead of just saying "nothing matched".
        fake_candidates = [{"video_id": "abc123", "title": "BLAME MYSELF", "uploader": "AJ Vitanza",
                            "duration": "180", "artist_score": 1.0, "title_score": 0.0, "score": 0.0,
                            "too_long": False}]

        def _fake_no_match(query, artist, title, dest_dir, cookies_file=None, candidates_out=None):
            if candidates_out is not None:
                candidates_out.extend(fake_candidates)
            return None, "no search result looked like it was actually 'x' by 'y'"

        fetch_recommendations.download_audio = _fake_no_match
        try:
            result = upgrade_tracks([track], "selftest-batch-3", progress=lambda *_: None)
        finally:
            fetch_recommendations.download_audio = real_download_audio
        assert result["failed"] == 1
        assert len(result["failures"]) == 1
        assert result["failures"][0]["path"] == low_path
        assert result["failures"][0]["candidates"] == fake_candidates

        # ...and a confirmed pick skips the search entirely, downloading that exact video id.
        forced = []

        def _fake_download_video_id(video_id, dest_dir, cookies_file=None):
            forced.append(video_id)
            fake_path = os.path.join(dest_dir, "fake.mp3")
            with open(fake_path, "wb") as f:
                f.write(b"confirmed pick bytes")
            return fake_path, None

        real_download_video_id = fetch_recommendations.download_video_id
        fetch_recommendations.download_video_id = _fake_download_video_id
        music_quality.read_bitrate = lambda path: None  # unreadable stub file -> must read as "no improvement"
        try:
            result = upgrade_tracks([track], "selftest-batch-4", progress=lambda *_: None,
                                     video_ids={low_path: "abc123"})
        finally:
            fetch_recommendations.download_video_id = real_download_video_id
            music_quality.read_bitrate = real_read_bitrate
        assert forced == ["abc123"]  # searched for nothing - used the confirmed id directly
        assert result["no_improvement"] == 1  # unreadable stub bitrate must never trigger a swap

    LIBRARY_DIR = real_library_dir
    TRASH_DIR = real_trash_dir
    config.QUALITY_CACHE_PATH = real_cache_path
    music_quality._cache = real_cache
    music_log.LOG_PATH = real_log_path
    config.YTDLP_COOKIES_FILE = real_cookies_file

    print("All self-tests passed.")


# Entry point - parse CLI args and run the self-test (this module has no standalone real-run
# mode of its own - the actual upgrade is only ever driven from webapp.py's background job).
if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        _selftest()
    else:
        print("Usage: python upgrade_quality.py --selftest")
