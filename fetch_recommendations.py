# Fetch Recommendations
# SomeRandomStranger123
# 7/25/2026
# Takes an approved list of "Artist - Title" recommendations, fetches audio for
# each via yt-dlp, tags it with canonical metadata + cover art + genre from the
# iTunes Search API, drops it in the configured Incoming folder (INCOMING_DIR,
# see config.py), then runs organize_new_music.py to fold it into the library.
# Every track is logged (music_log.py); a failure on one track never stops
# the rest of the batch.
#
#     python fetch_recommendations.py "Arizona Zervas - Roxanne" "Drake - Hotline Bling"
#
# Pass --batch to log under an existing batch id (e.g. one shared with an
# earlier recommend stage) instead of generating a new one. Pass --no-organize
# to skip the trailing organize_new_music.py call - needed when multiple
# instances of this script run in parallel on different track blocks, since
# organizer.process() walks and moves files in Incoming and races with itself
# if more than one copy runs at once. Run organize_new_music.py once yourself
# after every parallel instance finishes.
#
# Search candidates over MAX_DURATION_SECONDS (15 minutes) are skipped before
# matching - a "song" that long is almost always a full album/mix upload that
# happens to share the title track's name, not the track itself.

# Import necessary modules
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, ID3NoHeaderError

import config
import music_log
import organize_new_music as organizer

# Set global variables
INCOMING_DIR = organizer.INCOMING_DIR  # Drop zone new mp3s land in before being organized.
YTDLP_TIMEOUT = 180                    # Seconds to wait on any single yt-dlp call before giving up.
MAX_DURATION_SECONDS = 15 * 60         # A "song" this long is almost always a full album/mix upload, not the track itself.
MAX_WORKERS = 4                        # Concurrent yt-dlp downloads - network-bound, not CPU-bound.

_QUOTE_CHARS = str.maketrans("", "", "'’‘\"“”�")  # straight/curly quotes, mojibake marker - dropped entirely


# yt-dlp cookie flags shared by both the search and download calls, so the
# two use the same browser session/identity. Empty list if no cookies are
# configured (config.py's YTDLP_COOKIES_FROM_BROWSER/YTDLP_COOKIES_FILE both None).
# `cookies_file`, if given, is used in place of config.YTDLP_COOKIES_FILE - see
# fetch_one, which passes a per-track temp copy so concurrent yt-dlp workers
# don't all rewrite the same real cookies.txt at once.
def _cookie_args(cookies_file=None):
    if config.YTDLP_COOKIES_FROM_BROWSER:
        return ["--cookies-from-browser", config.YTDLP_COOKIES_FROM_BROWSER]
    if config.YTDLP_COOKIES_FILE:
        return ["--cookies", cookies_file or config.YTDLP_COOKIES_FILE]
    return []


# Lowercase, strip, and drop quote characters for fuzzy comparison - stylistic
# quoting varies release-to-release (a query's 'G' vs. a candidate's "G", or a
# contraction like "Nuthin'" vs "Nuthin") and otherwise costs real matches
# just enough fuzzy ratio to miss the 0.85 floor. Real bug: "Nothing but a 'G'
# Thang" vs. the actual "Nuthin' But A "G" Thang" scored 0.826 with the quotes
# left in, comfortably over 0.85 once they're dropped.
def _normalize(text):
    return (text or "").lower().strip().translate(_QUOTE_CHARS)


# Plain fuzzy-match ratio between two normalized strings.
def _title_similarity(a, b):
    return difflib.SequenceMatcher(None, _normalize(a), _normalize(b)).ratio()


# Artist-name match: 1.0 if `needle` appears in `text`, or `text` is exactly
# needle's initials (handles '<Artist> - Topic' channels and abbreviated
# uploader names like "mgk" for "Machine Gun Kelly"); otherwise a near-exact
# fuzzy fallback only. Quote characters are normalized first - yt-dlp's own
# output isn't always clean UTF-8, and a mis-decoded apostrophe was enough to
# make an official upload lose to a fan reupload of the identical song.
#
# The fuzzy floor has to be strict: this genre is full of "Lil ___" artists
# (Lil Tracy, Lil Peep, Lil Uzi Vert, Lil Baby, Lil Tecca...), and a loose
# ratio scored "Lil Tracy" vs "Lil Big Stack" at 0.64 off the shared prefix
# alone - enough to pass a 0.5 floor and misattribute a real track.
def _match_score(needle, text):
    # Normalize both sides before comparing.
    needle = _normalize(needle)
    text = _normalize(text)
    # Direct substring match is a sure thing.
    if needle and needle in text:
        return 1.0
    # Check whether the text is just the needle's initials (an abbreviated channel name).
    if needle and text and organizer.initials(needle) == text:
        return 1.0
    # Otherwise fall back to a strict fuzzy ratio.
    ratio = _title_similarity(needle, text)
    return ratio if ratio >= 0.85 else 0.0


