---
name: music-playlist
description: Builds a real Navidrome playlist from a handful of seed "Artist - Title" tracks the user names in chat - a subagent picks stylistically-similar tracks from what's already owned (via library_summary.py), the user confirms the proposed tracklist, then navidrome_playlist.py resolves those tracks to Navidrome song ids and creates the playlist. Use whenever the user asks for a playlist "like" or "similar to" some tracks/artists, e.g. "make me a playlist similar to X, Y, Z" or "build a playlist based on these songs." Only draws from the owned library - for finding/fetching new music the user doesn't have yet, use the music-pipeline skill instead.
---

# Music Playlist

One subagent, not the nine-agent fan-out `music-pipeline` uses - this is a
single similarity judgment against an inventory already in hand, not a
multi-angle discovery search.

## Scope: owned library only

A Navidrome playlist can only contain tracks Navidrome has actually scanned -
so this skill only ever proposes tracks already in the library
(`library_summary.py`'s output). It never fetches or downloads anything; if
the user also wants new, not-yet-owned similar tracks added to their library,
that's `music-pipeline`'s job (point them at it - "get me some new music like
X" - separately from this playlist request).

## Phase 1 - Gather context (no subagent, deterministic)

```
cd C:\code\Music && python library_summary.py
```
This is the inventory the similarity-picking agent has to choose from - cheap
and deterministic, no reason to spend a subagent's tokens re-deriving it.

Parse the seed tracks/artists straight out of the user's request.

## Phase 2 - Pick similar owned tracks (1 subagent)

Spawn one Agent (`subagent_type: general-purpose`, model: **sonnet** - this is
a real stylistic judgment call, not mechanical execution) with the
`library_summary.py` output and the seed tracks/artists embedded in its
prompt. Ask it to:
- Propose a tracklist of owned tracks that are stylistically similar to the
  seeds (genre, era, energy, adjacent artists) - reasonable default length is
  15-25 tracks unless the user asked for a specific count.
- Only propose tracks that actually appear in the owned-library summary -
  never invent a track that isn't listed there.
- Include the seed tracks themselves in the final playlist if they're owned.
- Return a numbered "Artist - Title" list, each with a one-line reason it fits.

## Confirm before creating

Show the proposed tracklist to the user before creating anything in
Navidrome - same "confirm before mutating" principle `music-pipeline` uses
before fetching. Let them drop or add tracks before proceeding.

## Phase 3 - Create the playlist

Once approved, ask the user for a playlist name if they haven't given one,
then:
```
cd C:\code\Music && python navidrome_playlist.py "Playlist Name" "Artist - Title" "Artist2 - Title2" ...
```
`navidrome_playlist.py` resolves each track to a Navidrome song id via the
Subsonic API and skips (reporting, not failing) anything not actually found
in the scanned library - report that back to the user if it happens, since it
usually means the track's tags don't quite match what's in the summary.

Requires Navidrome credentials to already be set up
(`set_navidrome_credentials.py` - see the main README) - if `navidrome_top.py`
would fail for lack of credentials, this will too; tell the user rather than
guessing at a fix.
