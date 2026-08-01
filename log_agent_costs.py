# Music Pipeline - Exact Agent Cost Logger
# SomeRandomStranger123
# 7/31/2026
# Replaces the old guessed-token-count cost logging (music_log.log_agent_usage,
# a single blended subagent_tokens estimate) with exact cost computed from each
# Agent call's OWN transcript file - the real input/output/cache token counts
# Claude Code already writes to disk per subagent, at:
#   %USERPROFILE%\.claude\projects\<project-slug>\<session-id>\subagents\agent-<id>.jsonl
# Run this once per phase, right after that phase's Agent call(s) return - it
# finds every subagent transcript for the CURRENT session that hasn't been
# logged yet, prices it exactly, and writes one row per agent to AGENT_DB_PATH
# (see music_log.py). Safe to re-run for the same phase - already-logged
# agents (by their own agent_id) are skipped, not double-counted.
#
#     python log_agent_costs.py --batch <batch_id> --phase phase1_recommend
#     python log_agent_costs.py --selftest

# Import necessary modules
import argparse
import glob
import json
import os
import tempfile
from datetime import datetime

import music_log

# Anthropic API list pricing, $ per million tokens, checked 2026-07-31 against
# https://platform.claude.com/docs/en/about-claude/pricing - update if it drifts.
# Cache write/read rates are the base input rate times that page's documented
# multipliers (5m write 1.25x, 1h write 2x, cache read/hit 0.1x) - same
# multipliers across every model, so they're baked into these per-model rates
# rather than carried around separately.
_PRICING_PER_MTOK = {
    "haiku":  {"input": 1.00, "output": 5.00,  "cache_write_5m": 1.25, "cache_write_1h": 2.00,  "cache_read": 0.10},  # Haiku 4.5 rate.
    "sonnet": {"input": 2.00, "output": 10.00, "cache_write_5m": 2.50, "cache_write_1h": 4.00,  "cache_read": 0.20},  # Sonnet 5 introductory rate, through 2026-08-31.
    "opus":   {"input": 5.00, "output": 25.00, "cache_write_5m": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50},  # Opus 5 rate.
}


# Map a full model id (e.g. "claude-haiku-4-5-20251001") to the short pricing
# family ("haiku"/"sonnet"/"opus") music_log/dashboard already key on. Returns
# None for anything unrecognized rather than guessing a rate.
def _model_family(model_id):
    model_id = (model_id or "").lower()
    for family in ("haiku", "sonnet", "opus"):
        if family in model_id:
            return family
    return None


# Find the CURRENT Claude Code session's subagents directory. Discovered from
# CLAUDE_CODE_SESSION_ID (set in every live session's process environment) by
# globbing every project folder for a matching session-id subdirectory, rather
# than trying to reverse-engineer the project-folder-name slugging scheme -
# session ids are unique UUIDs, so this can't collide across projects. Fails
# loudly instead of guessing if the env var is missing or no match is found.
def find_subagents_dir():
    # Read this live session's own id straight out of its process environment.
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session_id:
        raise RuntimeError(
            "CLAUDE_CODE_SESSION_ID isn't set in this process's environment - "
            "this script has to run inside a live Claude Code session, not standalone."
        )
    # Search every project folder for a subagents dir matching this session id,
    # instead of trying to reconstruct Claude Code's own folder-naming scheme.
    projects_root = os.path.join(os.path.expanduser("~"), ".claude", "projects")
    matches = glob.glob(os.path.join(projects_root, "*", session_id, "subagents"))
    if not matches:
        raise RuntimeError(
            f"No subagents directory found for session {session_id} under {projects_root} - "
            "has an Agent actually been spawned yet this session?"
        )
    # Session ids are unique UUIDs - more than one match means something's wrong,
    # so refuse to guess rather than silently picking the first one.
    if len(matches) > 1:
        raise RuntimeError(
            f"Found more than one subagents directory for session {session_id}: {matches} - "
            "refusing to guess which one is current."
        )
    return matches[0]


# Pull the "agent-<id>" out of an "agent-<id>.jsonl" filename - this id is what
# AGENT_DB_PATH's agent_usage.agent_id column dedupes on.
def agent_id_from_path(path):
    name = os.path.basename(path)
    return name[len("agent-"):-len(".jsonl")]


# Read an agent's sibling .meta.json (agentType/description/model), or {} if
# it's missing - best-effort, a missing meta file shouldn't block cost logging.
def read_agent_meta(subagents_dir, agent_id):
    meta_path = os.path.join(subagents_dir, f"agent-{agent_id}.meta.json")
    if not os.path.exists(meta_path):
        return {}
    with open(meta_path, encoding="utf-8") as f:
        return json.load(f)