# Decoration like "(Official Audio)" around a title is harmless - these keywords
# mean the candidate is a materially DIFFERENT version, not just decorated. Bit us
# for real: "SAD! (Instrumental)" contains the full query title "SAD!" as a
# substring, so the plain containment check happily accepted the vocal-less
# version as if it were the track itself.
_UNWANTED_VARIANTS = [
    "instrumental", "karaoke", "acapella", "a cappella", "cover", "8d audio",
    "nightcore", "sped up", "slowed",
]


# Check whether the candidate title carries a variant keyword the query didn't ask for.
def _has_unwanted_variant(query_title, candidate_title):
    q = _normalize(query_title)
    c = _normalize(candidate_title)
    return any(kw in c and kw not in q for kw in _UNWANTED_VARIANTS)


# Title match: directional, unlike artist matching. A candidate that's LONGER
# than the query (extra "(Official Audio)" decoration) is fine; a candidate
# that's SHORTER is a different, truncated song, not a decorated version of the
# right one - "lonely" is not "Lonely Road" just because it's a prefix. Bit us
# for real: plain fuzzy ratio scored that pair 0.71, well past the accept
# threshold, and it overwrote a correctly-downloaded track's tags.
def _title_match_score(query_title, candidate_title):
    # Reject outright if the candidate is a materially different version (remix, cover, etc.).
    if _has_unwanted_variant(query_title, candidate_title):
        return 0.0
    q = _normalize(query_title)
    c = _normalize(candidate_title)
    if not q:
        return 0.0
    # An exact match, or the query as a prefix/substring of a longer decorated title, both pass.
    if q == c or q in c:
        return 1.0
    # Otherwise fall back to a strict fuzzy ratio.
    ratio = difflib.SequenceMatcher(None, q, c).ratio()
    return ratio if ratio >= 0.85 else 0.0


# True if `duration_str` (yt-dlp's %(duration)s, seconds as a string, or
# "NA"/empty when unknown) is within MAX_DURATION_SECONDS. Unknown duration
# is let through - rejecting on missing data would fail otherwise-good
# matches more often than it catches bad ones.
def _duration_ok(duration_str):
    try:
        return float(duration_str) <= MAX_DURATION_SECONDS
    except (TypeError, ValueError):
        return True


# Looks at several YouTube search candidates (metadata only, no download) and
# picks whichever one actually looks like `title` by `artist` - trusting result #1
# blindly bit us hard on a real batch: same-titled songs by a totally different,
# more popular artist (a Shawn Mendes track for a Juice WRLD query, etc.) kept
# winning ytsearch1. Checking artist alone isn't enough either - it let a
# correctly-artisted but wrong-titled video ("Machine Gun Kelly - lonely" instead
# of "- Lonely Road") win, so both artist AND title must match. Candidates over
# MAX_DURATION_SECONDS are dropped before scoring - bit us for real when "Mystic
# Stylez" by Three 6 Mafia matched a 74-minute full-album upload sharing the title
# track's name, since nothing about the title/artist match would ever have caught
# that. Returns a video id, or None if nothing looks like a real match on both
# counts within the length cap.
def find_best_video(query, artist, title, cookies_file=None):
    # Search YouTube for candidates, metadata only - id/title/uploader/duration, no download yet.
    cmd = [
        "yt-dlp", f"ytsearch5:{query} audio",
        "--flat-playlist", "--print", "%(id)s\t%(title)s\t%(uploader)s\t%(duration)s",
        "--no-warnings", "--quiet",
        *_cookie_args(cookies_file),  # same browser session as the download call, if configured - doesn't affect quality here, just identity consistency
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=YTDLP_TIMEOUT)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None, "yt-dlp search failed"

    # Parse every returned line into its four tab-separated fields.
    candidates = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        candidates.append(parts)
    # Drop any candidate whose duration is over the length cap before scoring at all.
    within_length = [c for c in candidates if _duration_ok(c[3])]

    # Score every remaining candidate and keep the best one.
    best_id, best_score = None, 0.0
    for vid, vtitle, uploader, _duration in within_length:
        artist_score = max(_match_score(artist, vtitle), _match_score(artist, uploader))
        title_score = _title_match_score(title, vtitle)
        score = min(artist_score, title_score)  # both must match - artist-only let a wrong song through
        if score > best_score:
            best_score, best_id = score, vid

    # Nothing scored well enough - report why, distinguishing a length-only rejection.
    if best_id is None or best_score < 0.5:
        if candidates and not within_length:
            return None, (f"every search result for {title!r} by {artist!r} was over "
                           f"{MAX_DURATION_SECONDS // 60} minutes (likely a full album/mix upload)")
        return None, f"no search result looked like it was actually {title!r} by {artist!r}"
    return best_id, None


