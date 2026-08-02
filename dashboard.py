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

import music_age
import music_genre
import music_log
import organize_new_music as organizer  # SINGLES_ALBUM
from config import DASHBOARD_PATH as OUTPUT_PATH
from config import LIBRARY_DIR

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

# Categorical slot 1 from the dataviz reference palette, reused for the
# single-series "biggest artists" storage bar chart.
STORAGE_BAR_COLOR = "#2a78d6"       # Light-mode bar color.
STORAGE_BAR_COLOR_DARK = "#3987e5"  # Dark-mode bar color.


# Escape a value for safe embedding in the generated HTML.
def _esc(s):
    return (str(s or "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


# Format a byte count as a human-readable KB/MB/GB string, 1 decimal place
# (whole bytes stay unrounded since a fraction of a byte is meaningless).
def _human_size(num_bytes):
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


# Walk LIBRARY_DIR (artist/album/*.mp3 layout, see organize_new_music.py) and
# total up on-disk mp3 size per artist. Returns (per-artist totals sorted
# descending by size, overall total bytes, artist count, album count, track count).
def compute_storage_report():
    artist_totals = defaultdict(int)
    total_bytes = 0
    artist_count = 0
    album_count = 0
    track_count = 0
    if not os.path.isdir(LIBRARY_DIR):
        return {}, 0, 0, 0, 0

    # Walk every artist folder in the library.
    for artist in os.listdir(LIBRARY_DIR):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        artist_count += 1
        # Walk every album folder for this artist.
        for album in os.listdir(artist_path):
            album_path = os.path.join(artist_path, album)
            if not os.path.isdir(album_path):
                continue
            album_count += 1
            # Sum every mp3's size into both the artist total and the grand total.
            for name in os.listdir(album_path):
                if not name.lower().endswith(".mp3"):
                    continue
                size = os.path.getsize(os.path.join(album_path, name))
                artist_totals[artist] += size
                total_bytes += size
                track_count += 1

    sorted_totals = dict(sorted(artist_totals.items(), key=lambda kv: -kv[1]))
    return sorted_totals, total_bytes, artist_count, album_count, track_count


# Count owned artists per genre, via music_genre.read_artist_genre() (peeks each artist's
# representative first track's ID3 genre tag - cheap, local, no network, same read the Library
# page already does live). An artist with no genre tag anywhere counts under "Unknown", same
# convention the Library page uses. Returned sorted most-common genre first.
def compute_genre_mix():
    counts = defaultdict(int)
    if not os.path.isdir(LIBRARY_DIR):
        return counts
    for artist in os.listdir(LIBRARY_DIR):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        genre = music_genre.read_artist_genre(artist_path) or "Unknown"
        counts[genre] += 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


# Count owned albums per decade, via music_age's cache-only album release years
# (music_age.cached_album_release_year - never touches the network) bucketed with
# music_age.decade_for_year, the one shared decade-bucketing helper the Library page's own
# decade-browse links use too. An album with no cached year yet just isn't counted - same
# "unknown means not shown" convention the rest of this dashboard's charts use.
def compute_decade_mix():
    counts = defaultdict(int)
    if not os.path.isdir(LIBRARY_DIR):
        return counts
    for artist in os.listdir(LIBRARY_DIR):
        artist_path = os.path.join(LIBRARY_DIR, artist)
        if not os.path.isdir(artist_path):
            continue
        for album in os.listdir(artist_path):
            if album == organizer.SINGLES_ALBUM or not os.path.isdir(os.path.join(artist_path, album)):
                continue
            year = music_age.cached_album_release_year(artist, album)
            decade = music_age.decade_for_year(year)
            if decade is not None:
                counts[f"{decade}s"] += 1
    return dict(sorted(counts.items()))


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


# Render the "biggest artists by storage" horizontal bar chart as HTML, capped
# at the top 10 by size.
def render_storage_bar_chart(artist_totals):
    if not artist_totals:
        return '<p class="empty">No library files found yet.</p>'
    top = list(artist_totals.items())[:10]
    # Work out the biggest artist's size, to scale every bar's width against it.
    max_bytes = top[0][1] or 1
    rows = []
    for artist, size in top:
        pct = max(2, round((size / max_bytes) * 100))
        rows.append(f"""
        <div class="bar-row">
          <div class="bar-row-label">{_esc(artist)}</div>
          <div class="bar-track">
            <div class="bar-fill" style="width:{pct}%; --bar-color:{STORAGE_BAR_COLOR}; --bar-color-dark:{STORAGE_BAR_COLOR_DARK};"></div>
          </div>
          <div class="bar-row-value">{_human_size(size)}</div>
        </div>""")
    return "\n".join(rows)


# Render a generic "label -> count" horizontal bar chart as HTML - same bar-row/bar-track/
# bar-fill markup as render_storage_bar_chart above, just with a plain integer value instead of a
# byte count, so it's reusable for both the genre-mix and decade-mix charts below without
# duplicating the row-rendering loop for each.
def render_count_bar_chart(counts, limit=10):
    if not counts:
        return '<p class="empty">Not enough cached data yet.</p>'
    top = list(counts.items())[:limit]
    # Work out the biggest count, to scale every bar's width against it.
    max_count = max(c for _label, c in top) or 1
    rows = []
    for label, count in top:
        pct = max(2, round((count / max_count) * 100))
        rows.append(f"""
        <div class="bar-row">
          <div class="bar-row-label">{_esc(label)}</div>
          <div class="bar-track">
            <div class="bar-fill" style="width:{pct}%; --bar-color:{STORAGE_BAR_COLOR}; --bar-color-dark:{STORAGE_BAR_COLOR_DARK};"></div>
          </div>
          <div class="bar-row-value">{count}</div>
        </div>""")
    return "\n".join(rows)


# Render the library's total-size-over-time growth history as a bar chart (one bar per logged
# snapshot, oldest of the most recent `limit` first) - same bar-row markup as the other charts on
# this page. render_growth_table below already shows this same size_rows data as a table; this is
# just a chart-shaped view of it, per the brief's "reuse the existing bar-chart CSS pattern" ask.
def render_growth_bar_chart(size_rows, limit=12):
    if not size_rows:
        return '<p class="empty">No size history logged yet.</p>'
    ordered = sorted(size_rows, key=lambda r: r["timestamp"])[-limit:]
    # Work out the biggest snapshot's size, to scale every bar's width against it.
    max_bytes = max((int(r["total_bytes"] or 0) for r in ordered), default=0) or 1
    rows = []
    for r in ordered:
        size = int(r["total_bytes"] or 0)
        pct = max(2, round((size / max_bytes) * 100))
        rows.append(f"""
        <div class="bar-row">
          <div class="bar-row-label">{_esc(r['timestamp'].split('T')[0])}</div>
          <div class="bar-track">
            <div class="bar-fill" style="width:{pct}%; --bar-color:{STORAGE_BAR_COLOR}; --bar-color-dark:{STORAGE_BAR_COLOR_DARK};"></div>
          </div>
          <div class="bar-row-value">{_human_size(size)}</div>
        </div>""")
    return "\n".join(rows)


# Render the library growth history table as HTML, newest first, capped at 200 rows.
def render_growth_table(size_rows):
    # Show a placeholder message if there's nothing logged yet.
    if not size_rows:
        return '<p class="empty">No size history logged yet.</p>'
    rows = []
    # Build one table row per snapshot, most recent first, capped at 200.
    for r in sorted(size_rows, key=lambda r: r["timestamp"], reverse=True)[:200]:
        rows.append(f"""
        <tr>
          <td>{_esc(r['timestamp'])}</td>
          <td class="num">{_human_size(int(r['total_bytes'] or 0))}</td>
          <td class="num">{int(r['artist_count'] or 0):,}</td>
          <td class="num">{int(r['album_count'] or 0):,}</td>
        </tr>""")
    return f"""
    <table>
      <thead>
        <tr>
          <th>Snapshot</th><th class="num">Total size</th><th class="num">Artists</th><th class="num">Albums</th>
        </tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
    {f'<p class="empty">Showing 200 most recent of {len(size_rows)} rows.</p>' if len(size_rows) > 200 else ''}"""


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


# Roll the exact-cost agent usage rows (music_log.read_agent_usage_rows_exact)
# up into a per-batch breakdown: each batch's agent invocations in the order
# they were logged, plus a running cost total for that batch.
def build_exact_batch_breakdown(exact_rows):
    # One accumulator dict per batch id, created on first touch.
    batches = {}
    # Walk every exact-cost row, appending it to its batch's agent list and running total.
    for r in exact_rows:
        b = batches.setdefault(r["batch_id"], {"timestamp": r["timestamp"], "agents": [], "total_cost": 0.0})
        # Track the earliest timestamp seen for this batch.
        b["timestamp"] = min(b["timestamp"], r["timestamp"])
        b["agents"].append({"role": r["agent_role"], "model": r["model"], "cost": r["cost_usd"]})
        b["total_cost"] += r["cost_usd"]
    # Return the batches sorted newest-first, same ordering as build_batch_summary.
    return dict(sorted(batches.items(), key=lambda kv: kv[1]["timestamp"], reverse=True))


# Render the exact per-batch agent cost breakdown as HTML - one block per
# batch, each listing every agent invocation logged for it (role, model, cost).
def render_exact_breakdown(breakdown):
    if not breakdown:
        return '<p class="empty">No exact agent costs logged yet.</p>'
    blocks = []
    # Build one card per batch, most recent first (breakdown is already sorted that way).
    for batch_id, b in breakdown.items():
        # Build one bullet line per agent invocation logged under this batch.
        agent_lines = "".join(
            f'<li>{_esc(a["role"])} <span class="model-tag">({_esc(a["model"])})</span> '
            f'<span class="agent-cost">${a["cost"]:.4f}</span></li>'
            for a in b["agents"]
        )
        blocks.append(f"""
        <div class="batch-block">
          <div class="batch-block-header">
            <strong>{_esc(batch_id)}</strong>
            <span class="batch-block-total">${b['total_cost']:.4f} · {len(b['agents'])} agent(s)</span>
          </div>
          <ul class="agent-list">{agent_lines}</ul>
        </div>""")
    return "\n".join(blocks)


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
    # Read every log fresh off disk - track events, the legacy estimated agent
    # log, and the current exact-cost agent DB.
    track_rows = music_log.read_rows()
    agent_rows = music_log.read_agent_rows()
    exact_rows = music_log.read_agent_usage_rows_exact()

    # Roll the raw rows up into batch/model summaries.
    batches = build_batch_summary(track_rows, agent_rows)
    model_totals = build_model_totals(agent_rows)
    exact_breakdown = build_exact_batch_breakdown(exact_rows)
    lifetime_exact_cost = sum(r["cost_usd"] for r in exact_rows)

    # Walk the library on disk for the storage section, and read its growth history.
    artist_totals, total_storage_bytes, artist_count, album_count, track_count = compute_storage_report()
    size_rows = music_log.read_size_rows()
    biggest_artist = next(iter(artist_totals), None)

    # Library composition: genre mix (live ID3 read) and decade mix (music_age's cached years).
    genre_mix = compute_genre_mix()
    decade_mix = compute_decade_mix()

    # Compute the top-line totals for the stat tile row.
    total_added = sum(b["added"] for b in batches.values())
    total_duplicate = sum(b["duplicate"] for b in batches.values())
    total_failed = sum(b["failed"] for b in batches.values())
    total_tokens = sum(int(r["tokens"] or 0) for r in agent_rows)
    total_cost = sum(float(r["estimated_cost_usd"] or 0) for r in agent_rows if r["estimated_cost_usd"])

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Build the six stat tiles as one combined HTML string.
    stat_tiles = "".join([
        render_stat_tile("Batches", len(batches)),
        render_stat_tile("Tracks added", total_added, f"{total_duplicate} duplicate, {total_failed} failed"),
        render_stat_tile("Total tokens", f"{total_tokens:,}"),
        render_stat_tile("Est. cost (legacy)", f"${total_cost:.4f}", "old blended-rate guess, frozen 2026-07-31"),
        render_stat_tile("Lifetime cost (exact)", f"${lifetime_exact_cost:.4f}", f"{len(exact_rows)} agent calls logged"),
        render_stat_tile("Total songs", f"{track_count:,}"),
        render_stat_tile("Library size", _human_size(total_storage_bytes), f"{artist_count} artists, {album_count} albums"),
        render_stat_tile("Biggest artist", biggest_artist or "–", _human_size(artist_totals[biggest_artist]) if biggest_artist else ""),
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
  .batch-block {{ background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 14px 18px; margin-bottom: 12px; }}
  .batch-block-header {{ display: flex; justify-content: space-between; align-items: baseline; font-size: 13px; margin-bottom: 8px; }}
  .batch-block-total {{ color: var(--text-secondary); font-variant-numeric: tabular-nums; }}
  .agent-list {{ list-style: none; margin: 0; padding: 0; font-size: 13px; }}
  .agent-list li {{ display: flex; justify-content: space-between; gap: 12px; padding: 4px 0; border-bottom: 1px solid var(--gridline); }}
  .agent-list li:last-child {{ border-bottom: none; }}
  .model-tag {{ color: var(--text-muted); }}
  .agent-cost {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
  footer {{ margin-top: 40px; font-size: 12px; color: var(--text-muted); line-height: 1.6; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Music Pipeline Dashboard</h1>
  <p class="subtitle">Generated {generated_at}</p>

  <div class="stat-row">{stat_tiles}</div>

  <section>
    <h2>Agent cost breakdown (exact)</h2>
    <div class="table-scroll">{render_exact_breakdown(exact_breakdown)}</div>
  </section>

  <section>
    <h2>Estimated cost by model (legacy)</h2>
    {render_cost_bar_chart(model_totals)}
  </section>

  <section>
    <h2>Biggest artists</h2>
    {render_storage_bar_chart(artist_totals)}
  </section>

  <h1 style="font-size:18px; margin:40px 0 4px;">Library Composition</h1>
  <p class="subtitle" style="margin-bottom:20px;">What's actually in the library right now - genre/decade
    mix and size growth over time, built from the same on-disk data as the Library page.</p>

  <section>
    <h2>Genre mix</h2>
    {render_count_bar_chart(genre_mix)}
  </section>

  <section>
    <h2>Decade mix</h2>
    {render_count_bar_chart(decade_mix)}
  </section>

  <section>
    <h2>Library growth</h2>
    {render_growth_bar_chart(size_rows)}
    <div class="table-scroll" style="margin-top:16px">{render_growth_table(size_rows)}</div>
  </section>

  <section>
    <h2>Batches</h2>
    <div class="table-scroll">{render_batches_table(batches)}</div>
  </section>

  <section>
    <h2>Agent usage (legacy estimate)</h2>
    <div class="table-scroll">{render_agent_table(agent_rows)}</div>
  </section>

  <footer>
    "Agent cost breakdown (exact)" above is computed from each agent's own
    transcript file - its real input/output/cache token counts, priced at
    current Anthropic API list rates (see log_agent_costs.py for the exact
    rates and the date they were checked). Everything below it labeled
    "legacy" is the older blended-rate estimate this replaced, frozen as of
    2026-07-31 and kept only so old rows aren't lost. Either way, this
    pipeline runs through a Claude Code session, not a metered API key, so
    even the exact figures are a relative cost comparison, not an actual bill.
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

    # Log one growth snapshot per dashboard regen - not from build_html() itself,
    # since webapp.py's dashboard_page() route calls that on every page view and
    # shouldn't spam the history log with one row per visit.
    _, total_bytes, artist_count, album_count, _ = compute_storage_report()
    music_log.log_size_snapshot(total_bytes, artist_count, album_count)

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

    # Check the exact-cost batch breakdown groups by batch and totals correctly.
    exact_rows = [
        {"batch_id": "b1", "timestamp": "2026-01-01T00:00:00", "agent_role": "owned-taste", "model": "haiku", "cost_usd": 0.02},
        {"batch_id": "b1", "timestamp": "2026-01-01T00:00:01", "agent_role": "merge-rank", "model": "sonnet", "cost_usd": 0.20},
        {"batch_id": "b2", "timestamp": "2026-01-02T00:00:00", "agent_role": "block-1", "model": "haiku", "cost_usd": 0.01},
    ]
    breakdown = build_exact_batch_breakdown(exact_rows)
    assert list(breakdown.keys()) == ["b2", "b1"]  # newest batch first
    assert len(breakdown["b1"]["agents"]) == 2
    assert abs(breakdown["b1"]["total_cost"] - 0.22) < 1e-9
    assert abs(breakdown["b2"]["total_cost"] - 0.01) < 1e-9

    # Check the human-readable size formatting at each unit boundary.
    assert _human_size(500) == "500 B"
    assert _human_size(2048) == "2.0 KB"
    assert _human_size(5 * 1024 * 1024) == "5.0 MB"
    assert _human_size(3 * 1024 * 1024 * 1024) == "3.0 GB"

    # Check compute_storage_report() against a scratch library folder, swapping
    # LIBRARY_DIR for the duration of the test like remove_music.py's selftest does.
    import tempfile
    global LIBRARY_DIR
    real_library_dir = LIBRARY_DIR
    with tempfile.TemporaryDirectory() as tmp:
        LIBRARY_DIR = tmp
        # Build two artists: one with two albums (3 tracks), one with one album (1 track).
        os.makedirs(os.path.join(tmp, "Artist A", "Album One"))
        os.makedirs(os.path.join(tmp, "Artist A", "Album Two"))
        os.makedirs(os.path.join(tmp, "Artist B", "Singles"))
        with open(os.path.join(tmp, "Artist A", "Album One", "Track 1.mp3"), "wb") as f:
            f.write(b"x" * 100)
        with open(os.path.join(tmp, "Artist A", "Album Two", "Track 2.mp3"), "wb") as f:
            f.write(b"x" * 200)
        with open(os.path.join(tmp, "Artist B", "Singles", "Track 3.mp3"), "wb") as f:
            f.write(b"x" * 50)
        # A non-mp3 file in the mix should be ignored.
        with open(os.path.join(tmp, "Artist A", "Album One", "cover.jpg"), "wb") as f:
            f.write(b"x" * 999)

        artist_totals, total_bytes, artist_count, album_count, track_count = compute_storage_report()
        assert artist_totals == {"Artist A": 300, "Artist B": 50}  # sorted descending by size
        assert total_bytes == 350
        assert artist_count == 2
        assert album_count == 3
        assert track_count == 3

        # Check compute_genre_mix()/compute_decade_mix() against the same scratch library, by
        # swapping out the underlying per-artist/per-album lookups (same monkeypatch idea
        # music_genre.py's own selftest uses for _itunes_genre_lookup) rather than touching
        # either module's real on-disk cache.
        real_read_genre = music_genre.read_artist_genre
        real_cached_year = music_age.cached_album_release_year
        music_genre.read_artist_genre = lambda artist_path: "Rock" if "Artist A" in artist_path else None
        music_age.cached_album_release_year = lambda artist, album: 1994 if album == "Album One" else None
        try:
            genre_mix = compute_genre_mix()
            assert genre_mix.get("Rock") == 1     # Artist A
            assert genre_mix.get("Unknown") == 1  # Artist B (no genre)
            decade_mix = compute_decade_mix()
            assert decade_mix == {"1990s": 1}  # only Album One has a cached year; Singles excluded
        finally:
            music_genre.read_artist_genre = real_read_genre
            music_age.cached_album_release_year = real_cached_year

        # An empty/missing library directory returns all zeros, not an error.
        empty_dir = os.path.join(tmp, "does-not-exist")
        LIBRARY_DIR = empty_dir
        assert compute_storage_report() == ({}, 0, 0, 0, 0)
        assert compute_genre_mix() == {}
        assert compute_decade_mix() == {}
    LIBRARY_DIR = real_library_dir

    # Render functions: pure, no disk - the generic count bar chart and the growth bar chart.
    assert render_count_bar_chart({}) == '<p class="empty">Not enough cached data yet.</p>'
    assert "Rock" in render_count_bar_chart({"Rock": 5, "Jazz": 2})
    assert render_growth_bar_chart([]) == '<p class="empty">No size history logged yet.</p>'
    growth_html = render_growth_bar_chart([
        {"timestamp": "2026-01-01T00:00:00", "total_bytes": "100", "artist_count": "1", "album_count": "1"},
        {"timestamp": "2026-01-02T00:00:00", "total_bytes": "200", "artist_count": "2", "album_count": "2"},
    ])
    assert "2026-01-02" in growth_html and "200 B" in growth_html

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
