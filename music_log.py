# Music Pipeline - Shared Logger
# SomeRandomStranger123
# 7/25/2026
# Shared append-only log used by organize_new_music.py, fetch_recommendations.py,
# undo_batch.py, and dashboard.py. One row per file per stage, so you can always
# answer "what got added, when, and as part of which batch" - and undo a batch
# you don't like. Also holds two generations of per-agent cost tracking for the
# music-pipeline/music-age-lookup skills' Claude Code subagents:
#   - log_agent_usage() - the legacy CSV log (AGENT_LOG_PATH). Estimated cost
#     from a single blended token count. Frozen as of 2026-07-31 - nothing new
#     writes here, kept only so old rows aren't lost.
#   - log_agent_usage_exact() - the current SQLite log (AGENT_DB_PATH), written
#     by log_agent_costs.py. Exact cost computed from each agent's own real
#     input/output/cache token counts, read straight from its transcript file.
# This pipeline runs through a Claude Code session, not a metered API key, so
# there's no actual per-token bill - even the exact figures are "what this
# would cost at current Anthropic API list pricing", for comparison only.

# Import necessary modules
import csv
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta

from config import LOG_PATH, AGENT_LOG_PATH, AGENT_DB_PATH, BLACKLIST_PATH, SIZE_LOG_PATH

# Set global variables - track log
# LOG_PATH and AGENT_LOG_PATH come from config.py (env-var overridable).
FIELDS = ["timestamp", "batch_id", "stage", "status", "query", "artist", "title", "album", "dest_path", "note", "size"]  # Column order for the track log. "size" appended at the end (blank for every stage but "remove") so a pre-existing log's already-written header/rows aren't reshuffled.

# Set global variables - agent usage log
AGENT_FIELDS = ["timestamp", "batch_id", "phase", "agent_role", "model", "tokens", "duration_ms", "estimated_cost_usd"]  # Column order for the agent usage log.

# Set global variables - artist blacklist
# BLACKLIST_PATH comes from config.py (env-var overridable). Append-only, like the
# track log - blacklisting the same artist twice just adds a second row, harmless
# since read_blacklisted_artists() dedupes on read.
BLACKLIST_FIELDS = ["timestamp", "artist"]  # Column order for the blacklist file.

# Set global variables - storage size history
# SIZE_LOG_PATH comes from config.py (env-var overridable). One row per
# dashboard build, so build_html() can chart library growth over time.
SIZE_FIELDS = ["timestamp", "total_bytes", "artist_count", "album_count"]  # Column order for the size history log.

# Anthropic API list pricing, $ per million tokens, checked 2026-07-25 against
# https://platform.claude.com/docs/en/about-claude/pricing - update if it drifts.
_PRICING_PER_MTOK = {
    "haiku": {"input": 1.00, "output": 5.00},      # Haiku 4.5 input/output rate.
    "sonnet": {"input": 2.00, "output": 10.00},    # Sonnet 5 introductory rate, through 2026-08-31.
    "opus": {"input": 5.00, "output": 25.00},      # Opus rate.
}

# The Agent tool only reports a single combined subagent_tokens figure, not an
# input/output split. This skill's agent calls are prompt-heavy (a large embedded
# library summary or raw candidate list) with short completions (a numbered list),
# so cost is blended assuming roughly this input/output mix - a documented estimate,
# not a measured split. Adjust if real usage looks meaningfully different.
_ASSUMED_INPUT_FRACTION = 0.85  # Fraction of tokens assumed to be input vs output.

_lock = threading.Lock()  # Lock so fetch_recommendations.py can log from multiple worker threads safely.


