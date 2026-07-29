---
name: music-pipeline
description: Runs this user's personal music-recommendation pipeline for their library at D:\Music\OrganizedMusic - a fan-out of cheap subagents builds candidate recommendations from three angles (owned library, Navidrome play history, wildcard discovery), a stronger subagent merges/dedupes them, the user confirms, then a fan-out of cheap subagents fetches/tags/organizes the approved list via the scripts in C:\code\Music. Use this whenever the user asks for new music, wants recommendations, or says things like "get me some new music," "recommend some songs," "find music I don't have yet," "run the music pipeline," or "grab some new tracks" - even if they don't name the skill or say "pipeline" explicitly.
---

# Music Pipeline

Nine subagents across three phases, each stage's verbose output (a 100+ artist
library dump, Navidrome API responses, a wall of yt-dlp logs) staying
contained in that subagent's own context instead of piling into the main
conversation. Only short, decision-relevant reports come back to you between
phases.

## Direct requests skip Phase 1

If the user names a specific artist/album/track directly ("grab Waterparks'
new album", "get me this specific song") there's no recommendation judgment
to make - skip straight to Phase 3 with the tracks they named.

## Setup check (once per session, before Phase 1)

`navidrome_top.py` (including its `--scan` flag), the `--no-organize`/
`--batch` flags on `fetch_recommendations.py`, and `log_suggestions.py`
should already exist. If any is missing, stop and tell the user before
improvising a replacement - don't silently fall back to a different data
source or skip the concurrency-safety flag.

## Phase 0 - Deterministic context (no subagents)

Cheap and deterministic, no reason to spend subagent tokens re-deriving it:
```
cd C:\code\Music && python library_summary.py
cd C:\code\Music && python navidrome_top.py --limit 30
```
If `navidrome_top.py` exits non-zero (credentials not set up via
`set_navidrome_credentials.py`, unreachable server), tell the user and
continue the pipeline without the most-played agent rather than blocking the
whole run.

If `library_summary.py` prints nothing (no artist folders under
`OrganizedMusic` yet) or errors because that folder doesn't exist at all,
treat it as a signal this is a new/empty library - Phase 0.5 uses that
signal to pre-select "new" on the library-status question instead of
defaulting to "existing."

Also pull what's been suggested in recent runs, so Phase 1 doesn't
recommend the same tracks again just because they weren't fetched last time
(cut in Phase 2, declined by you, or the whole run was cancelled):
```
python -c "import music_log; print('\n'.join(music_log.read_recent_suggestions()))"
```
Empty output just means no recent history - nothing to pass into Phase 1.

Also pull the artist blacklist (artists removed via `remove_music.py` who the
user explicitly said not to recommend again - a hard exclusion, unlike the
advisory recent-suggestions list above):
```
python -c "import music_log; print('\n'.join(music_log.read_blacklisted_artists()))"
```
Empty output just means nothing's blacklisted - nothing to pass into Phase 1.

Also pull the recommendation-cutoff year, if the user has set one on the
Settings page's "Recommendation cutoff" field (see `webapp.py`'s
`/settings/min-artist-year`, backed by `config.MIN_ARTIST_YEAR`):
```
python -c "import config; print(config.MIN_ARTIST_YEAR or '')"
```
Empty output means no cutoff is set - Phase 1 recommends from any era, same
as before this existed.

Mint the batch id that every later stage will log and fetch under:
```
python -c "import music_log; print(music_log.new_batch_id())"
```
Keep this `batch_id` - reuse it through every later logging and fetch call
this run, so `undo_batch.py` can revert the whole run as one unit.

## Phase 0.5 - Confirm run parameters

Still the main conversation, not a spawned Agent - only the main conversation
can talk to the user, and this step's whole job is confirming with them
before Phase 1's agents spawn.

The first thing this step settles is library status - existing or new/empty
- since that changes what every other option is grounded in. Phase 0 already
signals this: pass `--new-library` when launching the dialog below if
`library_summary.py` came back empty or errored, so it opens pre-selected
"New / empty library" instead of asking from scratch.