# Finds the best-matching video for `query` and extracts its audio as mp3
# into dest_dir. Returns the resulting file path, or None on any failure.
def download_audio(query, artist, title, dest_dir, cookies_file=None):
    # Find the best-matching video id first, without downloading anything yet.
    video_id, err = find_best_video(query, artist, title, cookies_file)
    if not video_id:
        return None, err

    # Download and extract the audio as mp3.
    out_template = os.path.join(dest_dir, "track.%(ext)s")
    cmd = [
        "yt-dlp",
        f"https://www.youtube.com/watch?v={video_id}",
        "-x", "--audio-format", "mp3", "--audio-quality", "0",
        "--no-playlist", "--quiet", "--no-warnings",
        "-o", out_template,
    ]
    # YouTube's default web client now needs a PO token for its best formats
    # (see yt-dlp#12482). If the user's configured a browser session or a
    # static cookies.txt (config.py's YTDLP_COOKIES_FROM_BROWSER/_FILE), pass
    # it through and let yt-dlp use the web client - a real cookie stands in
    # for the PO token and unlocks the higher-bitrate formats. Otherwise fall
    # back to the android client, which works without one at the cost of a
    # lower-bitrate fallback format.
    cookie_args = _cookie_args(cookies_file)
    if cookie_args:
        cmd += cookie_args + ["--extractor-args", "youtube:player_client=web"]
    else:
        cmd += ["--extractor-args", "youtube:player_client=android"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=YTDLP_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "yt-dlp timed out"
    except FileNotFoundError:
        return None, "yt-dlp not found on PATH"

    # Check the download actually produced an mp3 file.
    mp3s = [f for f in os.listdir(dest_dir) if f.lower().endswith(".mp3")]
    if not mp3s:
        err = (result.stderr or "no audio found").strip()[:300]
        # A malformed/partial cookies file makes yt-dlp's stderr echo the full
        # cookies path, or - worse - a raw cookie name/value line verbatim.
        # That string flows straight into music_log.log_event and gets
        # persisted forever in discovery_log.csv, which the user might
        # paste/share when debugging. Cookie jar line formats vary too much to
        # safely redact piecemeal, so if cookies were in play for this call at
        # all and stderr mentions "cookie" anywhere, swap in a fixed generic
        # message instead of risking a leaked session value.
        cookies_in_play = cookies_file or config.YTDLP_COOKIES_FILE or config.YTDLP_COOKIES_FROM_BROWSER
        if cookies_in_play and "cookie" in (result.stderr or "").lower():
            err = "yt-dlp cookie/auth error (see console output for details)"
        return None, err
    return os.path.join(dest_dir, mp3s[0]), None


# Canonical artist/title/album + cover art for a track, via the iTunes
# Search API (song entity). Returns None if there's no usable match.
#
# Pulls a few candidates and requires BOTH title and artist to match - title
# alone isn't enough: common titles ("Roses", "Idol", "Gone Girl") collide with
# unrelated, more popular songs by a completely different artist, and a
# title-only check happily accepted one of those on a real batch.
def itunes_lookup(artist, title):
    # Query iTunes for this artist/title combo.
    query = urllib.parse.urlencode({"term": f"{artist} {title}", "entity": "song", "limit": 5})
    try:
        with urllib.request.urlopen(f"{organizer.ITUNES_SEARCH_URL}?{query}", timeout=8) as resp:
            data = json.load(resp)
    except Exception:
        return None

    results = data.get("results") or []
    if not results:
        return None

    # Score each candidate on both title and artist match, and pick the best.
    def score(cand):
        return min(_title_match_score(title, cand.get("trackName")),
                    _match_score(artist, cand.get("artistName")))

    r = max(results, key=score)
    if score(r) < 0.5:
        return None

    # Download the cover art for the winning candidate, if it has one.
    cover = None
    art_url = organizer._pick_artwork_url({"results": [r]})
    if art_url:
        try:
            with urllib.request.urlopen(art_url, timeout=8) as resp:
                cover = ("image/jpeg", resp.read())
        except Exception:
            cover = None

    return {
        "artist": r.get("artistName") or artist,
        "title": r.get("trackName") or title,
        "album": r.get("collectionName") or "",
        "genre": r.get("primaryGenreName") or "",
        "cover": cover,
    }


# Tag a downloaded mp3 with its canonical metadata/cover and move it into Incoming.
def tag_and_stage(mp3_path, artist, title, album, cover, genre=""):
    # Read (or create) the file's ID3 tags.
    try:
        tags = EasyID3(mp3_path)
    except ID3NoHeaderError:
        ID3().save(mp3_path)
        tags = EasyID3(mp3_path)
    # Write the resolved artist/title/album tags.
    tags["artist"] = artist
    tags["albumartist"] = artist
    tags["title"] = title
    tags["album"] = album
    # Genre comes straight from iTunes's catalog entry - only set it when we
    # actually got one back, rather than overwriting with a blank tag.
    if genre:
        tags["genre"] = genre
    tags.save()

    # Attach the cover art, if we found one.
    if cover:
        organizer.set_cover(mp3_path, *cover)

    # Move the finished file into Incoming, under a unique name.
    os.makedirs(INCOMING_DIR, exist_ok=True)
    dest = organizer.unique_path(os.path.join(INCOMING_DIR, f"{organizer.sanitize(title)}.mp3"))
    shutil.move(mp3_path, dest)
    return dest


# Fetch, tag, and stage a single "Artist - Title" query. Returns True on success.
def fetch_one(query, batch_id, forced_album=None):
    # Split the query into its artist/title halves.
    query_artist, _, query_title = query.partition(" - ")
    query_artist = query_artist.strip()
    query_title = query_title.strip() or query.strip()

    # Download the audio into a scratch temp directory.
    with tempfile.TemporaryDirectory(prefix="fetch_") as tmp:
        # yt-dlp rewrites (truncates + overwrites) whatever file it's given via
        # --cookies, in place, on every exit. Up to MAX_WORKERS of these run
        # concurrently, and every one of them would otherwise point at the
        # SAME real config.YTDLP_COOKIES_FILE - so one track's yt-dlp process
        # can truncate the file while another is mid-read/write, corrupting
        # the user's actual cookies.txt and losing their session. Give this
        # track its own throwaway copy in its own temp dir instead; only that
        # copy ever gets clobbered. (--cookies-from-browser needs none of
        # this - it doesn't rewrite anything.)
        cookies_file = None
        if config.YTDLP_COOKIES_FILE:
            cookies_file = os.path.join(tmp, "cookies.txt")
            shutil.copyfile(config.YTDLP_COOKIES_FILE, cookies_file)
        mp3_path, err = download_audio(query, query_artist, query_title, tmp, cookies_file)
        if not mp3_path:
            print(f"FAILED (download): {query} -> {err}")
            music_log.log_event(batch_id, "fetch", "failed", query=query, note=err)
            return False

        # Look up canonical metadata, falling back to the raw query if nothing matched.
        meta = itunes_lookup(query_artist, query_title) if query_artist else None
        if meta:
            artist, title, album = meta["artist"], meta["title"], meta["album"]
            genre, cover = meta["genre"], meta["cover"]
        else:
            artist, title, album, genre, cover = query_artist or "Unknown", query_title, "", "", None

        # A track's own catalog entry often still points at its pre-release single
        # (album == the song itself), even once the real album is out - trust the
        # caller's explicit album over that per-track metadata when one is given.
        if forced_album:
            album = forced_album

        # Tag and move the file into Incoming.
        try:
            dest = tag_and_stage(mp3_path, artist, title, album, cover, genre)
        except Exception as e:
            print(f"FAILED (tagging): {query} -> {e}")
            music_log.log_event(batch_id, "fetch", "failed", query=query, note=e)
            return False

    print(f"Fetched: {query} -> {artist} - {title}")
    music_log.log_event(batch_id, "fetch", "fetched", query=query, artist=artist, title=title,
                         album=album, dest_path=dest)
    return True


# Wrap fetch_one so one track's unexpected exception never kills the whole batch.
def _fetch_safe(query, batch_id, forced_album):
    try:
        return fetch_one(query, batch_id, forced_album)
    except Exception as e:
        print(f"FAILED (unexpected): {query} -> {e}")
        music_log.log_event(batch_id, "fetch", "failed", query=query, note=e)
        return False


# Fetch every query in parallel, then organize the results into the library.
def main(queries, forced_album=None, batch_id=None, organize=True):
    # Print usage and bail out if nothing was passed in.
    if not queries:
        print("Usage: python fetch_recommendations.py [--album \"Album Name\"] [--batch ID] [--no-organize] \"Artist - Title\" [...]")
        return

    # Mint a batch id if the caller didn't supply a shared one.
    batch_id = batch_id or music_log.new_batch_id()
    print(f"Batch: {batch_id}")

    # Fetch every query concurrently, since downloads are network-bound.
    fetched = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(_fetch_safe, query, batch_id, forced_album) for query in queries]
        for future in as_completed(futures):
            if future.result():
                fetched += 1

    # Skip the organize step if the caller asked for it (e.g. running in parallel with other blocks).
    if not organize:
        print(f"\nFetched {fetched}/{len(queries)}. Skipping organize (--no-organize).")
        return

    print(f"\nFetched {fetched}/{len(queries)}. Organizing into the library...\n")
    organizer.process(batch_id, forced_album)


