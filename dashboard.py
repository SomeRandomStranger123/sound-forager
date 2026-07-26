# Music Pipeline Dashboard
# SomeRandomStranger123
# 7/25/2026
# Regenerates the dashboard HTML file (DASHBOARD_PATH, see config.py) from
# discovery_log.csv and agent_usage.csv - batches, tracks added/duplicate/
# failed, and estimated cost/tokens per agent. Static output, open it in any
# browser; re-run this after a pipeline run to refresh it.
#
#     python dashboard.py

# Import necessary modules
import os
import sys
from collections import defaultdict
from datetime import datetime

import music_log
from config import DASHBOARD_PATH as OUTPUT_PATH

# Reconfigure stdout to UTF-8 so odd artist/title names print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# OUTPUT_PATH (aliased from config.DASHBOARD_PATH) is where the generated dashboard page gets written.

# Categorical slots 1/2/3 from the dataviz reference palette, in the
# documented fixed order - validated all-pairs CVD-safe for up to 3 series.
MODEL_COLOR = {
    "haiku": "#2a78d6",   # slot 1, blue - light-mode bar color.
    "sonnet": "#eb6834",  # slot 2, orange - light-mode bar color.
    "opus": "#1baf7a",    # slot 3, aqua - light-mode bar color.
}
MODEL_COLOR_DARK = {
    "haiku": "#3987e5",   # Dark-mode variant of the Haiku bar color.
    "sonnet": "#d95926",  # Dark-mode variant of the Sonnet bar color.
    "opus": "#199e70",    # Dark-mode variant of the Opus bar color.
}


