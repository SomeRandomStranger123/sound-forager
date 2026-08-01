---
name: music-pipeline
description: Runs this user's personal music-recommendation pipeline for their library at D:\Music\OrganizedMusic - a fan-out of cheap subagents builds candidate recommendations from three angles (owned library, Navidrome play history, wildcard discovery), a stronger subagent merges/dedupes them, the user confirms, then a fan-out of cheap subagents fetches/tags/organizes the approved list via the scripts in C:\code\Music. Use this whenever the user asks for new music, wants recommendations, or says things like "get me some new music," "recommend some songs," "find music I don't have yet," "run the music pipeline," or "grab some new tracks" - even if they don't name the skill or say "pipeline" explicitly.
---

# Music Pipeline

Up to six subagents across three phases (down from the original nine - the
five wildcard-discovery angles now consolidate into one or two agents instead
of five, see Phase 1), each stage's verbose output (a 100+ artist library
dump, Navidrome API responses, a wall of yt-dlp logs) staying contained in
that subagent's own context instead of piling into the main conversation.
Only short, decision-relevant reports come back to you between phases. Most
Phase 1/2 agents also get a small artists-only library list instead of the
full artist:albums dump (see Phase 1) - re-embedding that full dump into
every agent's prompt used to be the run's dominant token cost.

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
cd C:\code\Music && python library_summary.py --artists-only
cd C:\code\Music && python library_summary.py
cd C:\code\Music && python navidrome_top.py --limit 30
```
The first call (artists-only, just artist names) is the light taste context
embedded in most Phase 1/2 agents' prompts. The second (full artist:albums
dump) is only needed by the wildcard-deep-cuts agent, which has to know which
albums are owned to pick deep cuts from them - every other agent embedding
the full dump was paying for album detail it never used.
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

Also check the running cost budget, if the user has set one via
`MUSIC_COST_BUDGET` (see `config.py`) - off by default, same as
`MIN_ARTIST_YEAR`. This is exact dollar cost from the same DB
`log_agent_costs.py` writes to, not a token guess:
```
python -c "import music_log, config; print(music_log.cost_used_since(24)); print(config.MUSIC_COST_BUDGET or '')"
```
Two lines out, printed separately rather than as one f-string - nesting
quotes or a `\t` inside a `-c` f-string breaks under both PowerShell and
cmd quoting. An empty second line means no budget is set - skip the rest of
this check silently, exactly like today. Otherwise, compare the first number
(exact dollar cost of this pipeline's subagents in the last 24 hours) against
the budget:
- **At or past 80% of budget** - before Phase 1 spawns anything, tell the
  user plainly in chat, e.g. "You've spent ~$0.62 on this pipeline in the
  last 24 hours, approaching your configured budget of $0.75 - continue
  anyway?", and wait for a yes.
- **At or past 100% of budget** - say so explicitly and suggest trimming
  scope (fewer wildcard types, or a lower grab count via
  `confirm_run_params.py`) rather than silently running at full scale.
- **Below 80%** - no need to mention it, proceed as normal.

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

Up to **4** agents this phase now, not one per type - the 5 wildcard angles
consolidate into at most 2 spawns (see below), since each extra spawn pays
fixed per-agent overhead on top of whatever context it's given. All agents
run in a single message so they execute in parallel. A type Phase 0.5
excluded simply isn't asked for anywhere - it isn't replaced by an extra
angle elsewhere, so a smaller raw candidate pool for that run is expected
and fine.

Every type below is grounded in a **taste context** - but not the same one
for every agent, since most types only need to know WHICH ARTISTS are
already owned, not the full discography:
- **Light taste context** (owned-taste, most-played, and every wildcard angle
  except deep-cuts): the `library_summary.py --artists-only` output (existing
  mode) or Phase 0.5's `seed_taste` text (new mode). Recommending stylistically
  similar new material doesn't need album-level detail - the agent already
  knows a familiar artist's style from its own knowledge; the artist list is
  only there so it doesn't re-suggest someone already owned.
- **Full taste context** (wildcard-deep-cuts only): the full `library_summary.py`
  output (existing mode) or `seed_taste` (new mode) - this angle's whole job
  is picking deep cuts from an owned artist's back catalog, so it needs to
  know which albums are owned.
Pass whichever taste context applies (light vs. full, existing vs. new) into
each agent's prompt in place of the other - never both.

If Phase 0's `read_recent_suggestions()` call returned anything, embed that
list in every Phase 1 agent's prompt too, alongside its taste context, with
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
agent's prompt **except the different-era angle** (its whole job is
deliberately surfacing an older decade - a cutoff would fight its own
purpose; if different-era is folded into the wildcard-light agent below,
scope the exclusion to just that angle's section of the prompt, not the
whole agent). Frame it as advisory, not a hard rule like the blacklist above
- an agent can't reliably verify an artist's exact debut year from its own
knowledge, so overblocking a real match is worse than the occasional miss:
"lean away from recommending an artist you believe debuted before {year},
unless they're a well-known act still actively releasing new music - when
you're not confident either way, it's fine to include them anyway." This
exists because the user found some past recommendations skewed toward older
artists they'd rather not add more of.

The 7 types, now spawned as at most 4 agents:

1. **Owned-taste agent** (model: **haiku**) - given the light taste context
   embedded directly in its prompt (not re-derived by scanning files itself,
   which is what would blow up its context), ask for tracks that fit it. In
   `existing` mode, also exclude anything already in that owned-artist list;
   in `new` mode there's nothing owned yet to exclude, so skip that part and
   just ask for a good starter set matching the stated genres/artists.
2. **Most-played agent** (model: **haiku**, skip if Phase 0's
   `navidrome_top.py` call failed, Phase 0.5 excluded it, or library mode is
   `new` - a new library has no play history yet to draw from) - given the
   `navidrome_top.py` output and the light taste context (for the dedup
   check) embedded in its prompt, ask for tracks similar to the heaviest
   rotation that aren't already owned.
3. **Wildcard-light agent** (model: **haiku**, one spawn covering every
   included angle from {adjacent-genres, influencer-adjacent, trending,
   different-era} as clearly labeled sections within a single prompt, not
   separate agents) - given the light taste context, ask for a *distinct*
   discovery angle per section so the included ones don't converge on the
   same obvious picks: (a) adjacent/neighboring genres, (b) artists that
   influenced or are commonly cited alongside owned artists (seed
   artists/genres, in `new` mode), (c) currently trending in the same scene,
   (d) a different era/decade of the same genres owned (seed genres, in
   `new` mode). Skip this agent entirely if Phase 0.5 excluded all four.
4. **Wildcard-deep-cuts agent** (model: **haiku**, spawned separately from
   wildcard-light because it needs the heavier full taste context) - deep
   cuts and B-sides from artists already owned (the stated seed artists, in
   `new` mode). Skip if Phase 0.5 excluded it.
Tell agents 3 and 4 explicitly: it's fine to include a track you're not 100%
certain exists - don't spend effort verifying, that happens later.

**Sizing the asks:** when Phase 0.5 has neither a desired count nor a grab
count (the default, same as today), ask for the fixed counts this pipeline
has always used - 8 for owned-taste, 8 for most-played, 10 for each included
wildcard angle (so wildcard-light asks for 10 per included section, not 10
total).

Otherwise, work out a total raw-candidate target first, then split it evenly
across however many types are included this run (still one share per type,
even though several types now land in the same agent call):
- If Phase 0.5 has a grab count, that number *is* the raw-candidate target -
  use it directly instead of estimating one.
- Otherwise, if Phase 0.5 has a desired count but no grab count, estimate
  the target as roughly 2-3x the desired count - headroom for Phase 2's
  dedup/owned/fabrication filtering.

If a type's share of that target would mean asking for an unreasonably long
list from one agent, spawn an extra agent covering just the overflow instead
- the same "spawn N agents to match the workload" pattern Phase 3 uses when
it fans the fetch step out into blocks of 5, applied here to matching the
raw-candidate target instead of a fixed list length. This is the only reason
Phase 1 should ever exceed 4 agents.

Log the batch after all agents return (`<N>` is however many agents actually
spawned this run):
```
python -c "import music_log; music_log.log_event('<batch_id>', 'recommend', 'generated', query='agents=<N>', note='model=haiku xN')"
```
Also log this phase's exact agent cost - run this ONCE, after every Phase 1
agent has returned, not once per agent. It finds every subagent transcript
Claude Code wrote for this session that hasn't been logged yet (one per
agent that actually ran - an excluded type never ran, so it has nothing to
find), prices each one from its own real input/output/cache token usage, and
writes one row per agent to the exact-cost DB:
```
cd C:\code\Music && python log_agent_costs.py --batch <batch_id> --phase phase1_recommend
```
It prints one line per agent it just logged (role, model, exact cost) plus a
phase total - relay that to the user if they're curious about cost, but
don't block the run on it. A failure here (e.g. the subagents directory
couldn't be found) is worth mentioning, not a run failure - the
recommendations themselves are unaffected either way.

## Phase 2 - Merge and rank (1 agent)

Spawn one Agent (`subagent_type: general-purpose`, model: **sonnet** - this
step needs real judgment, not mechanical execution) with all the raw lists
plus the owned-artist list embedded in its prompt. Use the same
`library_summary.py --artists-only` output from Phase 0 here, not the full
dump - this check only ever matched on artist anyway (the library summary
has no track titles to match a title against), so the full album detail
added nothing but tokens. Ask it to:
- Drop anything by an already-owned artist (case/whitespace-insensitive match
  against the owned-artist list). In a `new`-library-mode run there's no
  owned-artist list to check against, so this is naturally a no-op - nothing
  gets dropped here.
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

Log this phase's exact agent cost the same way as Phase 1:
```
cd C:\code\Music && python log_agent_costs.py --batch <batch_id> --phase phase2_merge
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

Log this phase's exact agent cost the same way as the earlier phases, once
after every block agent has returned (not once per block):
```
cd C:\code\Music && python log_agent_costs.py --batch <batch_id> --phase phase3_fetch
```

## Dashboard

`python dashboard.py` regenerates the dashboard HTML file (path configurable
via `config.py` / `MUSIC_DASHBOARD_PATH`) from the track log and both
agent-cost sources - batches, tracks added/duplicate/failed, and an exact
per-agent cost breakdown per batch (plus a lifetime total) from
`log_agent_costs.py`'s DB. Mention it's available after a run; only actually
run it if the user asks to see it.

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
