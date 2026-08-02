# Organize New Music
# SomeRandomStranger123
# 7/25/2026
# Moves new tracks from the configured Incoming folder into the configured
# library folder (see config.py - defaults to a "Music" folder in your home
# directory, override with MUSIC_ROOT or the individual MUSIC_* env vars),
# tagged and foldered to match the conventions already used across the library:
#
#     OrganizedMusic\<Artist>\<Album|Singles>\<Title>.mp3
#     artist == albumartist == the Artist folder name
#     album  == the Album folder name (or "Singles" for standalone tracks)
#     every track has an embedded cover, no track/disc numbers, no comments
#
# Cover art: keeps whatever's embedded, or borrows the existing album's/artist's
# established cover. If nothing's found anywhere it falls back to the iTunes
# Search API (no key required) as a last resort.
#
# Drop new mp3s (any subfolder depth) into Incoming and run this. Safe to
# re-run: it only ever touches files under INCOMING_DIR, never rewrites
# files already placed in the library.
#
#     python organize_new_music.py
#     python organize_new_music.py --selftest

# Import necessary modules
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request

from mutagen.id3 import ID3, ID3NoHeaderError, APIC
from mutagen.easyid3 import EasyID3

import music_log
from config import INCOMING_DIR, LIBRARY_DIR, TRASH_DIR

# Reconfigure stdout to UTF-8 so odd artist/title names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Set global variables - library layout
# INCOMING_DIR, LIBRARY_DIR, and TRASH_DIR come from config.py (env-var
# overridable); re-exported here under the same names so every script that
# does `from organize_new_music import LIBRARY_DIR` etc. keeps working.
SINGLES_ALBUM = "Singles"                    # Catch-all album folder name for standalone tracks.

# Set global variables - tagging/matching rules
INVALID_CHARS = '<>:"/\\|?*'                 # Characters stripped out of folder/file names.
SMALL_WORDS = {"the", "and", "of", "a"}      # Words kept lowercase by smart_title, except at the start.
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"  # iTunes Search API endpoint, used for cover art lookups.

# Splits "Artist feat. Other, Third" down to the main artist, matching how
# every existing artist folder in the library is a single-artist name.
FEATURE_SPLIT = re.compile(
    r"\s+feat\.?\s+|\s+ft\.?\s+|\s+featuring\s+|,|&|\+|\s+x\s+|\s+with\s+|\s+prod\.?\s+",
    re.IGNORECASE,
)

# Only used to clean up fallback text pulled from a bare filename (junky
# YouTube-style downloads) - never applied to text that already came from tags.
JUNK_RE = re.compile(r"\(.*?(official|lyrics|audio|video|visualizer).*?\)|\[.*?\]", re.IGNORECASE)


# Strip invalid filesystem characters out of a folder/file name.
def sanitize(text):
    text = (text or "").strip()
    # Remove every character that's illegal in a Windows path.
    for ch in INVALID_CHARS:
        text = text.replace(ch, "")
    return text.strip() or "Unknown"


# Title-case a name, keeping small words lowercase except at the start.
def smart_title(name):
    words = name.split()
    return " ".join(
        w.capitalize() if i == 0 or w.lower() not in SMALL_WORDS else w.lower()
        for i, w in enumerate(words)
    )


# Reduce a raw "Artist feat. X" credit down to just the main artist name.
def main_artist(raw_artist):
    first = FEATURE_SPLIT.split(raw_artist.strip())[0].strip()
    return sanitize(smart_title(first))


# Build the initials of a name, e.g. "Machine Gun Kelly" -> "mgk".
def initials(name):
    return "".join(w[0] for w in name.split() if w).lower()


# Reuse an existing folder's exact casing instead of creating a near-duplicate.
# Also matches an abbreviation against an existing full name (e.g. "mgk" against
# an existing "Machine Gun Kelly" folder) - bit us for real when a track tagged
# with the abbreviation spawned a second, separate artist folder.
def existing_match(name, candidates):
    # Check for an exact case-insensitive match first.
    for c in candidates:
        if c.lower() == name.lower():
            return c
    # Fall back to checking whether `name` is actually an abbreviation of a known candidate.
    for c in candidates:
        if name.lower() == initials(c):
            return c
    # Nothing matched - use the name as given.
    return name


# Strip decoration junk (official video tags, brackets) out of fallback text.
def clean_fallback(text):
    return re.sub(r"\s+", " ", JUNK_RE.sub("", text)).strip()


# Best-effort Artist/Title split for files with no usable tags.
def split_filename(stem):
    # Split on the first " - " separator if one exists.
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        return clean_fallback(artist), clean_fallback(title)
    # No separator - treat the whole thing as the title, with no artist.
    return None, clean_fallback(stem)


