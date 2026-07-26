# Music Pipeline - Shared Logger
# SomeRandomStranger123
# 7/25/2026
# Shared append-only log used by organize_new_music.py, fetch_recommendations.py,
# undo_batch.py, and dashboard.py. One row per file per stage, so you can always
# answer "what got added, when, and as part of which batch" - and undo a batch
# you don't like. Also logs per-agent token usage (log_agent_usage) for the
# music-pipeline skill's Claude Code subagents, with an estimated dollar cost.
# This pipeline runs through a Claude Code session, not a metered API key, so
# there's no actual per-token bill - the estimate is "what this would cost at
# current Anthropic API list pricing", for relative comparison only.

# Import necessary modules
import csv
import os
import threading
from datetime import datetime

from config import LOG_PATH, AGENT_LOG_PATH

# Set global variables - track log
# LOG_PATH and AGENT_LOG_PATH come from config.py (env-var overridable).
FIELDS = ["timestamp", "batch_id", "stage", "status", "query", "artist", "title", "album", "dest_path", "note"]  # Column order for the track log.

# Set global variables - agent usage log
AGENT_FIELDS = ["timestamp", "batch_id", "phase", "agent_role", "model", "tokens", "duration_ms", "estimated_cost_usd"]  # Column order for the agent usage log.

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


# Append one row to the track log for a single file/stage/status event.
def log_event(batch_id, stage, status, query="", artist="", title="", album="", dest_path="", note=""):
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
            })


# Read every row from the track log, or an empty list if it doesn't exist yet.
def read_rows():
    if not os.path.exists(LOG_PATH):
        return []
    with open(LOG_PATH, newline="", encoding="utf-8") as f:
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
    print("All self-tests passed.")


# Entry point - parse CLI args and run the self-test if asked.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