# Collapse a transcript's assistant lines down to one usage record per real
# API turn. Claude Code logs each assistant message twice - once mid-stream
# (partial, smaller output_tokens) and once complete (final, same message id) -
# so grouping by message id and keeping the LAST line seen (dict overwrite,
# since the file is append-only) gives the true final usage per turn instead
# of double-counting input/cache tokens across the two snapshots.
def final_turns(records):
    by_id = {}
    for rec in records:
        if rec.get("type") != "assistant":
            continue
        msg = rec.get("message") or {}
        msg_id = msg.get("id")
        usage = msg.get("usage")
        if not msg_id or not usage:
            continue
        by_id[msg_id] = (msg.get("model"), usage)
    return list(by_id.values())


# Exact dollar cost (plus the raw token counts it was built from) for one
# real API turn's usage block.
def turn_cost(model_id, usage):
    # Look up this turn's per-model rates - refuse to guess a rate for a model we don't recognize.
    family = _model_family(model_id)
    pricing = _PRICING_PER_MTOK.get(family)
    if not pricing:
        raise ValueError(f"Unrecognized model in transcript, can't price it: {model_id!r}")

    # ponytail: assumes cache_creation_input_tokens always comes with this
    # ephemeral_5m/1h breakdown dict - true for every one of the 691 real usage
    # blocks checked in this environment's transcripts. If a future SDK version
    # ever reports the combined count without the breakdown, that write's cost
    # silently drops to $0 instead of guessing a split - watch for a cost total
    # that looks too low if that ever changes.
    cache_creation = usage.get("cache_creation") or {}
    cache_5m = cache_creation.get("ephemeral_5m_input_tokens", 0)  # Cheaper, 5-minute cache write.
    cache_1h = cache_creation.get("ephemeral_1h_input_tokens", 0)  # Pricier, 1-hour cache write.

    # Pull the remaining three token counts straight off the usage block.
    input_tokens = usage.get("input_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)
    cache_read = usage.get("cache_read_input_tokens", 0)

    # Price every token bucket at its own rate and sum to a dollar cost.
    cost = (
        input_tokens * pricing["input"]
        + output_tokens * pricing["output"]
        + cache_5m * pricing["cache_write_5m"]
        + cache_1h * pricing["cache_write_1h"]
        + cache_read * pricing["cache_read"]
    ) / 1_000_000
    return cost, input_tokens, output_tokens, cache_5m + cache_1h, cache_read


# Parse one agent-<id>.jsonl transcript into totals across every real turn it
# contains (usually one, more if the agent used tools across several turns).
def parse_agent_transcript(path):
    # Read the whole transcript in - these are small, one per subagent invocation.
    with open(path, encoding="utf-8") as f:
        records = [json.loads(line) for line in f if line.strip()]
    if not records:
        raise ValueError(f"Empty transcript: {path}")

    # Collapse down to one usage record per real turn, then price and sum each one.
    turns = final_turns(records)
    if not turns:
        raise ValueError(f"No assistant usage found in transcript: {path}")

    total_cost = 0.0
    total_input = total_output = total_cache_creation = total_cache_read = 0
    model_family = None
    for model_id, usage in turns:
        cost, inp, out, cache_creation, cache_read = turn_cost(model_id, usage)
        total_cost += cost
        total_input += inp
        total_output += out
        total_cache_creation += cache_creation
        total_cache_read += cache_read
        # Keep whichever turn's model family was resolved last - stays put once
        # set, so a stray unrecognized model on a later turn can't blank it out.
        model_family = _model_family(model_id) or model_family

    # Duration is wall-clock start-to-end across the whole transcript (every
    # line, not just assistant turns) - a real measurement, not the Agent
    # tool's own duration_ms, but it's tracking the same thing.
    timestamps = [r["timestamp"] for r in records if r.get("timestamp")]
    duration_ms = 0
    if len(timestamps) >= 2:
        start = datetime.fromisoformat(timestamps[0].replace("Z", "+00:00"))
        end = datetime.fromisoformat(timestamps[-1].replace("Z", "+00:00"))
        duration_ms = int((end - start).total_seconds() * 1000)

    return {
        "model": model_family,
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cache_creation_tokens": total_cache_creation,
        "cache_read_tokens": total_cache_read,
        "cost_usd": total_cost,
        "duration_ms": duration_ms,
    }


# Find every not-yet-logged agent transcript in the current session, price
# it, and write one row per agent to AGENT_DB_PATH. Returns the list of
# (role, model, cost) tuples actually logged (already-logged agents, found
# via log_agent_usage_exact's own return value, are skipped silently).
def log_new_agents(batch_id, phase):
    # Locate this session's subagents folder once up front - fails loudly here
    # if it can't be found, before any parsing/DB work happens.
    subagents_dir = find_subagents_dir()
    logged = []
    # Walk every agent transcript in the folder, oldest first.
    for jsonl_path in sorted(glob.glob(os.path.join(subagents_dir, "agent-*.jsonl"))):
        # Pull the id straight out of the filename, then price the transcript
        # and pull its human-readable role/model out of the sibling meta file.
        agent_id = agent_id_from_path(jsonl_path)
        meta = read_agent_meta(subagents_dir, agent_id)
        parsed = parse_agent_transcript(jsonl_path)
        role = meta.get("description") or agent_id  # Fall back to the raw id if meta's missing.
        model = parsed["model"] or meta.get("model") or "unknown"  # Transcript's own model wins over meta's.
        # Write the row - INSERT OR IGNORE under the hood, so an already-logged
        # agent_id from a prior run of this same phase is a safe no-op.
        inserted = music_log.log_agent_usage_exact(
            batch_id, phase, role, model,
            input_tokens=parsed["input_tokens"], output_tokens=parsed["output_tokens"],
            cache_creation_tokens=parsed["cache_creation_tokens"], cache_read_tokens=parsed["cache_read_tokens"],
            cost_usd=parsed["cost_usd"], duration_ms=parsed["duration_ms"], agent_id=agent_id,
        )
        # Only report agents that were actually new this call, not ones already logged.
        if inserted:
            logged.append((role, model, parsed["cost_usd"]))
    return logged


# Run a handful of quick checks on the pure parsing/pricing logic.
def _selftest():
    # Model family resolution, both a known and an unknown model id.
    assert _model_family("claude-haiku-4-5-20251001") == "haiku"
    assert _model_family("claude-sonnet-5") == "sonnet"
    assert _model_family("claude-opus-5") == "opus"
    assert _model_family("gpt-4") is None

    # Turn cost: 1M input + 1M output + 1M 5m-cache-write + 1M 1h-cache-write +
    # 1M cache-read tokens for haiku should sum to the five haiku rates exactly.
    usage = {
        "input_tokens": 1_000_000, "output_tokens": 1_000_000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000},
        "cache_read_input_tokens": 1_000_000,
    }
    cost, inp, out, cache_creation, cache_read = turn_cost("claude-haiku-4-5-20251001", usage)
    expected = 1.00 + 5.00 + 1.25 + 2.00 + 0.10
    assert abs(cost - expected) < 1e-9
    assert (inp, out, cache_creation, cache_read) == (1_000_000, 1_000_000, 2_000_000, 1_000_000)

    # An unrecognized model refuses to guess a rate.
    try:
        turn_cost("gpt-4", usage)
        assert False, "expected ValueError for an unrecognized model"
    except ValueError:
        pass

    # final_turns dedupes Claude Code's mid-stream/final duplicate pair for the
    # same message id, keeping the final (larger output_tokens) one.
    records = [
        {"type": "user"},
        {"type": "assistant", "message": {"id": "m1", "model": "claude-haiku-4-5-20251001",
                                            "usage": {"input_tokens": 10, "output_tokens": 1}}},
        {"type": "assistant", "message": {"id": "m1", "model": "claude-haiku-4-5-20251001",
                                            "usage": {"input_tokens": 10, "output_tokens": 500}}},
    ]
    turns = final_turns(records)
    assert len(turns) == 1
    assert turns[0][1]["output_tokens"] == 500

    # parse_agent_transcript end-to-end against a scratch transcript file -
    # two turns (same dedup pattern as above per turn), duration measured
    # start-to-end across every line.
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "agent-test123.jsonl")
        lines = [
            {"type": "user", "timestamp": "2026-07-31T00:00:00.000Z"},
            {"type": "assistant", "timestamp": "2026-07-31T00:00:01.000Z",
             "message": {"id": "m1", "model": "claude-haiku-4-5-20251001",
                         "usage": {"input_tokens": 100, "output_tokens": 1}}},
            {"type": "assistant", "timestamp": "2026-07-31T00:00:02.000Z",
             "message": {"id": "m1", "model": "claude-haiku-4-5-20251001",
                         "usage": {"input_tokens": 100, "output_tokens": 200}}},
        ]
        with open(path, "w", encoding="utf-8") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")
        parsed = parse_agent_transcript(path)
        assert parsed["model"] == "haiku"
        assert parsed["input_tokens"] == 100
        assert parsed["output_tokens"] == 200
        assert parsed["duration_ms"] == 2000
        assert abs(parsed["cost_usd"] - (100 * 1.00 + 200 * 5.00) / 1_000_000) < 1e-9

    # agent_id_from_path strips the "agent-"/".jsonl" wrapper correctly.
    assert agent_id_from_path(os.path.join("x", "agent-abc123.jsonl")) == "abc123"

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or log this
# session's new agent transcripts for the given batch/phase.
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", help="Batch id this run is logging under (see music_log.new_batch_id)")
    parser.add_argument("--phase", help="Phase name, e.g. phase1_recommend / phase2_merge / phase3_fetch / age_lookup")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        _selftest()
    else:
        # --batch/--phase are only required for a real run, not --selftest.
        if not args.batch or not args.phase:
            parser.error("--batch and --phase are required unless --selftest is given")
        results = log_new_agents(args.batch, args.phase)
        if not results:
            print("No new agent transcripts to log for this phase.")
        else:
            # Print one line per newly-logged agent, then the phase's running total.
            for role, model, cost in results:
                print(f"{role} ({model}) — ${cost:.4f}")
            phase_total = sum(cost for _, _, cost in results)
            print(f"Phase total: ${phase_total:.4f} across {len(results)} agent(s)")