Parse the user's original request for what they stated: their library
status if they mentioned it (e.g. "I don't have any music yet"), a few
genres/artists they like if this is a new library, a total final track
count, an amount of raw songs to grab, and/or any of the 7 recommendation
types they want to skip. Launch the confirm dialog with whatever you parsed
pre-filled, so confirming is a click instead of a retype:
```
cd C:\code\Music && python confirm_run_params.py --count <N> --grab <N> --exclude <type> <type> ... [--new-library] [--seed "<text>"]
```
Omit whichever flags weren't parsed or signaled - the dialog opens with
those fields blank/existing/all-checked, matching today's defaults. The 7
type keys, in the order they appear in Phase 1: owned-taste, most-played,
wildcard-adjacent-genres, wildcard-deep-cuts, wildcard-influencer-adjacent,
wildcard-trending, wildcard-different-era.

The dialog's library-status question is two radio buttons - "Existing
library" or "New / empty library" - confirmed rather than silently assumed,
since it changes how every recommendation type below is grounded. Selecting
"New / empty library" enables a free-text seed field ("genres/artists you
like") that's otherwise disabled; Confirm is blocked with an inline error
until that field has something in it, since a new-library run has nothing
else to seed recommendations from.

The dialog also has two numeric fields, each digits-only (the entry boxes
reject any non-digit keystroke, so there's nothing to sanitize on the way
back) and each hard-capped - a value over the cap shows an inline error and
blocks Confirm rather than silently clamping:
- **Total final count** - how many tracks this run should end up with after
  Phase 2 filtering. Blank = open-ended. Capped at 200.
- **Amount of songs to grab** - how many raw candidates Phase 1 should fetch
  before filtering. Blank = automatic (Phase 1 derives it from the final
  count, see below). Capped at 300.

When both fields are filled in, the final count also can't exceed the grab
count - you can't end up with more finished tracks than raw candidates you
told it to fetch. That, too, shows an inline error and blocks Confirm rather
than silently adjusting either number. The check only applies when both are
set; a blank grab count (automatic) or blank final count (open-ended) never
trips it.

The dialog blocks until the user clicks Confirm or Cancel (or closes the
window, same as Cancel), then prints one line of JSON to stdout and exits 0
(confirmed) or 1 (cancelled), e.g. for an existing-library run:
```json
{"cancelled": false, "desired_count": 7, "grab_count": null, "included_types": ["owned-taste", "most-played", "wildcard-adjacent-genres", "wildcard-deep-cuts", "wildcard-influencer-adjacent", "wildcard-trending", "wildcard-different-era"], "library_mode": "existing", "seed_taste": null}
```
and for a new-library run:
```json
{"cancelled": false, "desired_count": 7, "grab_count": null, "included_types": ["owned-taste", "most-played", "wildcard-adjacent-genres", "wildcard-deep-cuts", "wildcard-influencer-adjacent", "wildcard-trending", "wildcard-different-era"], "library_mode": "new", "seed_taste": "pop punk, hyperpop, Waterparks, 100 gecs"}
```
If the process exits 1 (cancelled) or errors (no display available, tkinter
missing), don't block the run on it - fall back to asking in chat instead:
library status first, then whichever of the other things weren't already
answered - short questions, not an essay.

This step produces five values that Phase 1 (and, for the final count,
Phase 2) read:
- **Desired count** - the JSON's `desired_count`, or absent/null if the
  field was left blank. Absent means open-ended, exactly like today.
- **Grab count** - the JSON's `grab_count`, or absent/null if left blank.
  Absent means Phase 1 falls back to its own 2-3x-of-desired-count estimate.
- **Included types** - the JSON's `included_types`, defaults to all 7 when
  nothing was excluded.
- **Library mode** - the JSON's `library_mode`, `"existing"` (the default,
  same as today) or `"new"`.