# Build a sortable batch id from the current timestamp.
def new_batch_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# Append one row to the track log for a single file/stage/status event. `size` is the
# moved file's byte size at the time of the event (remove_music.remove() passes this on
# every "removed" row) - undo_batch.py's restore path compares it against the Trash file's
# current size to catch a Trash filename slot that's since been reused by a different file.
# Left blank by every caller that has no size to log (which read_rows() callers must treat
# as "no check possible", not "confirmed empty file").
def log_event(batch_id, stage, status, query="", artist="", title="", album="", dest_path="", note="", size=""):
    with _lock:
        # Check whether the file exists yet, so we know if a header row is needed.
        is_new = not os.path.exists(LOG_PATH)
        with open(LOG_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            # Write the header row only on first creation.
            if is_new:
                writer.writeheader()
            # Write the actual event row, truncating any overly long note.
            writer.writerow({
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "batch_id": batch_id,
                "stage": stage,
                "status": status,
                "query": query,
                "artist": artist,
                "title": title,
                "album": album,
                "dest_path": dest_path,
                "note": str(note)[:300],
                "size": size,
            })


# Read every row from the track log, or an empty list if it doesn't exist yet.
def read_rows():
    if not os.path.exists(LOG_PATH):
        return []
    with open(LOG_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# Append one row per shortlisted track to the track log, tagged stage="recommend" /
# status="suggested" - lets a later run check what's already been recommended lately
# (see read_recent_suggestions) even for tracks that were cut in Phase 2, declined by
# the user, or never fetched, not just ones that made it all the way into the library.
def log_suggested(batch_id, tracks):
    for artist, title in tracks:
        log_event(batch_id, "recommend", "suggested", artist=artist, title=title)


# Pure windowing/dedup logic behind read_recent_suggestions, split out so it can be
# unit-tested against fake rows in _selftest without touching the real track log file.
def _recent_suggestions_from_rows(rows, limit_batches, max_tracks):
    rows = [r for r in rows if r["stage"] == "recommend" and r["status"] == "suggested"]
    if not rows:
        return []

    # Work out which batch ids count as "recent" - the last N distinct ids seen, in
    # the order they first appear (an append-only log, so that's chronological order).
    batch_order = []
    seen_batches = set()
    for r in rows:
        if r["batch_id"] not in seen_batches:
            seen_batches.add(r["batch_id"])
            batch_order.append(r["batch_id"])
    recent_batches = set(batch_order[-limit_batches:])

    # Walk the rows newest-first, keeping the first (i.e. most recent) occurrence of
    # each artist/title pair and skipping anything outside the recent-batches window.
    seen_pairs = set()
    result = []
    for r in reversed(rows):
        if r["batch_id"] not in recent_batches:
            continue
        key = (r["artist"].strip().lower(), r["title"].strip().lower())
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        result.append(f"{r['artist']} - {r['title']}")
        if len(result) >= max_tracks:
            break
    return result


# Artist/title pairs suggested in the most recent `limit_batches` batches - the cutoff
# is by batch, not row count, so one big batch can't crowd out how far back "recent"
# reaches. Returns "Artist - Title" strings ready to embed directly into a Phase 1
# prompt, most-recently-suggested first, deduped case-insensitively, capped at
# `max_tracks` lines total so a long history doesn't blow up the prompt.
def read_recent_suggestions(limit_batches=5, max_tracks=150):
    return _recent_suggestions_from_rows(read_rows(), limit_batches, max_tracks)


# Append one row blacklisting an artist - a hard "never recommend this again",
# unlike the advisory read_recent_suggestions() above. Safe to call more than
# once for the same artist; read_blacklisted_artists() dedupes on read.
def add_blacklisted_artist(artist):
    with _lock:
        # Check whether the file exists yet, so we know if a header row is needed.
        is_new = not os.path.exists(BLACKLIST_PATH)
        with open(BLACKLIST_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=BLACKLIST_FIELDS)
            # Write the header row only on first creation.
            if is_new:
                writer.writeheader()
            # Write the actual blacklist row.
            writer.writerow({
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "artist": artist.strip(),
            })


# Every distinct blacklisted artist name, lowercased, or an empty set if
# nothing's been blacklisted yet. Lowercased to match the case-insensitive
# comparison fill_gaps.py's EXCLUDE_ARTISTS already uses.
def read_blacklisted_artists():
    if not os.path.exists(BLACKLIST_PATH):
        return set()
    with open(BLACKLIST_PATH, newline="", encoding="utf-8") as f:
        return {row["artist"].strip().lower() for row in csv.DictReader(f) if row["artist"].strip()}


# Every raw row from the blacklist file, in original casing with timestamps, or
# an empty list if it doesn't exist yet. Unlike read_blacklisted_artists(),
# this doesn't dedupe - blacklist_manager.py's --list wants to show every
# blacklist event, not just the distinct artist names.
def read_blacklist_rows():
    if not os.path.exists(BLACKLIST_PATH):
        return []
    with open(BLACKLIST_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# Rewrite the blacklist file, dropping every row whose artist case-insensitively
# matches `artist` (same comparison read_blacklisted_artists() already uses).
# Always leaves a header row behind, even if no data rows remain, so the file
# stays readable by the csv.DictReader calls above. Returns True if at least
# one row was removed, False if nothing matched.
def remove_blacklisted_artist(artist):
    target = artist.strip().lower()  # Name to drop, lowercased for comparison.
    with _lock:
        # Read every existing row, then keep only the ones that don't match the target artist.
        rows = read_blacklist_rows()
        kept = [row for row in rows if row["artist"].strip().lower() != target]
        removed = len(kept) != len(rows)  # True if at least one row got dropped.
        # Rewrite the whole file with just the kept rows, header always included.
        with open(BLACKLIST_PATH, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=BLACKLIST_FIELDS)
            writer.writeheader()
            writer.writerows(kept)
    return removed


# Append one row snapshotting the library's total on-disk size - one row per
# dashboard build (see dashboard.py's main()), not per page view, so the
# growth history reflects actual pipeline runs rather than dashboard visits.
def log_size_snapshot(total_bytes, artist_count, album_count):
    with _lock:
        # Check whether the file exists yet, so we know if a header row is needed.
        is_new = not os.path.exists(SIZE_LOG_PATH)
        with open(SIZE_LOG_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=SIZE_FIELDS)
            # Write the header row only on first creation.
            if is_new:
                writer.writeheader()
            # Write the actual snapshot row.
            writer.writerow({
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "total_bytes": total_bytes,
                "artist_count": artist_count,
                "album_count": album_count,
            })


# Read every row from the size history log, or an empty list if it doesn't exist yet.
def read_size_rows():
    if not os.path.exists(SIZE_LOG_PATH):
        return []
    with open(SIZE_LOG_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# Look up the blended $/MTok rate for a model, mixing input/output list price by
# _ASSUMED_INPUT_FRACTION. Returns None for an unrecognized model rather than
# guessing a rate.
def _blended_rate_per_mtok(model):
    # Look up the pricing entry for this model, case-insensitively.
    pricing = _PRICING_PER_MTOK.get((model or "").lower())
    if not pricing:
        return None
    # Blend input/output rates using the assumed input fraction.
    return _ASSUMED_INPUT_FRACTION * pricing["input"] + (1 - _ASSUMED_INPUT_FRACTION) * pricing["output"]


# Estimate the dollar cost of a token count for a given model.
def estimate_cost(model, tokens):
    rate = _blended_rate_per_mtok(model)
    if rate is None:
        return None
    return (tokens / 1_000_000) * rate


# Records one Agent call's usage (from the Agent tool's own usage report -
# subagent_tokens/duration_ms) and its estimated cost. Call this once per
# Agent call, right after it returns.
def log_agent_usage(batch_id, phase, agent_role, model, tokens, duration_ms):
    # Estimate the dollar cost for this call before writing the row.
    cost = estimate_cost(model, tokens)
    with _lock:
        # Check whether the file exists yet, so we know if a header row is needed.
        is_new = not os.path.exists(AGENT_LOG_PATH)
        with open(AGENT_LOG_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=AGENT_FIELDS)
            # Write the header row only on first creation.
            if is_new:
                writer.writeheader()
            # Write the actual usage row, leaving cost blank if the model is unrecognized.
            writer.writerow({
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "batch_id": batch_id,
                "phase": phase,
                "agent_role": agent_role,
                "model": model,
                "tokens": tokens,
                "duration_ms": duration_ms,
                "estimated_cost_usd": f"{cost:.6f}" if cost is not None else "",
            })


# Read every row from the agent usage log, or an empty list if it doesn't exist yet.
def read_agent_rows():
    if not os.path.exists(AGENT_LOG_PATH):
        return []
    with open(AGENT_LOG_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# Open a connection to AGENT_DB_PATH, creating the agent_usage table if this is
# the first write. agent_id (the Agent tool's own per-invocation id, pulled
# from its transcript filename) is UNIQUE so re-running log_agent_costs.py
# for a phase that's already been logged is a no-op, not a double-count.
def _agent_db_connect():
    # Make sure the parent folder exists before sqlite3 tries to create the file in it.
    os.makedirs(os.path.dirname(AGENT_DB_PATH), exist_ok=True)
    conn = sqlite3.connect(AGENT_DB_PATH)
    # Create the table on first use only - a no-op every call after that.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT UNIQUE NOT NULL,      -- Agent tool's own per-invocation id, for dedup.
            timestamp TEXT NOT NULL,            -- When this row was logged.
            batch_id TEXT NOT NULL,             -- Pipeline batch this agent ran as part of.
            phase TEXT NOT NULL,                -- e.g. phase1_recommend / phase2_merge / phase3_fetch / age_lookup.
            agent_role TEXT NOT NULL,           -- The Agent tool's own description text for this call.
            model TEXT NOT NULL,                -- Short model family - haiku/sonnet/opus.
            input_tokens INTEGER NOT NULL,
            output_tokens INTEGER NOT NULL,
            cache_creation_tokens INTEGER NOT NULL,
            cache_read_tokens INTEGER NOT NULL,
            cost_usd REAL NOT NULL,             -- Exact cost, computed from the four token counts above.
            duration_ms INTEGER NOT NULL
        )
    """)
    return conn


# Insert one exact-cost agent usage row. Returns True if a new row was
# actually inserted, False if agent_id was already logged (INSERT OR IGNORE
# hit the UNIQUE constraint) - lets a caller know whether to count this
# invocation in a "just logged" summary or skip it as already-seen.
def log_agent_usage_exact(batch_id, phase, agent_role, model, input_tokens, output_tokens,
                           cache_creation_tokens, cache_read_tokens, cost_usd, duration_ms, agent_id):
    with _lock:
        conn = _agent_db_connect()
        # Insert the row - OR IGNORE means a repeat agent_id is silently skipped
        # instead of raising, so re-running a phase's logging call is harmless.
        cur = conn.execute(
            "INSERT OR IGNORE INTO agent_usage "
            "(agent_id, timestamp, batch_id, phase, agent_role, model, input_tokens, output_tokens, "
            " cache_creation_tokens, cache_read_tokens, cost_usd, duration_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (agent_id, datetime.now().isoformat(timespec="seconds"), batch_id, phase, agent_role, model,
             input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, cost_usd, duration_ms),
        )
        conn.commit()
        # rowcount is 0 if the INSERT OR IGNORE hit the UNIQUE constraint and skipped.
        inserted = cur.rowcount > 0
        conn.close()
    return inserted


# Read every row from the exact-cost agent usage DB, oldest first, or an empty
# list if it doesn't exist yet (mirrors read_agent_rows()'s "no file yet" behavior).
def read_agent_usage_rows_exact():
    if not os.path.exists(AGENT_DB_PATH):
        return []
    conn = _agent_db_connect()
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM agent_usage ORDER BY timestamp").fetchall()
    conn.close()
    return [dict(r) for r in rows]


# Total exact dollar cost logged across every agent call in the last `hours`
# hours - lets the music-pipeline skill warn before a run pushes a self-imposed
# daily budget (config.MUSIC_COST_BUDGET) over the top, instead of finding out
# after. Reads AGENT_DB_PATH (the exact-cost DB), not the legacy CSV estimate.
def cost_used_since(hours=24):
    cutoff = datetime.now() - timedelta(hours=hours)
    total = 0.0
    # Walk every exact-cost row, adding up cost_usd for ones inside the window.
    for r in read_agent_usage_rows_exact():
        try:
            if datetime.fromisoformat(r["timestamp"]) >= cutoff:
                total += r["cost_usd"]
        except (ValueError, KeyError):
            continue
    return total


# Run a handful of quick checks on the pure pricing/cost logic.
def _selftest():
    # Check the blended rate math for a known and an unknown model.
    assert _blended_rate_per_mtok("haiku") == 0.85 * 1.00 + 0.15 * 5.00
    assert _blended_rate_per_mtok("SONNET") == 0.85 * 2.00 + 0.15 * 10.00
    assert _blended_rate_per_mtok("gpt-4") is None
    # Check that an unknown model yields no cost estimate at all.
    assert estimate_cost("gpt-4", 1000) is None
    # Check the cost estimate for a round number of tokens.
    cost = estimate_cost("haiku", 1_000_000)
    assert abs(cost - (0.85 * 1.00 + 0.15 * 5.00)) < 1e-9

    # Check the recent-suggestions windowing/dedup logic against a fake log, three
    # batches deep: b1 (oldest) suggests a track b3 (newest) re-suggests, and b2 is
    # a batch that should fall outside a 2-batch-deep window.
    fake_rows = [
        {"batch_id": "b1", "stage": "recommend", "status": "suggested", "artist": "Drake", "title": "Hotline Bling"},
        {"batch_id": "b2", "stage": "recommend", "status": "suggested", "artist": "Kesha", "title": "Tik Tok"},
        {"batch_id": "b3", "stage": "recommend", "status": "suggested", "artist": "drake", "title": "hotline bling"},
        {"batch_id": "b3", "stage": "recommend", "status": "suggested", "artist": "Waterparks", "title": "Rockstarted"},
        {"batch_id": "b3", "stage": "fetch", "status": "fetched", "artist": "Waterparks", "title": "Rockstarted"},
    ]
    # Only the last 2 batches (b2, b3) count as "recent" - b1 falls outside the window.
    recent = _recent_suggestions_from_rows(fake_rows, limit_batches=2, max_tracks=150)
    assert "Kesha - Tik Tok" in recent
    assert "Waterparks - Rockstarted" in recent
    assert "Drake - Hotline Bling" not in recent  # b1's capitalized copy is outside the window
    assert "drake - hotline bling" in recent      # b3's copy is in-window and survives
    # A non-"recommend"/"suggested" row (the fetch row above) must never leak in.
    assert sum(1 for r in recent if "rockstarted" in r.lower()) == 1
    # max_tracks actually caps the returned list length.
    assert len(_recent_suggestions_from_rows(fake_rows, limit_batches=5, max_tracks=1)) == 1

    # Blacklist round-trip: dedupes case-insensitively across repeated adds, against a
    # scratch file so this never touches the real BLACKLIST_PATH.
    global BLACKLIST_PATH
    real_path = BLACKLIST_PATH
    with tempfile.TemporaryDirectory() as tmp:
        BLACKLIST_PATH = os.path.join(tmp, "blacklist.csv")
        assert read_blacklisted_artists() == set()
        add_blacklisted_artist("Blue October")
        add_blacklisted_artist("blue october")  # same artist, different casing - still one entry
        add_blacklisted_artist("Some Other Artist")
        assert read_blacklisted_artists() == {"blue october", "some other artist"}
    BLACKLIST_PATH = real_path

    # Exact-cost DB round-trip: insert, re-insert the same agent_id (should no-op,
    # not double-log), and read back - against a scratch file so this never
    # touches the real AGENT_DB_PATH.
    global AGENT_DB_PATH
    real_agent_db_path = AGENT_DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        AGENT_DB_PATH = os.path.join(tmp, "agent_usage.db")
        inserted = log_agent_usage_exact(
            "b1", "phase1_recommend", "owned-taste", "haiku",
            input_tokens=100, output_tokens=50, cache_creation_tokens=200,
            cache_read_tokens=1000, cost_usd=0.0021, duration_ms=1500, agent_id="agent-1",
        )
        assert inserted is True
        # Same agent_id again - must be ignored, not appended as a second row.
        inserted_again = log_agent_usage_exact(
            "b1", "phase1_recommend", "owned-taste", "haiku",
            input_tokens=999, output_tokens=999, cache_creation_tokens=999,
            cache_read_tokens=999, cost_usd=9.9, duration_ms=9999, agent_id="agent-1",
        )
        assert inserted_again is False
        rows = read_agent_usage_rows_exact()
        assert len(rows) == 1
        assert rows[0]["agent_role"] == "owned-taste"
        assert abs(rows[0]["cost_usd"] - 0.0021) < 1e-9

        # cost_used_since only counts rows within the lookback window - insert a
        # second row directly (bypassing log_agent_usage_exact, which always
        # timestamps "now") with a 48h-old timestamp to check the cutoff.
        conn = _agent_db_connect()
        conn.execute(
            "INSERT INTO agent_usage (agent_id, timestamp, batch_id, phase, agent_role, model, "
            "input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, cost_usd, duration_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("agent-old", (datetime.now() - timedelta(hours=48)).isoformat(timespec="seconds"),
             "b0", "phase1_recommend", "owned-taste", "haiku", 999, 999, 999, 999, 9.9, 999),
        )
        conn.commit()
        conn.close()
        assert abs(cost_used_since(24) - 0.0021) < 1e-9  # the 48h-old row falls outside a 24h window
    AGENT_DB_PATH = real_agent_db_path

    print("All self-tests passed.")


# Entry point - parse CLI args and run the self-test if asked.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