# Decide whether a track is a standalone single rather than part of a real album.
def is_single(album, title, artist):
    album = (album or "").strip()
    # No album tag at all - definitely a single.
    if not album:
        return True
    # Album tag equal to the title or artist name is a self-titled placeholder, not a real album.
    if album.lower() == (title or "").strip().lower():
        return True
    if album.lower() == (artist or "").strip().lower():
        return True
    return False


# Read a file's ID3 tags, creating an empty tag header first if it has none.
def read_tags(path):
    try:
        return EasyID3(path)
    except ID3NoHeaderError:
        ID3().save(path)
        return EasyID3(path)


# Pull the embedded cover image out of a file's ID3 tags, if it has one.
def get_cover(path):
    try:
        id3 = ID3(path)
    except ID3NoHeaderError:
        return None
    # Look for the first embedded picture frame.
    for frame in id3.values():
        if isinstance(frame, APIC):
            return frame.mime, frame.data
    return None


# Replace a file's embedded cover image with the given mime/data.
def set_cover(path, mime, data):
    try:
        id3 = ID3(path)
    except ID3NoHeaderError:
        id3 = ID3()
    # Remove any existing cover frames before adding the new one.
    id3.delall("APIC")
    id3.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data))
    id3.save(path)


# Cap on a downloaded artwork response, in bytes - the API only ever returns ~100 KB images, this
# is just a guard against a slow-drip or oversized response tying up RUN_LOCK indefinitely (the
# whole app blocks on one running job at a time - see webapp.py's start_job).
_MAX_ARTWORK_BYTES = 10 * 1024 * 1024


# Pull the artwork URL out of an iTunes Search API response, upsized past its default 100x100.
# Never raises - an unexpected response shape is treated the same as "nothing found".
def _pick_artwork_url(itunes_json):
    try:
        results = (itunes_json or {}).get("results") or []
        if not results:
            return None
        url = results[0].get("artworkUrl100")
        if not url:
            return None
        # Swap the low-res size token for a much larger one.
        return url.replace("100x100bb", "1200x1200bb")
    except (AttributeError, TypeError, IndexError):
        return None


# Last-resort lookup when no local cover exists anywhere: query the iTunes
# Search API (no key needed) for artist+album (or artist+title for singles).
def fetch_cover_art(artist, term, entity):
    # Query iTunes for the artist/album (or artist/title) combo.
    query = urllib.parse.urlencode({"term": f"{artist} {term}", "entity": entity, "limit": 1})
    try:
        with urllib.request.urlopen(f"{ITUNES_SEARCH_URL}?{query}", timeout=8) as resp:
            data = json.load(resp)
        art_url = _pick_artwork_url(data)
    except Exception:
        return None
    # Only ever follow an https URL - an unexpected/malformed response could otherwise hand back
    # a file:// or ftp:// URL for urlopen to read from.
    if not art_url or not art_url.startswith("https://"):
        return None
    # Download the actual artwork image bytes, capped so an oversized or slow-drip response can't
    # hang the one shared job lock forever.
    try:
        with urllib.request.urlopen(art_url, timeout=8) as resp:
            data = resp.read(_MAX_ARTWORK_BYTES + 1)
        if len(data) > _MAX_ARTWORK_BYTES:
            return None
        return "image/jpeg", data
    except Exception:
        return None


# Remove track number, disc number, and comment frames from a file's tags.
def strip_junk_tags(path):
    id3 = ID3(path)
    id3.delall("TRCK")
    id3.delall("TPOS")
    id3.delall("COMM")
    id3.save(path)


# Additive-only: write a freshly-looked-up release year into every track in an album that
# doesn't already carry a date tag, so it's visible outside the webapp too (a file browser,
# another player) - never overwrites a date that's already there, whoever set it. Called from
# music_age.py right after a genuine (non-cached) iTunes lookup, so this never fires for a
# cache hit or for an AI-recalled year.
def write_album_year_if_missing(album_path, year):
    if not os.path.isdir(album_path):
        return 0
    written = 0
    # Walk every mp3 in the album, filling in a date tag only where one's missing.
    for f in os.listdir(album_path):
        if not f.lower().endswith(".mp3"):
            continue
        tags = read_tags(os.path.join(album_path, f))
        if not tags.get("date"):
            tags["date"] = str(year)
            tags.save()
            written += 1
    return written


# Append " (1)", " (2)", etc. to a path until it no longer collides with an existing file.
def unique_path(path):
    base, ext = os.path.splitext(path)
    n = 1
    # Keep incrementing the suffix until the path is actually free.
    while os.path.exists(path):
        path = f"{base} ({n}){ext}"
        n += 1
    return path


