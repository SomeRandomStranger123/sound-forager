---
name: music-age-lookup
description: Fast, best-effort alternative to querying MusicBrainz/iTunes for artist debut years and album release years - fans out several subagents to answer from their own training knowledge instead of hitting a rate-limited public API, since that's the actual bottleneck a Library-page "Refresh via API" button runs into. Used by webapp.py's /library/refresh-ages/ai route, headlessly. Results are a recalled guess, not a verified lookup - never trigger this from a chat request for a single artist/album (just answer directly); it exists purely to batch-fill many gaps in music_age.py's persistent cache at once, faster than the rate-limited APIs can.
---

# Music Age Lookup (AI)

Answers "what year did this come out" for a batch of artists/albums from
model knowledge alone - no MusicBrainz, no iTunes, no Bash, no WebSearch. The
entire point of this skill existing is to skip the ~1-3 second per-lookup
rate limit those APIs require; a subagent that turns around and shells out to
verify defeats that and should not do so.

## Scope: only the given gaps, nothing else

The caller (webapp.py) already checked `music_age.py`'s cache and passes in
exactly the artists/albums that have no cached year at all yet
(`music_age.missing_entries`) - never re-derive or re-check that list
yourself, and never look up anything not on it.

## Phase 1 - Fan out (subagents spawned together)

Before spawning anything, state in one sentence how many items were given
and how you're splitting them (e.g. "Looking up 214 items across 9 batches
of ~24 each"). This call runs headlessly with no chat window for the person
waiting to glance at - a caller reading the job log needs that one line to
know the run actually started and isn't hung, since a batch of subagents can
go quiet for 30-60s while they think, with nothing else streaming out.

Split the given list into batches - a batch size around 25-30 items per
agent keeps each subagent's prompt small, capped at roughly 10 parallel
agents total (scale batch size up, not agent count, if the list is larger
than that would cover). Spawn one Agent per batch (`subagent_type:
general-purpose`, model: **haiku** - recalling a fact, not reasoning), all in
a single message so they run concurrently - concurrency is the entire reason
this path is faster than the rate-limited APIs.

Every agent's prompt must say, explicitly:
- Answer only from your own training knowledge. Do not use Bash, WebSearch,
  or any tool to look anything up or verify an answer - that would just
  reintroduce the rate-limited round-trip this skill exists to avoid.
- For an artist: the year of their earliest released music (a debut
  single/EP/album/mixtape - whichever came first), not their birth year and
  not a band's formation year if that predates their first release.
- For an album: its original release year (the first time it came out, not
  a later deluxe/anniversary reissue).
- If you're not confident, answer `null` - a wrong guess is worse than no
  answer, since this feeds a "how old is this artist" display the user acts
  on directly.
- Return a JSON object mapping each given item to a year or `null`, nothing
  else in the reply.

Log this run's exact agent cost once, after every batch agent has returned
(not once per batch) - same pattern `music-pipeline` uses for its own
subagents. It finds every subagent transcript for this session that hasn't
been logged yet, prices each one from its own real token usage, and writes
one row per batch agent to the exact-cost DB, using the batch id given in
the prompt:
```
cd C:\code\Music && python log_agent_costs.py --batch <batch_id> --phase age_lookup
```
This is what makes an AI-lookup run's exact dollar cost show up in the
Dashboard's totals alongside the recommendation pipeline's - skipping it
would make this path look free, which it isn't.

## Phase 2 - Merge (no subagent, deterministic)

Once every batch has reported back, state in one sentence that all of them
returned and merging is underway (e.g. "All 9 batches back, merging now") -
same reasoning as the Phase 1 narration line: it's the last thing the log
shows before the final result block, so it should say the run is finishing,
not just go silent.

Combine every batch's answers into one result. If two agents somehow
answered the same item differently (shouldn't happen if batches don't
overlap, but don't assume), prefer whichever answer isn't `null`.

End your final message with exactly one block in this exact format, and
nothing else after it:

```
===AGE_RESULT_JSON===
{"artists": {"Artist Name": 1994, "Unknown Artist": null}, "albums": [{"artist": "Artist Name", "album": "Album Name", "year": 2003}]}
===END_AGE_RESULT_JSON===
```

`artists` covers every artist-level item given (keyed by the exact name
passed in); `albums` is a flat list covering every album-level item given.
Every item passed in must appear in the result, even if its answer is
`null` - the caller treats a missing key as "the run didn't get to this one"
and won't cache it, which just means it'll be asked again next time.