# Run a batch of quick checks on the pure matching/duration logic.
def _selftest():
    # Real bug #1: title-only matching let a wrong-artist song with the same title through.
    assert _match_score("Juice WRLD", "Shawn Mendes - Roses (Official Audio)") < 0.5
    assert _match_score("Machine Gun Kelly", "mgk") == 1.0  # initials-based abbreviation (matches the uploader field)
    # Real bug #2: plain fuzzy ratio scored a truncated title too high against the full one.
    assert _title_match_score("Lonely Road", "lonely") == 0.0
    assert _title_match_score("Lonely Road", "mgk & Jelly Roll - Lonely Road (Official Music Video)") == 1.0
    assert _title_match_score("That's So True", "That’s So True (Official Lyric Video)") == 1.0
    # Real bug #3: "SAD! (Instrumental)" contains the query title as a substring,
    # so plain containment accepted the vocal-less version as if it were the track.
    assert _title_match_score("SAD!", "SAD! (Instrumental)") == 0.0
    assert _title_match_score("SAD!", "XXXTENTACION - SAD! (Official Audio)") == 1.0
    # Real bug #4: "Mystic Stylez" matched a 74-minute full-album upload sharing
    # the title track's name - nothing about artist/title matching would ever
    # catch that, so oversized candidates are dropped before scoring at all.
    assert _duration_ok("240") is True
    assert _duration_ok(str(MAX_DURATION_SECONDS)) is True
    assert _duration_ok(str(MAX_DURATION_SECONDS + 1)) is False
    assert _duration_ok("4464") is False  # the actual Mystic Stylez mishap, ~74 minutes
    assert _duration_ok("NA") is True  # unknown duration shouldn't block an otherwise-good match
    assert _duration_ok(None) is True
    # Real bug #5: "Dr. Dre - Nothing but a 'G' Thang" missed its own official
    # upload - "Nuthin' But A "G" Thang" (mixed straight-quote styles around
    # the G) scored 0.826 with quotes left in the fuzzy ratio, just under the
    # 0.85 floor. Dropping quote characters entirely (not just unifying curly
    # ones) brings it comfortably over.
    assert _title_match_score("Nothing but a 'G' Thang", 'Nuthin’ But A "G" Thang') >= 0.85
    assert _match_score("Dr. Dre", "Dr. Dre") == 1.0
    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real fetch.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--album", default=None,
                         help="force every track in this run onto one album, instead of trusting "
                              "each track's own (sometimes pre-release-single) catalog metadata")
    parser.add_argument("--batch", default=None,
                         help="log under this existing batch id instead of generating a new one")
    parser.add_argument("--no-organize", action="store_true",
                         help="skip the trailing organize_new_music.py call - use when running "
                              "multiple instances in parallel on different track blocks")
    parser.add_argument("queries", nargs="*")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        main(args.queries, args.album, args.batch, organize=not args.no_organize)