# Existing (artist, title, album) keys for dedup, existing folder casing,
# and one cover per (artist, album) so new tracks can match the established look.
def build_library_index():
    keys = set()             # (artist, title, album) tuples already present in the library.
    artist_folders = {}      # lowercase artist name -> real on-disk folder casing.
    album_folders = {}       # lowercase artist name -> {lowercase album name: real casing}.
    album_cover = {}         # (artist, album) -> (mime, data) of an already-established cover.

    # Walk every artist folder in the library.
    for artist in os.listdir(LIBRARY_DIR):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        artist_folders[artist.lower()] = artist
        album_folders[artist.lower()] = {}
        # Walk every album folder for this artist.
        for album in os.listdir(artist_path):
            album_path = os.path.join(artist_path, album)
            if not os.path.isdir(album_path):
                continue
            album_folders[artist.lower()][album.lower()] = album
            # Walk every mp3 in this album, indexing its dedup key and cover.
            for f in os.listdir(album_path):
                if not f.lower().endswith(".mp3"):
                    continue
                fp = os.path.join(album_path, f)
                try:
                    tags = EasyID3(fp)
                except Exception:
                    continue
                keys.add((
                    tags.get("artist", [""])[0].lower(),
                    tags.get("title", [""])[0].lower(),
                    tags.get("album", [""])[0].lower(),
                ))
                # Record this album's cover the first time we see one.
                if (artist, album) not in album_cover:
                    cover = get_cover(fp)
                    if cover:
                        album_cover[(artist, album)] = cover
    return keys, artist_folders, album_folders, album_cover


# Walk everything in Incoming and move it into the organized library, tagged and foldered.
def process(batch_id=None, forced_album=None):
    # Mint a batch id if the caller didn't supply a shared one.
    batch_id = batch_id or music_log.new_batch_id()
    print(f"Batch: {batch_id}")

    # Build the dedup/casing index before touching any files.
    os.makedirs(TRASH_DIR, exist_ok=True)
    dup_keys, artist_folders, album_folders, album_cover = build_library_index()
    new_album_cover = {}  # Covers established during this run, for tracks with no other source.
    moved = duped = skipped = errored = 0  # Running counts for the summary line.

    # Walk every mp3 under Incoming, at any subfolder depth.
    for root, _, files in os.walk(INCOMING_DIR):
        for fname in files:
            if not fname.lower().endswith(".mp3"):
                continue
            src = os.path.join(root, fname)
            try:
                # Work out a fallback artist/title from the filename, in case tags are missing.
                stem = os.path.splitext(fname)[0]
                fallback_artist, fallback_title = split_filename(stem)

                # Read the file's actual tags, falling back to the filename-derived values.
                tags = read_tags(src)
                raw_artist = tags.get("artist", [""])[0] or fallback_artist
                title = tags.get("title", [""])[0] or fallback_title
                raw_album = tags.get("album", [""])[0]

                # Skip anything we still can't identify after the fallback.
                if not raw_artist or not title:
                    print(f"SKIP (can't identify artist/title): {src}")
                    music_log.log_event(batch_id, "organize", "skipped", query=fname,
                                         note="can't identify artist/title")
                    skipped += 1
                    continue

                # Resolve the artist name, reusing an existing folder's casing if one matches.
                artist = main_artist(raw_artist)
                artist = existing_match(artist, artist_folders.values())

                # Work out which album folder this track belongs in.
                if forced_album:
                    # Caller already knows the real album (e.g. grabbing a whole album where
                    # some tracks' own tags still point at their pre-release single) - trust
                    # that over each file's individual, sometimes-misleading album tag.
                    album = existing_match(sanitize(forced_album), album_folders.get(artist.lower(), {}).values())
                elif is_single(raw_album, title, raw_artist):
                    album = SINGLES_ALBUM
                else:
                    album = existing_match(sanitize(raw_album), album_folders.get(artist.lower(), {}).values())

                # Check whether this exact track is already in the library.
                dedup_key = (artist.lower(), title.strip().lower(), album.lower())
                if dedup_key in dup_keys:
                    shutil.move(src, unique_path(os.path.join(TRASH_DIR, fname)))
                    print(f"DUPLICATE, moved to Trash: {fname}")
                    music_log.log_event(batch_id, "organize", "duplicate", query=fname,
                                         artist=artist, title=title, album=album)
                    duped += 1
                    continue

                # Rewrite the tags to the resolved artist/album/title and strip junk frames.
                tags["artist"] = artist
                tags["albumartist"] = artist
                tags["album"] = album
                tags["title"] = title
                tags.save()
                strip_junk_tags(src)

                # Work out the cover art: keep an embedded one, borrow an established one,
                # or fetch one from iTunes as a last resort.
                cover_key = (artist, album)
                cover = get_cover(src)
                if not cover:
                    cover = album_cover.get(cover_key) or new_album_cover.get(cover_key)
                    if not cover:
                        term = title if album == SINGLES_ALBUM else album
                        entity = "song" if album == SINGLES_ALBUM else "album"
                        cover = fetch_cover_art(artist, term, entity)
                        if cover:
                            print(f"  fetched cover art for {artist} - {term}")
                    if cover:
                        set_cover(src, *cover)
                        new_album_cover.setdefault(cover_key, cover)
                elif cover_key in album_cover:
                    set_cover(src, *album_cover[cover_key])  # match the album's established art
                else:
                    new_album_cover.setdefault(cover_key, cover)

                # Move the file into its final destination folder.
                dest_dir = os.path.join(LIBRARY_DIR, artist, album)
                os.makedirs(dest_dir, exist_ok=True)
                dest = unique_path(os.path.join(dest_dir, f"{sanitize(title)}.mp3"))
                shutil.move(src, dest)

                # Update the in-memory indexes so later files in this same run see it too.
                dup_keys.add(dedup_key)
                artist_folders.setdefault(artist.lower(), artist)
                album_folders.setdefault(artist.lower(), {})[album.lower()] = album

                print(f"Added: {artist}/{album}/{os.path.basename(dest)}")
                music_log.log_event(batch_id, "organize", "added", query=fname,
                                     artist=artist, title=title, album=album, dest_path=dest)
                moved += 1

            except Exception as e:
                print(f"ERROR processing {src}: {e}")
                music_log.log_event(batch_id, "organize", "error", query=fname, note=e)
                errored += 1

    print(f"\nDone. Added {moved}, duplicates trashed {duped}, skipped {skipped}, errored {errored}.")
    return batch_id