# Escape a value for safe embedding in the generated HTML.
def _esc(s):
    return (str(s or "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


# Roll the track log and agent usage log up into one summary dict per batch.
def build_batch_summary(track_rows, agent_rows):
    # One accumulator dict per batch id, created on first touch.
    batches = defaultdict(lambda: {
        "timestamp": "", "added": 0, "duplicate": 0, "failed": 0,
        "tokens": 0, "cost": 0.0, "agents": 0,
    })
    # Walk the track log, counting added/duplicate/failed per batch.
    for r in track_rows:
        b = batches[r["batch_id"]]
        # Track the earliest timestamp seen for this batch.
        b["timestamp"] = min(b["timestamp"], r["timestamp"]) if b["timestamp"] else r["timestamp"]
        if r["stage"] == "organize" and r["status"] == "added":
            b["added"] += 1
        elif r["stage"] == "organize" and r["status"] == "duplicate":
            b["duplicate"] += 1
        elif r["stage"] == "fetch" and r["status"] == "failed":
            b["failed"] += 1

    # Walk the agent usage log, rolling up token/cost totals per batch.
    for r in agent_rows:
        b = batches[r["batch_id"]]
        b["agents"] += 1
        b["tokens"] += int(r["tokens"] or 0)
        try:
            b["cost"] += float(r["estimated_cost_usd"] or 0)
        except ValueError:
            pass

    # Return the batches sorted newest-first.
    return dict(sorted(batches.items(), key=lambda kv: kv[1]["timestamp"], reverse=True))


# Roll the agent usage log up into token/cost/call totals per model.
def build_model_totals(agent_rows):
    totals = defaultdict(lambda: {"tokens": 0, "cost": 0.0, "calls": 0})
    # Walk every logged agent call, accumulating per-model totals.
    for r in agent_rows:
        model = (r["model"] or "unknown").lower()
        t = totals[model]
        t["calls"] += 1
        t["tokens"] += int(r["tokens"] or 0)
        try:
            t["cost"] += float(r["estimated_cost_usd"] or 0)
        except ValueError:
            pass
    return totals


# Render one stat tile (label, big value, optional subtext) as HTML.
def render_stat_tile(label, value, sub=""):
    return f"""
    <div class="stat-tile">
      <div class="stat-label">{_esc(label)}</div>
      <div class="stat-value">{_esc(value)}</div>
      {f'<div class="stat-sub">{_esc(sub)}</div>' if sub else ''}
    </div>"""


# Render the "estimated cost by model" horizontal bar chart as HTML.
def render_cost_bar_chart(model_totals):
    # Work out the biggest cost, to scale every bar's width against it.
    max_cost = max((t["cost"] for t in model_totals.values()), default=0) or 1
    rows = []
    # Build one bar row per model, most expensive first.
    for model in sorted(model_totals, key=lambda m: -model_totals[m]["cost"]):
        t = model_totals[model]
        pct = max(2, round((t["cost"] / max_cost) * 100))
        color = MODEL_COLOR.get(model, "#898781")
        color_dark = MODEL_COLOR_DARK.get(model, "#898781")
        rows.append(f"""
        <div class="bar-row">
          <div class="bar-row-label">{_esc(model.title())}</div>
          <div class="bar-track">
            <div class="bar-fill" style="width:{pct}%; --bar-color:{color}; --bar-color-dark:{color_dark};"></div>
          </div>
          <div class="bar-row-value">${t['cost']:.4f}</div>
        </div>""")
    return "\n".join(rows)


# Render the full batches table as HTML.
def render_batches_table(batches):
    # Show a placeholder message if there's nothing logged yet.
    if not batches:
        return '<p class="empty">No batches logged yet.</p>'
    rows = []
    # Build one table row per batch.
    for batch_id, b in batches.items():
        # No subagents ran for this batch (a direct/manual fetch) - show that
        # plainly instead of "$0.0000", which reads as "ran for free".
        no_agents = b["agents"] == 0
        tokens_str = "–" if no_agents else f"{b['tokens']:,}"
        cost_str = '<span class="manual">manual</span>' if no_agents else f"${b['cost']:.4f}"
        rows.append(f"""
        <tr>
          <td>{_esc(batch_id)}</td>
          <td>{_esc(b['timestamp'])}</td>
          <td class="num">{b['added']}</td>
          <td class="num">{b['duplicate']}</td>
          <td class="num">{b['failed']}</td>
          <td class="num">{b['agents']}</td>
          <td class="num">{tokens_str}</td>
          <td class="num">{cost_str}</td>
        </tr>""")
    return f"""
    <table>
      <thead>
        <tr>
          <th>Batch</th><th>Started</th><th class="num">Added</th><th class="num">Duplicate</th>
          <th class="num">Failed</th><th class="num">Agents</th><th class="num">Tokens</th><th class="num">Est. cost</th>
        </tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>"""


# Render the full agent usage detail table as HTML, capped at 200 rows.
def render_agent_table(agent_rows):
    # Show a placeholder message if there's nothing logged yet.
    if not agent_rows:
        return '<p class="empty">No agent usage logged yet.</p>'
    rows = []
    # Build one table row per agent call, most recent first, capped at 200.
    for r in sorted(agent_rows, key=lambda r: r["timestamp"], reverse=True)[:200]:
        cost = r["estimated_cost_usd"]
        cost_str = f"${float(cost):.4f}" if cost else "-"
        rows.append(f"""
        <tr>
          <td>{_esc(r['timestamp'])}</td>
          <td>{_esc(r['batch_id'])}</td>
          <td>{_esc(r['phase'])}</td>
          <td>{_esc(r['agent_role'])}</td>
          <td>{_esc(r['model'])}</td>
          <td class="num">{int(r['tokens'] or 0):,}</td>
          <td class="num">{int(r['duration_ms'] or 0):,} ms</td>
          <td class="num">{cost_str}</td>
        </tr>""")
    return f"""
    <table>
      <thead>
        <tr>
          <th>Time</th><th>Batch</th><th>Phase</th><th>Agent role</th><th>Model</th>
          <th class="num">Tokens</th><th class="num">Duration</th><th class="num">Est. cost</th>
        </tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
    {f'<p class="empty">Showing 200 most recent of {len(agent_rows)} rows.</p>' if len(agent_rows) > 200 else ''}"""


# Build the entire dashboard page as one HTML string.
def build_html():
    # Read both logs fresh off disk.
    track_rows = music_log.read_rows()
    agent_rows = music_log.read_agent_rows()

    # Roll the raw rows up into batch/model summaries.
    batches = build_batch_summary(track_rows, agent_rows)
    model_totals = build_model_totals(agent_rows)

    # Compute the top-line totals for the stat tile row.
    total_added = sum(b["added"] for b in batches.values())
    total_duplicate = sum(b["duplicate"] for b in batches.values())
    total_failed = sum(b["failed"] for b in batches.values())
    total_tokens = sum(int(r["tokens"] or 0) for r in agent_rows)
    total_cost = sum(float(r["estimated_cost_usd"] or 0) for r in agent_rows if r["estimated_cost_usd"])

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Build the four stat tiles as one combined HTML string.
    stat_tiles = "".join([
        render_stat_tile("Batches", len(batches)),
        render_stat_tile("Tracks added", total_added, f"{total_duplicate} duplicate, {total_failed} failed"),
        render_stat_tile("Total tokens", f"{total_tokens:,}"),
        render_stat_tile("Est. cost", f"${total_cost:.4f}", "API list pricing, not an actual bill"),
    ])

    # Assemble the full static page - CSS variables for light/dark theming,
    # then the stat tile row, cost chart, and both tables.
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Music Pipeline Dashboard</title>
<style>
  :root {{
    color-scheme: light;
    --surface-1:      #fcfcfb;
    --page:           #f9f9f7;
    --text-primary:   #0b0b0b;
    --text-secondary: #52514e;
    --text-muted:     #898781;
    --gridline:       #e1e0d9;
    --border:         rgba(11,11,11,0.10);
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      color-scheme: dark;
      --surface-1:      #1a1a19;
      --page:           #0d0d0d;
      --text-primary:   #ffffff;
      --text-secondary: #c3c2b7;
      --text-muted:     #898781;
      --gridline:       #2c2c2a;
      --border:         rgba(255,255,255,0.10);
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--page);
    color: var(--text-primary);
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    padding: 32px 24px 64px;
  }}
  .wrap {{ max-width: 980px; margin: 0 auto; }}
  h1 {{ font-size: 22px; margin: 0 0 4px; }}
  .subtitle {{ color: var(--text-secondary); font-size: 14px; margin: 0 0 28px; }}
  .stat-row {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 12px;
    margin-bottom: 32px;
  }}
  .stat-tile {{
    background: var(--surface-1);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px 18px;
  }}
  .stat-label {{ font-size: 12px; color: var(--text-secondary); margin-bottom: 6px; }}
  .stat-value {{ font-size: 26px; font-weight: 600; font-variant-numeric: proportional-nums; }}
  .stat-sub {{ font-size: 12px; color: var(--text-muted); margin-top: 4px; }}
  section {{ margin-bottom: 36px; }}
  h2 {{ font-size: 15px; margin: 0 0 14px; color: var(--text-secondary); text-transform: uppercase; letter-spacing: 0.03em; }}
  .bar-row {{ display: grid; grid-template-columns: 90px 1fr 90px; align-items: center; gap: 12px; margin-bottom: 10px; }}
  .bar-row-label {{ font-size: 13px; color: var(--text-secondary); }}
  .bar-track {{ height: 14px; background: var(--gridline); border-radius: 3px; overflow: hidden; }}
  .bar-fill {{ height: 100%; background: var(--bar-color); border-radius: 3px; }}
  @media (prefers-color-scheme: dark) {{ .bar-fill {{ background: var(--bar-color-dark); }} }}
  .bar-row-value {{ font-size: 13px; text-align: right; font-variant-numeric: tabular-nums; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; }}
  th, td {{ text-align: left; padding: 8px 12px; border-bottom: 1px solid var(--gridline); font-variant-numeric: tabular-nums; }}
  th {{ color: var(--text-secondary); font-weight: 600; font-size: 12px; }}
  td.num, th.num {{ text-align: right; }}
  tr:last-child td {{ border-bottom: none; }}
  .table-scroll {{ overflow-x: auto; }}
  .empty {{ color: var(--text-muted); font-size: 13px; }}
  .manual {{ color: var(--text-muted); font-style: italic; }}
  footer {{ margin-top: 40px; font-size: 12px; color: var(--text-muted); line-height: 1.6; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Music Pipeline Dashboard</h1>
  <p class="subtitle">Generated {generated_at}</p>

  <div class="stat-row">{stat_tiles}</div>

  <section>
    <h2>Estimated cost by model</h2>
    {render_cost_bar_chart(model_totals)}
  </section>

  <section>
    <h2>Batches</h2>
    <div class="table-scroll">{render_batches_table(batches)}</div>
  </section>

  <section>
    <h2>Agent usage</h2>
    <div class="table-scroll">{render_agent_table(agent_rows)}</div>
  </section>

  <footer>
    Estimated cost uses current Anthropic API list pricing, blended per model
    assuming an 85/15 input/output token split (the Agent tool reports total
    tokens only, not a real input/output split - see music_log.py for the
    exact rates and assumption). This pipeline runs through a Claude Code
    session, not a metered API key, so this is a relative cost estimate, not
    an actual bill.
  </footer>
</div>
</body>
</html>"""


# Build the dashboard HTML and write it to OUTPUT_PATH.
def main():
    html = build_html()
    # Make sure the destination folder exists before writing.
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {OUTPUT_PATH}")


# Run a batch of quick checks on the pure aggregation/escaping logic.
def _selftest():
    # Check HTML escaping.
    assert _esc('<script>&"x"</script>') == "&lt;script&gt;&amp;&quot;x&quot;&lt;/script&gt;"

    # Build a small fake track log and agent usage log to check aggregation against.
    track_rows = [
        {"batch_id": "b1", "timestamp": "2026-01-01T00:00:00", "stage": "organize", "status": "added"},
        {"batch_id": "b1", "timestamp": "2026-01-01T00:00:01", "stage": "organize", "status": "duplicate"},
        {"batch_id": "b1", "timestamp": "2026-01-01T00:00:02", "stage": "fetch", "status": "failed"},
    ]
    agent_rows = [
        {"batch_id": "b1", "phase": "phase1_recommend", "agent_role": "x", "model": "haiku",
         "tokens": "1000", "estimated_cost_usd": "0.0016", "timestamp": "2026-01-01T00:00:00", "duration_ms": "100"},
    ]
    # Check the batch summary counted everything correctly.
    batches = build_batch_summary(track_rows, agent_rows)
    assert batches["b1"]["added"] == 1
    assert batches["b1"]["duplicate"] == 1
    assert batches["b1"]["failed"] == 1
    assert batches["b1"]["tokens"] == 1000

    # Check the model totals rolled up correctly too.
    totals = build_model_totals(agent_rows)
    assert totals["haiku"]["tokens"] == 1000
    assert abs(totals["haiku"]["cost"] - 0.0016) < 1e-9

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or the real build.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        main()
