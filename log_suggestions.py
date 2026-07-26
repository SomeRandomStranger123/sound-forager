# Log Suggested Tracks
# SomeRandomStranger123
# 7/26/2026
# Records every track Phase 2 of the music pipeline shortlisted for the user
# this run - whether or not it ends up fetched - so a later run's Phase 1
# agents can be told what's already been suggested recently (see
# music_log.read_recent_suggestions) and avoid recommending the same tracks
# on repeat. Same "Artist - Title" query format as fetch_recommendations.py,
# since Phase 2's merged list gets logged here before it's fed there.
#
#     python log_suggestions.py 20260726-120000 "Arizona Zervas - Roxanne" "Drake - Hotline Bling"

# Import necessary modules
import sys

import music_log


# Split each "Artist - Title" query into a (artist, title) pair and log them all.
def main(batch_id, queries):
    tracks = []
    for q in queries:
        artist, _, title = q.partition(" - ")
        tracks.append((artist.strip(), title.strip() or q.strip()))
    music_log.log_suggested(batch_id, tracks)
    print(f"Logged {len(tracks)} suggestion(s) under batch {batch_id}.")


# Entry point - first arg is the batch id, the rest are "Artist - Title" queries.
if __name__ == "__main__":
    if len(sys.argv) < 3:
        print('Usage: python log_suggestions.py <batch_id> "Artist - Title" [...]')
        sys.exit(1)
    main(sys.argv[1], sys.argv[2:])