# Run a batch of quick checks on the pure matching/formatting logic.
def _selftest():
    # Check artist-name reduction.
    assert main_artist("Travis Scott feat. Drake") == "Travis Scott"
    assert main_artist("A Boogie Wit Da Hoodie") == "A Boogie Wit Da Hoodie"
    # Check folder-casing reuse, including abbreviation matching.
    assert existing_match("juice wrld", ["Juice Wrld"]) == "Juice Wrld"
    assert existing_match("New Artist", ["Juice Wrld"]) == "New Artist"
    assert existing_match("Mgk", ["Machine Gun Kelly"]) == "Machine Gun Kelly"
    # Check single-vs-album detection.
    assert is_single("", "Some Song", "Some Artist") is True
    assert is_single("Some Song", "Some Song", "Some Artist") is True
    assert is_single("Some Artist", "Some Song", "Some Artist") is True
    assert is_single("ON TEN", "MY TIME", "Arizona Zervas") is False
    # Check filename fallback parsing.
    assert split_filename("Drake - Hotline Bling (Official Video)") == ("Drake", "Hotline Bling")
    # Check filesystem-safe sanitization.
    assert sanitize('Bad:Name?') == "BadName"
    # Check artwork URL upsizing.
    assert _pick_artwork_url({"results": [{"artworkUrl100": "http://a/100x100bb.jpg"}]}) == "http://a/1200x1200bb.jpg"
    assert _pick_artwork_url({"results": []}) is None

    # Check write_album_year_if_missing: fills a genuine gap, never overwrites an existing date,
    # and only touches .mp3 files.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        album_dir = os.path.join(tmp, "Some Artist", "Some Album")
        os.makedirs(album_dir)
        no_date_path = os.path.join(album_dir, "No Date.mp3")
        open(no_date_path, "wb").close()
        ID3().save(no_date_path)
        has_date_path = os.path.join(album_dir, "Has Date.mp3")
        open(has_date_path, "wb").close()
        ID3().save(has_date_path)
        tags = EasyID3(has_date_path)
        tags["date"] = "1999"
        tags.save()
        not_mp3_path = os.path.join(album_dir, "notes.txt")
        open(not_mp3_path, "w").close()

        written = write_album_year_if_missing(album_dir, 2020)
        assert written == 1
        assert EasyID3(no_date_path)["date"] == ["2020"]
        assert EasyID3(has_date_path)["date"] == ["1999"]  # untouched - already had one
    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real organize pass.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--batch", default=None, help="batch id to tag log rows with (default: new timestamp)")
    parser.add_argument("--album", default=None,
                         help="force every file in Incoming onto one album this run, instead of "
                              "trusting each file's own album tag")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        process(args.batch, args.album)
