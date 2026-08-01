# Exportify Playlist Importer
# SomeRandomStranger123
# 7/29/2026
# Given an Exportify-exported Spotify playlist CSV, checks every track against
# what Navidrome already has indexed, fetches whatever's missing (the same
# fetch_recommendations.py flow "Fetch Specific Tracks" uses), waits for
# Navidrome to finish scanning the newly-added files, then builds a Navidrome
# playlist containing the whole CSV in its original order via
# navidrome_playlist.py.
#
# Dry run by default - only prints what's already owned vs what would be
# fetched, touches nothing. Pass --yes to actually fetch and create the
# playlist, same "dry run unless told otherwise" convention as cleanup_trash.py.
#
#     python import_exportify_playlist.py "Our_Forever_Playlist.csv" "Our Forever Playlist"
#     python import_exportify_playlist.py "Our_Forever_Playlist.csv" "Our Forever Playlist" --yes
#     python import_exportify_playlist.py --selftest

# Import necessary modules
import argparse
import csv
import sys
import time

import fetch_recommendations
import music_log
import navidrome_playlist as ndp
import navidrome_top as nd

# Reconfigure stdout to UTF-8 so odd artist/title names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCAN_POLL_SECONDS = 3        # how often to poll Navidrome's scan status
SCAN_TIMEOUT_SECONDS = 300   # give up waiting after this long and warn instead of hanging forever


# Read an Exportify CSV and return an ordered, deduped list of "Artist - Title"
# queries - Exportify lists collaborators as "Artist One;Artist Two", so this
# takes just the first (primary) credited artist, matching how the rest of the
# library already folders collab tracks under one artist.
def parse_exportify_csv(path):
    queries = []
    seen = set()
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            title = (row.get("Track Name") or "").strip()
            artists = (row.get("Artist Name(s)") or "").strip()
            if not title or not artists:
                continue
            artist = artists.split(";")[0].strip()
            query = f"{artist} - {title}"
            key = query.lower()
            if key in seen:
                continue
            seen.add(key)
            queries.append(query)
    return queries


# Exact case-insensitive artist+title match only - unlike navidrome_playlist's
# own _best_song_match (which falls back to the top search result so a
# playlist build always includes *something*), a fallback here would
# misreport a track we don't actually own as "already in the library" and
# silently skip fetching it.
def _is_owned(base_url, username, password, query):
    artist, _, title = query.partition(" - ")
    artist, title = artist.strip(), title.strip()
    params = ndp._subsonic_params(username, password)
    params.update({"query": title, "songCount": 10, "artistCount": 0, "albumCount": 0})
    result = ndp._subsonic_call(base_url, "search3", params)
    songs = ((result.get("searchResult3") or {}).get("song")) or []
    return any(
        (s.get("artist") or "").strip().lower() == artist.lower()
        and (s.get("title") or "").strip().lower() == title.lower()
        for s in songs
    )


# Split queries into (owned, missing) by checking each against what Navidrome
# has actually scanned - the same source of truth the final playlist build
# uses, so "owned" here always means "resolvable into the playlist" too.
def check_library(queries):
    base_url = nd._env("NAVIDROME_URL")
    username = nd._env("NAVIDROME_USER")
    password = nd._password(username)

    owned, missing = [], []
    for query in queries:
        if _is_owned(base_url, username, password, query):
            owned.append(query)
        else:
            missing.append(query)
    return owned, missing


# Trigger a Navidrome scan and block until it reports finished (or we give up
# after SCAN_TIMEOUT_SECONDS) - unlike the pipeline's fire-and-forget scan
# trigger, this run needs the newly-fetched tracks actually indexed before it
# tries to resolve them into the playlist a few lines later. Falls back to a
# fixed wait if getScanStatus itself errors (older/incompatible server),
# rather than hanging or crashing the whole import over a status check.
def scan_and_wait():
    base_url = nd._env("NAVIDROME_URL")
    username = nd._env("NAVIDROME_USER")
    password = nd._password(username)

    nd.trigger_scan(base_url, username, password)
    waited = 0
    while waited < SCAN_TIMEOUT_SECONDS:
        try:
            params = ndp._subsonic_params(username, password)
            status = ndp._subsonic_call(base_url, "getScanStatus", params)
        except RuntimeError:
            print("Could not check scan status - waiting 10s as a fallback instead.")
            time.sleep(10)
            return
        if not status.get("scanStatus", {}).get("scanning"):
            return
        time.sleep(SCAN_POLL_SECONDS)
        waited += SCAN_POLL_SECONDS
    print(f"WARNING: Navidrome scan still running after {SCAN_TIMEOUT_SECONDS}s - "
          f"continuing anyway, some tracks may not resolve yet.")


# Fetch whatever's in `missing`, wait for Navidrome to index it, then build the
# playlist from the FULL `queries` list (original CSV order, owned + fetched
# together) - split out from run() so a caller that already has its own
# queries/missing (the webapp's check-job result, e.g.) doesn't have to pay
# for a second check_library() pass just to reach this part.
def fetch_and_build_playlist(queries, missing, playlist_name):
    batch_id = music_log.new_batch_id()
    if missing:
        print(f"\nBatch: {batch_id}")
        fetch_recommendations.main(missing, batch_id=batch_id, organize=True)
        print("\nWaiting for Navidrome to finish scanning...")
        scan_and_wait()

    print(f"\nCreating playlist {playlist_name!r} with all {len(queries)} track(s)...")
    created, skipped = ndp.build_playlist(playlist_name, queries)
    print(f"\nCreated playlist {playlist_name!r} with {created}/{len(queries)} track(s)"
          f"{f', {len(skipped)} not found in the library' if skipped else ''}.")
    return {"created": created, "skipped": skipped}


# Run the whole import from the CLI: check the library, print what would be
# fetched, and (only with --yes) actually fetch and build the playlist.
def run(csv_path, playlist_name, confirm=False):
    queries = parse_exportify_csv(csv_path)
    if not queries:
        print(f"No usable tracks found in {csv_path!r}.")
        return

    owned, missing = check_library(queries)
    print(f"{len(queries)} track(s) in the playlist: {len(owned)} already owned, {len(missing)} missing.")
    if missing:
        print("\nWould fetch:")
        for q in missing:
            print(f"  {q}")

    if not confirm:
        print("\nDry run - nothing fetched, no playlist created. Re-run with --yes to actually do it.")
        return

    fetch_and_build_playlist(queries, missing, playlist_name)


# Run a handful of quick checks on the pure CSV-parsing logic (no network calls).
def _selftest():
    import os
    import tempfile

    csv_text = (
        'Track URI,Track Name,Album Name,Artist Name(s)\n'
        'x,"Roses","Roses","benny blanco;Juice WRLD;Brendon Urie"\n'
        'x,"Roxanne","FML","Arizona Zervas"\n'
        'x,"Roxanne","FML","Arizona Zervas"\n'  # exact duplicate row - should be deduped
        'x,,,\n'  # blank row - should be skipped
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "test.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write(csv_text)
        queries = parse_exportify_csv(path)
    assert queries == ["benny blanco - Roses", "Arizona Zervas - Roxanne"], queries
    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real import.
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("csv_path", nargs="?")
    parser.add_argument("playlist_name", nargs="?")
    parser.add_argument("--yes", action="store_true",
                         help="actually fetch and create the playlist (default is dry run)")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    elif not args.csv_path or not args.playlist_name:
        print('Usage: python import_exportify_playlist.py "playlist.csv" "Playlist Name" [--yes]')
    else:
        run(args.csv_path, args.playlist_name, confirm=args.yes)