- **Seed taste** - the JSON's `seed_taste`, the free-text genres/artists the
  user entered. Present only when library mode is `"new"`; null otherwise.

This is the landing place for future run-time options, too - if a new
pre-Phase-1 option gets added later, it belongs on this dialog (a new field
on `confirm_run_params.py`), not scattered into Phase 1's spawn logic.

Skipped entirely by the "Direct requests skip Phase 1" path above - a named
artist/track has no recommendation judgment to configure.

## Phase 1 - Recommend (agents spawned together, set driven by Phase 0.5)

Spawn one Agent (`subagent_type: general-purpose`) per type Phase 0.5
included, all in a single message so they run in parallel. A type Phase 0.5
excluded is simply not spawned this run - it isn't replaced by an extra
agent of another type, so a smaller raw candidate pool for that run is
expected and fine.

Every type below is grounded in a **taste context**: the `library_summary.py`
output when Phase 0.5's library mode is `existing` (today's behavior,
unchanged), or Phase 0.5's `seed_taste` text when library mode is `new`. Pass
whichever one applies into each agent's prompt in place of the other.

If Phase 0's `read_recent_suggestions()` call returned anything, embed that
list in every Phase 1 agent's prompt too, alongside the taste context, with
an instruction like: "the following tracks were already suggested in a
recent run - don't recommend them again unless you have a genuinely strong
reason to." This is advisory, not a hard exclusion like the owned-library
dedup above - a track can resurface if an agent has good reason (e.g. it's
central enough to the taste context that avoiding it entirely would be
worse than a repeat).

If Phase 0's `read_blacklisted_artists()` call returned anything, embed that
list in every Phase 1 agent's prompt too, as a **hard exclusion** - unlike the
recent-suggestions list above, there's no "unless you have a strong reason to"
here. Tell every agent explicitly: "never suggest a track by any of these
artists, under any circumstances - the user has removed their music and asked
not to see it recommended again." These artists came from `remove_music.py`,
where removing an artist optionally blacklists them going forward.

If Phase 0's cutoff-year check returned a value, embed it in every Phase 1
agent's prompt **except the wildcard-different-era agent** (its whole job is
deliberately surfacing an older decade - a cutoff would fight its own
purpose). Frame it as advisory, not a hard rule like the blacklist above - an
agent can't reliably verify an artist's exact debut year from its own
knowledge, so overblocking a real match is worse than the occasional miss:
"lean away from recommending an artist you believe debuted before {year},
unless they're a well-known act still actively releasing new music - when
you're not confident either way, it's fine to include them anyway." This
exists because the user found some past recommendations skewed toward older
artists they'd rather not add more of.

The 7 types, each keeping its original angle:

1. **Owned-taste agent** (model: **haiku**) - given the taste context
   embedded directly in its prompt (not re-derived by scanning files itself,
   which is what would blow up its context), ask for tracks that fit it. In
   `existing` mode, also exclude anything already in that owned-library
   list; in `new` mode there's nothing owned yet to exclude, so skip that
   part and just ask for a good starter set matching the stated genres/
   artists.
2. **Most-played agent** (model: **haiku**, skip if Phase 0's
   `navidrome_top.py` call failed, Phase 0.5 excluded it, or library mode is
   `new` - a new library has no play history yet to draw from) - given the
   `navidrome_top.py` output embedded in its prompt, ask for tracks similar
   to the heaviest rotation that aren't already in the owned-library summary
   (embed that too, for the dedup check).
3-7. **Five wildcard-discovery agents** (model: **haiku**, spawned as
   separate Agent calls, one per included angle) - each gets the taste
   context (so it doesn't recommend what's already owned, or - in `new`
   mode - so it stays grounded in the stated genres/artists) and a
   *distinct* discovery angle so the included ones don't converge on the
   same obvious picks: (a) adjacent/neighboring genres, (b) deep cuts and
   B-sides from artists already owned (the stated seed artists, in `new`
   mode), (c) artists that influenced or are commonly cited alongside owned
   artists (the seed artists/genres, in `new` mode), (d) currently trending
   in the same scene, (e) a different era/decade of the same genres owned
   (the seed genres, in `new` mode). Tell each of them explicitly: it's fine
   to include a track you're not 100% certain exists - don't spend effort
   verifying, that happens later.

