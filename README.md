# Music

Personal tooling for maintaining a tagged, organized music library, plus a
Claude Code skill that recommends and fetches new tracks automatically.

## Contents

- [Why this exists](#why-this-exists)
- [Audio quality](#audio-quality)
- [A note on legality](#a-note-on-legality)
- [Layout](#layout)
- [Configuration](#configuration)
- [Setup](#setup)
- [Scripts](#scripts)
- [Common commands](#common-commands)
- [Claude Code skill](#claude-code-skill)
- [Web app](#web-app)
- [Safety](#safety)
- [Not included](#not-included)

## Why this exists

Streaming apps (Spotify, etc.) tend to recommend from the same shallow,
already-popular pool - finding genuinely new stuff usually means manual
digging. This project exists to build a real local library of music you have
your own copy of, and to get recommendations grounded in several distinct
discovery angles (owned taste, real play history, adjacent genres, deep cuts,
different eras) instead of one algorithm's favorites.

### Streaming pays fractions of a cent - direct support pays real money

Spotify pays out roughly **$0.003-$0.005 per stream** (about $0.004 on
average), pooled and split pro-rata across every stream on the platform that
month - so a single play is worth essentially nothing to the artist, and it
takes real volume to add up to anything:

| Support method | Rough artist take | Streams it would take to match it |
|---|---|---|
| One Spotify stream | ~$0.004 | - |
| $10 direct album purchase (e.g. Bandcamp, ~85% artist cut) | ~$8.50 | ~2,500 streams |
| One $30 tour t-shirt (~$15-20 profit after cost/venue cut) | ~$15-20 | ~5,000 streams |
| $10/month direct support (Patreon, etc.) | $120/year | tens of thousands of streams/year |

None of this is an argument against streaming outright - it's still a real
discovery channel, which is most of what this project's recommendation
pipeline leans on it for. But if an artist you found through it is actually
worth supporting, a direct purchase - a record, a shirt, a Bandcamp download,
a membership - is worth vastly more to them per dollar you spend than the
same amount of listening ever will be. Building a real local library, the way
this project does, is a step toward owning music you paid for directly
instead of renting access to it a fraction of a cent at a time.

*Figures above are rough, sourced estimates for the current Spotify pro-rata
model and typical indie-artist merch margins as of 2026 - actual payouts vary
by country, subscription tier, and platform. Sources:
[TuneCore](https://www.tunecore.com/guides/how-much-does-spotify-pay),
[Chartlex - Spotify payouts](https://www.chartlex.com/blog/money/how-much-does-spotify-pay-per-stream-2026),
[factually.co - Bandcamp vs. streaming](https://factually.co/fact-checks/music/bandcamp-sales-merch-vs-streaming-income-indie-artists-album-cycle-55a010),
[121212concert.org - merch economics](https://www.121212concert.org/the-economics-of-merch-why-a-t-shirt-can-out-earn-a-ticket/),
[Chartlex - musician revenue streams](https://www.chartlex.com/blog/money/how-musicians-make-money-2026).*

## Audio quality

`fetch_recommendations.py` pulls audio via `yt-dlp` and re-encodes it to mp3
at the best quality yt-dlp can get out of the source. In practice that ceiling
is usually around **128kbps**, since that's roughly what YouTube's audio-only
streams are themselves encoded at - re-encoding can't add back detail that
isn't in the source. That's good enough to fill out a library and put new
tracks in front of you, but it isn't a lossless rip or a purchased copy, and
you shouldn't treat it as one.

## A note on legality

This tooling only ever produces a **personal, local copy** of a track for
your own listening library - nothing here uploads, seeds, shares, or
otherwise sends a downloaded file anywhere but your own machine's
library/Trash folders.

Personal, non-distributed copying for your own use is a genuine gray area
legally - it's treated differently depending on where you live, and it's a
separate question from a platform's own terms of service. This README isn't
legal advice, and this isn't a blanket "this is legal" - you're responsible
for knowing what applies in your own jurisdiction before you use it.

What is **not** a gray area: distributing, re-sharing, re-uploading, or
otherwise handing out anything downloaded here. That's copyright
infringement essentially everywhere. This project is scoped strictly to
personal use - keep it that way.

## Layout

Every path is configurable (see **Configuration** below) - this is the
default layout, all under `MUSIC_ROOT` (which itself defaults to a `Music`
folder in your home directory):

```
<MUSIC_ROOT>\OrganizedMusic\<Artist>\<Album|Singles>\<Title>.mp3
<MUSIC_ROOT>\Incoming                  drop zone for new mp3s awaiting organize
<MUSIC_ROOT>\Trash                     anything removed lands here, never deleted
<MUSIC_ROOT>\discovery_log.csv         append-only log of every stage/batch
<MUSIC_ROOT>\agent_usage.csv           per-agent token/cost log for the pipeline skill
<MUSIC_ROOT>\dashboard.html            generated by dashboard.py - open in a browser
```

Every organized track: `artist == albumartist == Artist folder name`,
`album == Album folder name` (or `Singles` for standalone tracks), an
embedded cover, no track/disc numbers, no comments.

## Configuration

`config.py` is the one place every script reads its folder/file locations
from - nothing else in the repo hardcodes a path. Set environment variables
to point it at your own layout:

| Variable | Overrides |
|---|---|
| `MUSIC_ROOT` | Everything at once (the default base folder). |
| `MUSIC_LIBRARY_DIR` | Just the organized library root. |
| `MUSIC_INCOMING_DIR` | Just the Incoming drop zone. |
| `MUSIC_TRASH_DIR` | Just the Trash folder. |
| `MUSIC_LOG_PATH` | Just the track log CSV. |
| `MUSIC_AGENT_LOG_PATH` | Just the agent usage log CSV. |
| `MUSIC_DASHBOARD_PATH` | Just the generated dashboard HTML file. |
| `MUSIC_BLACKLIST_PATH` | Just the artist blacklist CSV. |
| `MUSIC_AGE_CACHE_PATH` | Just the artist/album age lookup cache. |

For the common case - pointing the whole layout at one folder - run
`set_music_root.py` instead of setting `MUSIC_ROOT` by hand:
```
python set_music_root.py D:\Music
```
For any of the individual overrides (`MUSIC_LIBRARY_DIR`, etc.), set it
yourself so both regular terminals and Claude Code pick it up:
```powershell
[Environment]::SetEnvironmentVariable("MUSIC_LIBRARY_DIR", "D:\Music\OrganizedMusic", "User")
```
`config.py` also falls back to reading straight from the Windows registry if
a stale process hasn't picked up a freshly-set variable yet (the same fix
used for the Navidrome credentials below) - so you shouldn't need to
actually restart anything for it to take effect.

If you cloned this repo somewhere other than where the Claude Code skill
expects, update the `cd` path at the top of each phase in
`.claude\skills\music-pipeline\SKILL.md` to match.

## Setup

Core dependencies:
```
python -m pip install -r requirements.txt
```
`yt-dlp` also needs to be on PATH as a CLI tool, separate from the pip
package, since the scripts shell out to it. `flask` isn't in
`requirements.txt` since it's only needed for the [web app](#web-app) below -
skip it if you're staying CLI-only:
```
python -m pip install flask
```

One-time Navidrome credential setup, run in your own terminal (not through
Claude Code - it prompts interactively, and the password should never pass
through a chat transcript):
```
python set_navidrome_credentials.py
```
This stores the password in Windows Credential Manager via `keyring` and
sets `NAVIDROME_URL`/`NAVIDROME_USER` as persistent user environment
variables. Open a new terminal afterward so the env vars take effect. Skip
this if you don't use Navidrome - the pipeline just runs without that one
recommendation source.

## Scripts

| Script | What it does |
|---|---|
| `config.py` | Central, env-var-overridable source of every folder/file path the other scripts use. Not run directly. |
| `set_music_root.py` | One-time (or whenever-you-move-drives) setup: sets `MUSIC_ROOT` as a persistent Windows user environment variable, so you don't have to run `[Environment]::SetEnvironmentVariable` by hand. |
| `library_summary.py` | Prints `Artist: album1, album2, ...` for every artist. Cheap, deterministic, read-only. |
| `navidrome_top.py` | Prints the most-played tracks from Navidrome by real play count, or (`--scan`, `--full-scan`) triggers a Navidrome library scan. Needs `NAVIDROME_URL`/`NAVIDROME_USER` env vars and a password in Windows Credential Manager - run `set_navidrome_credentials.py` once to set all three. |
| `set_navidrome_credentials.py` | One-time interactive setup: prompts for URL/username/password, stores the password in Windows Credential Manager via `keyring` and the URL/username as persistent env vars. Run this yourself in your own terminal, not through Claude Code. |
| `confirm_run_params.py` | GUI dialog (tkinter) for Phase 0.5 of the Claude Code skill - confirms library status, total final count, amount to grab, and which recommendation types to include before Phase 1 spawns. Prints one line of JSON and exits 0 (confirmed) or 1 (cancelled). Not useful outside the pipeline. |
| `fetch_recommendations.py` | Given `"Artist - Title"` queries, downloads audio via yt-dlp, tags it (iTunes Search API for canonical metadata + cover art + genre), stages it in Incoming, then organizes it into the library. |
| `organize_new_music.py` | Moves everything in Incoming into the library, deduping and matching existing artist/album folder casing. Safe to re-run. |
| `find_incomplete_albums.py` | Read-only. Compares each album folder against its official tracklist to find missing tracks. |
| `fill_gaps.py` | Runs `find_incomplete_albums.py`, then fetches whatever's missing, one album at a time. |
| `undo_batch.py` | Lists logged batches and reverts one to Trash (nothing is hard-deleted). |
| `dashboard.py` | Regenerates the dashboard HTML file from the logs - batches, tracks added/duplicate/failed, and per-agent token/cost usage. |
| `log_suggestions.py` | Logs a batch's shortlisted `"Artist - Title"` tracks so a future pipeline run can avoid re-suggesting them (see `music_log.read_recent_suggestions`). Used by the Claude Code skill's Phase 2, not usually run by hand. |
| `cleanup_trash.py` | Permanently deletes anything in the Trash folder older than a cutoff (default 30 days). Dry run by default - pass `--yes` to actually delete. |
| `music_log.py` | Shared CSV logger used by the scripts above - not run directly. |
| `remove_music.py` | Removes an artist (or one of their albums) - moves every matching file to Trash, same as `undo_batch.py`. Shows the artist's debut year (via `artist_info.py`) before you confirm, and optionally blacklists the artist so `music-pipeline` never recommends them again. |
| `artist_info.py` | Looks up an artist's debut/formed year via MusicBrainz (no key needed). Used by `remove_music.py`; not run directly otherwise. |
| `artist_catalog.py` | Looks up an artist's full album discography via the iTunes Search API. Used by `webapp.py`'s Artist page to compare everything an artist has ever released against what's already on disk. |
| `music_age.py` | Looks up an artist's debut year and an album's release year (MusicBrainz + iTunes Search API), backed by a persistent on-disk cache (`config.AGE_CACHE_PATH`) so the webapp's Library page can show ages without re-querying either API on every load. Used by `webapp.py`'s Library/Old Artists pages. |
| `navidrome_playlist.py` | Creates a Navidrome playlist from a list of `"Artist - Title"` tracks already in the library, resolving each to a song id via the Subsonic API. Used by the `music-playlist` Claude Code skill; needs the same Navidrome credentials as `navidrome_top.py`. |
| `import_exportify_playlist.py` | Given an [Exportify](https://exportify.net) CSV export of a Spotify playlist, checks every track against Navidrome, fetches whatever's missing (`fetch_recommendations.py`), waits for the library scan, then builds a Navidrome playlist with the whole CSV in its original order (`navidrome_playlist.py`). Dry run by default - pass `--yes` to actually fetch/create. |
| `webapp.py` | Local Flask front end over the scripts above - point-and-click fetch/gaps/undo/dashboard/settings/remove, plus a browser-based trigger for the recommendation pipeline. See [Web app](#web-app) below. |

Every script that touches files takes `--selftest` to run its pure-logic
checks:
```
python fetch_recommendations.py --selftest
python organize_new_music.py --selftest
python navidrome_top.py --selftest
python undo_batch.py --selftest
python webapp.py --selftest
python remove_music.py --selftest
python artist_info.py --selftest
python artist_catalog.py --selftest
python navidrome_playlist.py --selftest
python import_exportify_playlist.py --selftest
python music_age.py --selftest
python music_log.py --selftest
python dashboard.py --selftest
python confirm_run_params.py --selftest
```

## Common commands

```
# See what's already owned
python library_summary.py

# Fetch specific tracks
python fetch_recommendations.py "Arizona Zervas - Roxanne" "Drake - Hotline Bling"

# Fetch tracks for one album (keeps them out of Singles)
python fetch_recommendations.py --album "Some Album" "Artist - Track 1" "Artist - Track 2"

# Find and fill gaps in existing albums
python find_incomplete_albums.py
python fill_gaps.py --artist "Kesha"

# Undo the last thing you didn't mean to add
python undo_batch.py --list
python undo_batch.py <batch_id>

# Remove an artist (or one album) - moves files to Trash, shows debut year, asks about blacklisting
python remove_music.py "Some Artist"
python remove_music.py "Some Artist" --album "Some Album"

# Build a Navidrome playlist from tracks already in the library
python navidrome_playlist.py "My Playlist" "Artist - Title" "Artist2 - Title2"

# Import a Spotify playlist (Exportify CSV) - fetches whatever's missing, then builds the playlist
python import_exportify_playlist.py "playlist.csv" "My Playlist"          # dry run
python import_exportify_playlist.py "playlist.csv" "My Playlist" --yes    # actually do it

# Regenerate the dashboard after a run
python dashboard.py
```

## Claude Code skill

`.claude\skills\music-pipeline\SKILL.md` runs the full recommend-and-fetch
pipeline from a chat request ("get me some new music," "run the music
pipeline," etc.). It fans out across several Claude Code subagents:

1. **Phase 0** - deterministic context: `library_summary.py`,
   `navidrome_top.py`, and recent-suggestion history
   (`music_log.read_recent_suggestions()`), run directly, not by a subagent.
2. **Phase 1** - up to 7 parallel Haiku subagents propose candidates from
   different angles (owned taste, Navidrome most-played, five wildcard
   discovery angles), steered away from anything suggested in a recent run.
3. **Phase 2** - one Sonnet subagent merges, dedupes, and ranks the
   candidates down to a final list, which gets logged (`log_suggestions.py`)
   so future runs know it was already suggested.
4. You confirm the list before anything downloads.
5. **Phase 3** - the approved list is split into blocks of 5 and fetched by
   parallel Haiku subagents (`--no-organize`, shared `--batch` id), then
   `organize_new_music.py` runs once at the end, followed by a Navidrome
   library scan (`navidrome_top.py --scan`) so the new tracks show up in the
   app right away.

Requires Navidrome credentials to be set up (see `set_navidrome_credentials.py`
above) for the most-played agent and the post-fetch scan trigger; the
pipeline still runs without them, just skipping those two.

Phase 1's owned-taste, most-played, and wildcard agents are also told never
to suggest an artist blacklisted via `remove_music.py` - a hard exclusion,
unlike the merely-advisory recent-suggestions steer above.

`.claude\skills\music-playlist\SKILL.md` is a separate, smaller skill: give it
a few seed `"Artist - Title"` tracks in chat ("make me a playlist similar to
X, Y, Z") and one subagent picks stylistically-similar tracks **from what you
already own**, you confirm the list, then `navidrome_playlist.py` builds the
actual Navidrome playlist. It never fetches new music - that's still
`music-pipeline`'s job.

Every subagent's token usage and duration get logged to `agent_usage.csv`
with an estimated dollar cost (current Anthropic API list pricing, blended
per model - see `music_log.py` for the exact rates and assumptions). This
pipeline runs through your Claude Code session, not a metered API key, so
that estimate is "what this would cost at API rates," not an actual bill.
Run `python dashboard.py` anytime to regenerate the dashboard with
batch/track/cost/token totals.

## Web app

`python webapp.py` (default `http://127.0.0.1:5000`, `--port` to change it)
runs a local Flask front end over everything above, for anyone who'd rather
click than remember script names/flags:

- **Library** - browse/search what you own, each artist/album shown with its
  cached debut/release year (`music_age.py`, MusicBrainz + iTunes) so you can
  spot old music at a glance; a "Refresh age data" button runs a background
  job to look up anything not cached yet. Remove an artist or one of their
  albums (with a confirmation showing the artist's debut year and what will
  move to Trash, plus an optional "stop recommending this artist" checkbox)
  via `remove_music.py`.
- **Old Artists** - given a cutoff year, lists every owned artist whose
  cached debut year is older than it, with a checkbox per artist to
  bulk-remove them to Trash in one action (optionally blacklisting them too).
  Only ever reads the age cache - run "Refresh age data" on the Library page
  first if an artist you expect to see is missing.
- **Artist** - look up one artist's full discography via `artist_catalog.py`
  (iTunes Search API), compared album-by-album against what you already own,
  so you can check off and fetch whichever albums/EPs/singles are missing.
  Catalog entries only fuzzily credited to the artist (a real collab, an
  alternate spelling, or a coincidentally similar but different artist) get a
  second opinion from a headless `claude` call before being trusted - see the
  Windows troubleshooting note below for the same `claude` CLI requirement.
- **Fetch tracks** - the same `"Artist - Title"` flow as
  `fetch_recommendations.py`, with a live status page instead of a terminal.
- **Find gaps** - runs `find_incomplete_albums.py`, then lets you pick which
  incomplete albums to fill.
- **Undo** - the same list/revert as `undo_batch.py`, with a click instead
  of a batch id.
- **Dashboard** - the same page `dashboard.py` generates, rendered live.
- **Settings** - every `config.py` path, Navidrome/`claude`-CLI status, and
  a form for `set_music_root.py`. Navidrome credentials stay CLI-only on
  purpose (`set_navidrome_credentials.py`) - the password should never pass
  through a browser form.
- **Get New Music** - runs the actual recommendation pipeline
  (`.claude\skills\music-pipeline\SKILL.md`, unmodified) through a headless
  `claude` CLI call instead of a chat session, bridging the same
  confirm-before-fetching gate through the browser: one headless call builds
  and ranks a candidate list and stops, you approve it on the page, and a
  second headless call fetches/tags/organizes only what you approved -
  nothing downloads without that click. Requires the standalone CLI:
  ```
  npm install -g @anthropic-ai/claude-code
  claude --version
  ```
  Asking Claude Code directly in chat ("get me some new music") still works
  exactly as before - this page is an alternative, not a replacement. The job
  status page shows real progress as it happens (which tool is running, a
  one-line summary after each turn) instead of sitting blank until the whole
  multi-subagent run finishes - a Phase 1 fan-out can genuinely take a few
  minutes, so this is what tells you it's actually working, not stuck.
- **Import Playlist** - upload an Exportify CSV export of a Spotify playlist
  and a name; checks every track against Navidrome, shows how many are
  already owned vs. missing, and on confirmation fetches whatever's missing
  and builds a Navidrome playlist with the whole thing in its original order
  (`import_exportify_playlist.py`). Same confirm-before-fetching shape as
  Find Gaps - nothing downloads until you approve the missing-track list.
- **Playlist** - the same bridge pattern as Get New Music, but for the
  `music-playlist` skill: give a few seed `"Artist - Title"` tracks and a
  name, one headless `claude` call proposes a similarity-based tracklist from
  your owned library, you check/uncheck tracks and confirm, then
  `navidrome_playlist.py` creates the actual Navidrome playlist - no second
  headless call needed for that last step, it's purely mechanical. Same
  `claude` CLI requirement as Get New Music.

Binds to `127.0.0.1` only - it shells out to `yt-dlp`/`claude` and manages a
local file library, so don't expose it to your LAN.

**Windows troubleshooting:** if Get New Music or Playlist fail with "claude
CLI not found on PATH" even though `claude --version` works fine in your own
terminal, it's a known Windows quirk, not a real missing-install problem -
`claude` installs as an npm `.cmd` shim, and Windows' own handling of
`.cmd`/`.bat` files breaks if any folder in the path (most commonly your
Windows username) contains an `&`. `webapp.py` already works around this by
resolving straight to the real `claude.exe` the shim wraps instead of
launching the shim itself, so this shouldn't come up - but if it ever does
again after a `claude-code` update changes where that inner `.exe` lives,
`_resolve_claude_exe()` in `webapp.py` is where to fix it.

## Safety

Nothing is ever hard-deleted. Removed or reverted files land in the
configured Trash folder - that includes `remove_music.py`, the same as
`undo_batch.py`. Every add/organize/fetch/undo/remove action is logged in
the track log CSV with a batch id, so `undo_batch.py --list` can always find
and revert a specific run.

Trash itself isn't meant to be permanent storage, though - run
`python cleanup_trash.py` occasionally (dry run by default, `--yes` to
actually delete) to purge anything sitting in it past a cutoff.

## Not included

`_archive/` holds older one-off scripts that predate this pipeline and
aren't part of the maintained toolset - left as-is, not updated for the
`config.py` changes above.