**Sizing the asks:** when Phase 0.5 has neither a desired count nor a grab
count (the default, same as today), ask for the fixed counts this pipeline
has always used - 8 for owned-taste, 8 for most-played, 10 for each
included wildcard angle.

Otherwise, work out a total raw-candidate target first, then split it evenly
across however many types are included this run:
- If Phase 0.5 has a grab count, that number *is* the raw-candidate target -
  use it directly instead of estimating one.
- Otherwise, if Phase 0.5 has a desired count but no grab count, estimate
  the target as roughly 2-3x the desired count - headroom for Phase 2's
  dedup/owned/fabrication filtering.

If a type's share of that target would mean asking a single agent for an
unreasonably long list, spawn more than one agent for that type instead,
each covering part of the share - the same "spawn N agents to match the
workload" pattern Phase 3 uses when it fans the fetch step out into blocks
of 5, applied here to matching the raw-candidate target instead of a fixed
list length.

Log the batch after all agents return (`<N>` is however many agents actually
spawned this run):
```
python -c "import music_log; music_log.log_event('<batch_id>', 'recommend', 'generated', query='agents=<N>', note='model=haiku xN')"
```
Also log each agent's usage - every Agent call's result includes a usage
report (`subagent_tokens`, `duration_ms`); log one row per agent that
actually ran, with its own role name (an excluded type never ran, so it has
nothing to log):
```
python -c "import music_log; music_log.log_agent_usage('<batch_id>', 'phase1_recommend', 'owned-taste', 'haiku', <tokens>, <duration_ms>)"
python -c "import music_log; music_log.log_agent_usage('<batch_id>', 'phase1_recommend', 'most-played', 'haiku', <tokens>, <duration_ms>)"
python -c "import music_log; music_log.log_agent_usage('<batch_id>', 'phase1_recommend', 'wildcard-adjacent-genres', 'haiku', <tokens>, <duration_ms>)"
```
(one call per agent that ran, `agent_role` naming the angle it covered, same
pattern for whichever other wildcards were included - and, if a type was
split across multiple agents to hit a scaled-up target, one call per agent
with the same `agent_role`)

## Phase 2 - Merge and rank (1 agent)

Spawn one Agent (`subagent_type: general-purpose`, model: **sonnet** - this
step needs real judgment, not mechanical execution) with all the raw lists
plus the owned-library summary embedded in its prompt. Ask it to:
- Drop anything already owned (case/whitespace-insensitive artist+title
  match against the owned-library summary). In a `new`-library-mode run
  there's no owned-library summary to check against, so this is naturally a
  no-op - nothing gets dropped here.
- Drop anything by a blacklisted artist (case-insensitive), if Phase 0 found
  any - a backstop in case a Phase 1 agent missed its hard-exclusion
  instruction, not the primary enforcement of it.
- Merge duplicates across the lists (the same track suggested by multiple
  agents is a positive signal, not noise - keep one copy, note it was
  cross-recommended).
- No fixed target count. Keep every track that's a genuinely good fit for
  this listener's taste - don't trim a good list down to hit a number, and
  don't pad a short list with weak filler to look more thorough.
- Be skeptical of anything that looks fabricated (an oddly specific title, an
  artist/title pairing that doesn't quite sound real) - drop it unless
  reasonably confident it's a real, released track. Phase 3's fetch step
  still does a final existence check before downloading as a safety net, but
  this stage should already be doing the real filtering, not waving
  everything through on the assumption fetch will clean it up.
- Return a numbered list, each with a one-line reason it made the cut.
- If Phase 0.5 confirmed a desired count for this run, honor that instead of
  the open-ended default above: trim the merged list down to exactly that
  many tracks, keeping the strongest fits by the same judgment used above.
  If fewer than that many tracks survive filtering, return however many
  genuinely good ones there are and say plainly this run came up short of
  the requested count - don't pad the list with weak filler to hit the
  number.

Log this agent's usage the same way as Phase 1:
```
python -c "import music_log; music_log.log_agent_usage('<batch_id>', 'phase2_merge', 'merge-rank', 'sonnet', <tokens>, <duration_ms>)"
```

Log the merged list itself too, right after Phase 2 returns and before the
user confirms - this is what feeds `read_recent_suggestions()` in a future
run's Phase 0, so it has to capture what was actually shown to the user,
regardless of whether they go on to approve it, decline it, or cancel the
whole run:
```
cd C:\code\Music && python log_suggestions.py <batch_id> "Artist - Title" "Artist2 - Title2" ...
```

## Confirm before fetching

Show the merged, ranked list to the user before anything downloads -
downloading needs their go-ahead each time, and this is the cheapest point to
catch something that looks off (wrong artist, a title that sounds made up)
before it costs an actual download.

## Phase 3 - Fetch, tag, organize (fan-out in blocks of 5)

Once approved, split the approved list into blocks of up to 5 tracks. Spawn
one Agent per block (`subagent_type: general-purpose`, model: **haiku** -
mechanical, just running a script and reporting what happened) in a single
parallel message. Every block passes the same shared `batch_id` from Phase 0
and `--no-organize`, so organizing happens exactly once, after every block
finishes:
```
cd C:\code\Music && python fetch_recommendations.py --batch <batch_id> --no-organize "Artist - Title" "Artist2 - Title2" ...
```
Add `--album "Album Name"` to every block's command if the request was tied
to one specific album, so every track lands in that album's folder instead
of scattering into Singles.

After every block agent has returned, run the organize step yourself
(sequentially, once, not from a subagent - running it more than once at a
time is exactly the race `--no-organize` exists to avoid):
```
cd C:\code\Music && python organize_new_music.py --batch <batch_id>
```

Then trigger a Navidrome scan, so the newly-organized tracks actually show
up in the app instead of waiting for Navidrome's own scan schedule:
```
cd C:\code\Music && python navidrome_top.py --scan
```
Best-effort, same as the Phase 0 `navidrome_top.py` call - if it exits
non-zero (Navidrome not configured, unreachable), mention it in the summary
but don't treat it as a run failure; the files are already organized either
way.

Have each block agent report back in under 100 words: what was added, what
failed, and explicitly flag anything that looks like a wrong-artist or
wrong-song mismatch (fetch_recommendations.py already rejects most bad
matches internally - its `--selftest` documents the exact failure modes it
guards against - but a second look is cheap insurance). Summarize all block
reports together for the user in one short message.

Log each block agent's usage the same way as the earlier phases (`phase` =
`phase3_fetch`, `agent_role` = e.g. `block-1`):
```
python -c "import music_log; music_log.log_agent_usage('<batch_id>', 'phase3_fetch', 'block-1', 'haiku', <tokens>, <duration_ms>)"
```

## Dashboard

`python dashboard.py` regenerates the dashboard HTML file (path configurable
via `config.py` / `MUSIC_DASHBOARD_PATH`) from the track and agent-usage
logs - batches, tracks added/duplicate/failed, and estimated cost/tokens per
agent. Mention it's available after a run; only actually run it if the user
asks to see it.

## If something still looks wrong

```
python undo_batch.py --list          # find the batch
python undo_batch.py <batch_id>      # revert it to Trash - nothing is hard-deleted
```

## Maintenance

`python cleanup_trash.py` permanently deletes anything in the Trash folder
older than 30 days (dry run by default, `--yes` to actually delete) - Trash
is a safety net for undo/dedup, not permanent storage. Not part of the
regular pipeline run; mention it exists, only run it if the user asks.
