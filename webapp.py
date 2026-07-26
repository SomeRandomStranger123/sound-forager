# Music Pipeline Web App
# SomeRandomStranger123
# 7/26/2026
# Local Flask front end over the existing CLI scripts, for anyone who'd
# rather click buttons than remember script names/flags. Runs everything
# in-process (imports the scripts as modules instead of shelling out) and
# tracks anything slow (fetching, scanning, the recommendation pipeline) as
# a background job with a live-updating status page, so the browser never
# just hangs on a multi-minute request.
#
# Recommendations (/recommend) shell out to a *separate*, standalone
# `claude` CLI in headless mode to run the same music-pipeline skill this
# project's chat-driven Claude Code skill already uses
# (.claude\skills\music-pipeline\SKILL.md) - that file is untouched, so
# asking Claude Code directly in chat ("get me some new music") still works
# exactly as before. This page is an alternate way to trigger the same
# pipeline from a browser, bridging the "confirm before fetching" gate
# through two separate headless calls instead of a chat reply.
#
#     python webapp.py
#     python webapp.py --port 8080
#     python webapp.py --selftest

# Import necessary modules
import argparse
import contextlib
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, url_for

import artist_info
import config
import dashboard
import fetch_recommendations
import fill_gaps
import find_incomplete_albums
import music_log
import navidrome_playlist
import organize_new_music
import remove_music
import set_music_root
import undo_batch

# Set global variables - app setup
MUSIC_DIR = os.path.dirname(os.path.abspath(__file__))  # cwd every headless `claude` call runs from.

app = Flask(__name__)
app.secret_key = os.urandom(24)  # Only used for one-request flash messages - fine to regenerate every start.

# Set global variables - background job tracking
JOBS = {}  # job_id -> job dict ("id","kind","title","status","log","result","return_url").
# ponytail: no lock guarding JOBS itself - CPython dict item assignment is already atomic under the
# GIL, so a lock around a single `JOBS[id] = job` would just be ceremony. Ceiling: relies on CPython
# specifically. Upgrade path: add one back if this ever runs under a free-threaded (no-GIL) build.
RUN_LOCK = threading.Lock()  # Only one job body (or the synchronous undo action) runs at a time - avoids
                              # both a real file-move race and a sys.stdout-redirect race (redirecting
                              # sys.stdout is process-global, not per-thread, so two jobs capturing output
                              # at once would scramble each other's log).
# ponytail: RUN_LOCK serializes every job kind, not just the library-mutating ones (a read-only gap
# scan blocks a concurrent fetch too). Ceiling: fine for a single-user local tool. Upgrade path: give
# each job its own output buffer instead of swapping sys.stdout process-wide, then only serialize the
# jobs that actually touch the library.
CLAUDE_ALLOWED_TOOLS = "Bash,Agent"  # Tools pre-approved for the headless `claude -p` call, since it has
                                      # no TTY to answer a permission prompt.
# Verified against a live `claude` CLI install: subagent spawning worked fine in headless mode with
# "Agent" left out of --allowedTools entirely (permission_denials came back empty), so this string
# isn't actually gating anything today - left as-is since it doesn't hurt, but it's not load-bearing.

# The 7 recommendation types the music-pipeline skill's Phase 1 can spawn, same order as SKILL.md.
RECOMMEND_TYPES = [
    ("owned-taste", "Owned-taste"),
    ("most-played", "Most-played"),
    ("wildcard-adjacent-genres", "Wildcard: adjacent/neighboring genres"),
    ("wildcard-deep-cuts", "Wildcard: deep cuts / B-sides"),
    ("wildcard-influencer-adjacent", "Wildcard: influencer/adjacent artists"),
    ("wildcard-trending", "Wildcard: currently trending"),
    ("wildcard-different-era", "Wildcard: different era/decade"),
]

# Matches the delimited block Stage A's prompt tells Claude to end its reply with.
_RESULT_BLOCK_RE = re.compile(
    r"===RECOMMEND_RESULT_JSON===\s*(\{.*?\})\s*===END_RECOMMEND_RESULT_JSON===", re.DOTALL
)

# Matches the delimited block the playlist Stage A prompt tells Claude to end its reply with.
_PLAYLIST_RESULT_BLOCK_RE = re.compile(
    r"===PLAYLIST_RESULT_JSON===\s*(\{.*?\})\s*===END_PLAYLIST_RESULT_JSON===", re.DOTALL
)


# File-like object that appends complete lines to a job's log as they're printed, so a status page
# polling the job can show output as it happens instead of only once the whole thing finishes.
class _JobLogWriter:
    # Set up an empty line buffer for this job.
    def __init__(self, job):
        self.job = job
        self._buf = ""  # Holds whatever's been written since the last newline.

    # Buffer incoming text and flush any complete lines out to the job's log.
    def write(self, text):
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line:
                self.job["log"].append(line)

    # No-op - print() calls flush(), but there's nothing buffered that needs one.
    def flush(self):
        pass


# Create a new job entry, register it in JOBS, and return it.
def _new_job(kind, title, return_url=None):
    job = {
        "id": uuid.uuid4().hex[:12],   # Short random id - used in the URL and /api/job/<id>.
        "kind": kind,                  # Which route started this job - templates branch on it.
        "title": title,                # Heading shown on the job status page.
        "status": "running",           # "running" | "done" | "error".
        "log": [],                     # Lines captured from the job's stdout, in order.
        "result": None,                # Whatever the job function returns, once done.
        "return_url": return_url,      # Where the status page's "Back" link should point.
    }
    JOBS[job["id"]] = job
    return job


# Start `fn` in a background thread, capturing its stdout into the job's log, and return the new
# job's id right away so the caller can redirect to its status page.
def start_job(kind, title, fn, return_url=None):
    job = _new_job(kind, title, return_url)

    def runner():
        # Bail out immediately if something else is already running - don't queue, don't wait.
        if not RUN_LOCK.acquire(blocking=False):
            job["log"].append("Another job is already running - try again once it finishes.")
            job["status"] = "error"
            return
        # Swap stdout to this job's log writer so every print() inside fn() lands in job["log"].
        old_stdout = sys.stdout
        sys.stdout = _JobLogWriter(job)
        try:
            job["result"] = fn()
            job["status"] = "done"
        except Exception as e:
            job["log"].append(f"ERROR: {e}")
            job["status"] = "error"
        finally:
            # Always put stdout back and release the lock, even if fn() blew up.
            sys.stdout = old_stdout
            RUN_LOCK.release()

    threading.Thread(target=runner, daemon=True).start()
    return job["id"]


# Run `fn` synchronously under the same RUN_LOCK background jobs use, for a quick action (undo)
# that doesn't need a job/status page of its own. Returns (output_or_none, error_message_or_none).
def _run_locked(fn):
    if not RUN_LOCK.acquire(blocking=False):
        return None, "Another job is already running - try again once it finishes."
    try:
        return fn(), None
    finally:
        RUN_LOCK.release()


# Resolve the actual binary to invoke for the headless `claude` CLI. On Windows, `claude`
# installs as an npm `.cmd` shim that just wraps a real claude.exe one level down - and
# Windows' own implicit cmd.exe handling of .bat/.cmd files breaks if ANY directory in the
# path (e.g. a username) contains an `&` (cmd.exe treats it as a command separator even
# inside what looks like a quoted path). shutil.which() still finds the shim fine, which is
# why availability checks passed while the actual subprocess call failed with WinError 2 -
# so resolve straight through to the inner .exe instead of ever routing through cmd.exe.
# Returns None if nothing usable was found.
def _resolve_claude_exe():
    # Find whatever's on PATH first - on Windows this resolves the .cmd shim, not the real .exe.
    shim_path = shutil.which("claude")
    if not shim_path:
        return None
    # On Windows, swap the shim path for the real .exe it wraps, if it's actually there.
    if sys.platform == "win32" and shim_path.lower().endswith((".cmd", ".bat")):
        # Matches the exact relative path the npm-generated shim itself invokes.
        inner_exe = os.path.join(
            os.path.dirname(shim_path), "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe"
        )
        if os.path.isfile(inner_exe):
            return inner_exe
    return shim_path


# Check whether a `claude` binary is reachable on PATH.
def _claude_available():
    return _resolve_claude_exe() is not None


# Check whether Navidrome is fully set up (URL, user, and a stored password) without ever reading
# or displaying the password itself.
def _navidrome_configured():
    # Read the URL/user the same way navidrome_top.py does - env var first, registry fallback.
    url = os.environ.get("NAVIDROME_URL") or config._registry_env("NAVIDROME_URL")
    user = os.environ.get("NAVIDROME_USER") or config._registry_env("NAVIDROME_USER")
    if not url or not user:
        return False
    # Only check that a password EXISTS in Credential Manager - never fetch it just to throw it away.
    try:
        import keyring
        return bool(keyring.get_password("navidrome", user))
    except Exception:
        return False


# Build the Phase 0-2 prompt for the headless "recommend" call. Tells Claude to skip Phase 0.5's
# tkinter dialog (these params already came from the web form) and to stop before Phase 3, ending
# with a delimited JSON block instead of a chat-style confirmation question nobody can answer.
def _build_stage_a_prompt(batch_id, params):
    return "\n".join([
        'Follow the music-pipeline skill for this project '
        '(see .claude\\skills\\music-pipeline\\SKILL.md), running Phase 0 through Phase 2 only. '
        f'Use batch id "{batch_id}" (already minted) for every logging call that needs one, '
        'instead of minting a new one.',
        '',
        "Skip Phase 0.5's confirm_run_params.py dialog entirely - these run parameters were already "
        "confirmed through a web form, so treat them as already-confirmed input to Phase 1 and Phase 2:",
        json.dumps(params, indent=2),
        '',
        'Run Phase 0 as normal, then Phase 1 (spawn the included recommendation-type agents per the '
        'parameters above) and Phase 2 (merge/rank).',
        '',
        'STOP after Phase 2. Do not run Phase 3, do not fetch or download anything, and do not ask a '
        'confirmation question in your reply - the caller is a script, not a chat session, and cannot '
        'answer one. Instead, end your final message with exactly one block in this exact format, and '
        'nothing else after it:',
        '',
        '===RECOMMEND_RESULT_JSON===',
        '{"batch_id": "' + batch_id + '", "tracks": [{"query": "Artist - Title", "reason": "why it made the cut"}]}',
        '===END_RECOMMEND_RESULT_JSON===',
    ])


# Build the Phase 3 prompt for the headless "fetch" call, given an already-approved track list.
def _build_stage_b_prompt(batch_id, tracks):
    lines = [
        'Follow the music-pipeline skill for this project '
        '(see .claude\\skills\\music-pipeline\\SKILL.md), running Phase 3 only (fetch, tag, organize). '
        f'Use batch id "{batch_id}".',
        '',
        'This exact list was already recommended and approved by the user - fetch every one of these, '
        'exactly as Phase 3 describes (fan out fetch_recommendations.py --no-organize in blocks of up '
        f'to 5 under this batch id, then run organize_new_music.py --batch {batch_id} once at the end):',
        '',
    ]
    lines += [f"- {t['query']}" for t in tracks]  # One line per approved track.
    lines += ['', 'Report a short summary (under 150 words) of what was added and what failed.']
    return "\n".join(lines)


# Print one short, human-readable line for a stream-json event, so a job's log fills in live as
# the run actually progresses instead of staying blank until a (possibly multi-subagent, multi-
# minute) run finishes completely. Deliberately shallow parsing - just enough to show "something
# is happening and here's roughly what," not a full transcript.
def _log_claude_event(event):
    etype = event.get("type")
    # An assistant turn that used a tool - print which tool and a short detail about it.
    if etype == "assistant":
        for block in (event.get("message") or {}).get("content", []):
            if block.get("type") != "tool_use":
                continue
            tool_input = block.get("input") or {}
            detail = tool_input.get("description") or tool_input.get("command") or tool_input.get("prompt") or ""
            print(f"  [{block.get('name', 'tool')}] {str(detail)[:100]}".rstrip())
    # A turn-summary event - print its short human-readable status line, if it has one.
    elif etype == "system" and event.get("subtype") == "post_turn_summary":
        detail = event.get("status_detail")
        if detail:
            print(f"  -> {detail}")


# Run one headless `claude -p` call from this project's directory and return its result text.
# Raises RuntimeError with a clear message on any failure - never returns a fake/empty result.
#
# Uses --output-format stream-json (one JSON event per line, as the run happens) instead of
# --output-format json's single blob at the very end - a multi-subagent Phase 1 fan-out can take
# a few minutes with the "json" mode printing nothing at all until it's completely done, which
# looks indistinguishable from a hang. Reads stdout on its own thread so a genuinely hung process
# can still be timed out below - iterating a pipe directly has no per-line timeout of its own.
def _run_claude(prompt, timeout):
    # Resolve the real executable to run before doing anything else.
    exe = _resolve_claude_exe()
    if not exe:
        raise RuntimeError("claude CLI not found on PATH - run: npm install -g @anthropic-ai/claude-code")

    # Launch the headless call - --output-format json gives back a parseable {result, cost, ...}
    # blob but only at the very end; --verbose is required for stream-json to actually emit events.
    cmd = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose", "--allowedTools", CLAUDE_ALLOWED_TOOLS]
    try:
        proc = subprocess.Popen(
            cmd, cwd=MUSIC_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
    except FileNotFoundError:
        raise RuntimeError("claude CLI not found on PATH - run: npm install -g @anthropic-ai/claude-code")

    # Set up a queue and a background thread to pump stdout lines into it as they arrive - lets
    # the loop below enforce the timeout even if the process goes quiet for a while.
    line_queue = queue.Queue()

    def _pump():
        for raw_line in proc.stdout:
            line_queue.put(raw_line)
        line_queue.put(None)  # sentinel - stdout closed, the process is finishing up

    threading.Thread(target=_pump, daemon=True).start()

    # Read every line as it arrives, logging progress and watching for the final result event,
    # until stdout closes or the deadline passes.
    final_result = None
    deadline = time.monotonic() + timeout
    while True:
        # Check the deadline before every read - kill and fail loudly if time's up.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            proc.kill()
            raise RuntimeError(f"claude CLI timed out after {timeout}s")
        try:
            raw_line = line_queue.get(timeout=min(remaining, 1.0))
        except queue.Empty:
            continue  # no new output yet - loop back around so the deadline check above still fires
        # A None sentinel means stdout closed - the process is done producing output.
        if raw_line is None:
            break
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        # Parse the line as one stream-json event and log it, keeping the final "result" event.
        try:
            event = json.loads(raw_line)
        except json.JSONDecodeError:
            continue  # shouldn't normally happen with stream-json - ignore stray non-JSON noise
        _log_claude_event(event)
        if event.get("type") == "result":
            final_result = event

    proc.wait(timeout=10)  # stdout already closed at this point - just reap the exit code

    # Fail loudly if the run never produced a result at all, or explicitly reported an error.
    if final_result is None:
        raise RuntimeError(f"claude CLI exited {proc.returncode} with no result - see the log above")
    if final_result.get("is_error"):
        raise RuntimeError(f"claude CLI reported an error: {str(final_result.get('result'))[:800]}")
    return final_result.get("result", "")


# Pull the RECOMMEND_RESULT_JSON block out of Stage A's result text.
def _parse_stage_a_result(text):
    m = _RESULT_BLOCK_RE.search(text or "")
    if not m:
        raise RuntimeError("Couldn't find a RECOMMEND_RESULT_JSON block in Claude's output.")
    data = json.loads(m.group(1))
    if "tracks" not in data:
        raise RuntimeError("RECOMMEND_RESULT_JSON block had no 'tracks' field.")
    return data


# Build the Phase 1-2 prompt for the headless "playlist" call - gathers the owned-library
# context and proposes a similarity-based tracklist, but stops short of actually creating
# anything in Navidrome (that's a separate, mechanical step once the user approves the list).
def _build_playlist_stage_a_prompt(seed_tracks):
    lines = [
        'Follow the music-playlist skill for this project '
        '(see .claude\\skills\\music-playlist\\SKILL.md), running Phase 1 and Phase 2 only '
        '(gather owned-library context, then propose a similarity-based tracklist drawn only '
        'from what\'s already owned).',
        '',
        'These are the seed tracks the playlist should feel similar to:',
    ]
    lines += [f"- {t}" for t in seed_tracks]
    lines += [
        '',
        'STOP after Phase 2. Do not create anything in Navidrome and do not ask a confirmation '
        'question in your reply - the caller is a script, not a chat session, and cannot answer '
        'one. Instead, end your final message with exactly one block in this exact format, and '
        'nothing else after it:',
        '',
        '===PLAYLIST_RESULT_JSON===',
        '{"tracks": [{"query": "Artist - Title", "reason": "why it fits"}]}',
        '===END_PLAYLIST_RESULT_JSON===',
    ]
    return "\n".join(lines)


# Pull the PLAYLIST_RESULT_JSON block out of the playlist Stage A result text.
def _parse_playlist_result(text):
    m = _PLAYLIST_RESULT_BLOCK_RE.search(text or "")
    if not m:
        raise RuntimeError("Couldn't find a PLAYLIST_RESULT_JSON block in Claude's output.")
    data = json.loads(m.group(1))
    if "tracks" not in data:
        raise RuntimeError("PLAYLIST_RESULT_JSON block had no 'tracks' field.")
    return data


# Job body for playlist Stage A - calls Claude headlessly to propose a tracklist from the
# owned library, similar to the given seed tracks.
def _run_playlist_stage_a(seed_tracks):
    print("Calling claude headlessly to pick similar owned tracks (this can take a minute or two)...")
    text = _run_claude(_build_playlist_stage_a_prompt(seed_tracks), timeout=600)
    print(text)
    result = _parse_playlist_result(text)
    print(f"\nGot {len(result.get('tracks', []))} candidate track(s).")
    return result


# Job body for playlist Stage B - purely mechanical, no further AI judgment needed: resolve
# the approved tracks to Navidrome song ids and create the playlist.
def _run_playlist_create(name, tracks):
    print(f"Creating playlist {name!r} from {len(tracks)} track(s)...")
    created, skipped = navidrome_playlist.build_playlist(name, tracks)
    summary = f"Created playlist {name!r} with {created}/{len(tracks)} track(s)."
    if skipped:
        summary += f" Not found in the library: {', '.join(skipped)}"
    print(summary)
    return {"created": created, "skipped": skipped}


# Job body for Stage A - mints the batch id, calls Claude, and returns the parsed candidate list.
def _run_stage_a(params):
    batch_id = music_log.new_batch_id()
    print(f"Batch: {batch_id}")
    print("Calling claude headlessly for Phase 0-2 (this can take a few minutes)...")
    text = _run_claude(_build_stage_a_prompt(batch_id, params), timeout=1200)
    print(text)
    result = _parse_stage_a_result(text)
    print(f"\nGot {len(result.get('tracks', []))} candidate track(s).")
    return result


# Job body for Stage B - calls Claude to fetch/tag/organize the approved list.
def _run_stage_b(batch_id, tracks):
    print(f"Batch: {batch_id}")
    print(f"Calling claude headlessly to fetch {len(tracks)} track(s) (this can take a while)...")
    text = _run_claude(_build_stage_b_prompt(batch_id, tracks), timeout=1800)
    print(text)
    return {"batch_id": batch_id, "summary": text}


# Job body for a gap scan - runs the read-only scan, then drops any manually-excluded artist/album
# fill_gaps.py itself knows to skip, same exclusions applied at fetch time today.
def _run_gaps_scan(artist_filter):
    incomplete = find_incomplete_albums.scan(artist_filter)
    results = []
    # Filter out the same manual exclusions fill_gaps.py applies before fetching.
    for artist, album, missing in incomplete:
        if artist.lower() in fill_gaps.EXCLUDE_ARTISTS or (artist.lower(), album.lower()) in fill_gaps.EXCLUDE_ALBUMS:
            print(f"SKIP (excluded): {artist} / {album}")
            continue
        results.append({"artist": artist, "album": album, "missing": missing})
    return results


# ---- Routes -----------------------------------------------------------

# Home page - top-line stats (reusing dashboard.py's own aggregation) plus quick links everywhere else.
@app.route("/")
def home():
    # Read both logs fresh off disk, same as dashboard.py does.
    track_rows = music_log.read_rows()
    agent_rows = music_log.read_agent_rows()
    batches = dashboard.build_batch_summary(track_rows, agent_rows)
    # Roll up total tokens/cost across every logged agent call.
    total_tokens = sum(int(r["tokens"] or 0) for r in agent_rows)
    total_cost = sum(float(r["estimated_cost_usd"] or 0) for r in agent_rows if r["estimated_cost_usd"])
    stats = {
        "batches": len(batches),                                      # Total batches ever logged.
        "added": sum(b["added"] for b in batches.values()),           # Tracks successfully added.
        "duplicate": sum(b["duplicate"] for b in batches.values()),   # Tracks already owned.
        "failed": sum(b["failed"] for b in batches.values()),         # Tracks that failed to fetch.
        "tokens": f"{total_tokens:,}",                                 # Formatted for display.
        "cost": f"${total_cost:.4f}",                                  # Formatted for display.
    }
    return render_template("home.html", active="home", stats=stats, library_dir=config.LIBRARY_DIR)


# Library page - walks the library folder structure into artist/album data, same underlying
# LIBRARY_DIR/SINGLES_ALBUM source library_summary.py uses, just structured instead of pre-formatted.
@app.route("/library")
def library_page():
    artists = []
    if os.path.isdir(config.LIBRARY_DIR):
        # Walk every artist folder, alphabetically.
        for artist in sorted(os.listdir(config.LIBRARY_DIR)):
            artist_path = os.path.join(config.LIBRARY_DIR, artist)
            if not os.path.isdir(artist_path):
                continue
            # Collect that artist's real albums, excluding the Singles catch-all folder.
            albums = sorted(
                a for a in os.listdir(artist_path)
                if a != organize_new_music.SINGLES_ALBUM and os.path.isdir(os.path.join(artist_path, a))
            )
            artists.append({"artist": artist, "albums": albums})
    return render_template("library.html", active="library", artists=artists)


# Remove-confirmation page - shows what would move to Trash (plus the artist's
# debut year, if MusicBrainz has one) before anything actually happens. Read-only,
# no RUN_LOCK needed - the mutating step is remove_execute below.
@app.route("/library/remove")
def remove_confirm():
    # Pull the artist (required) and optional album out of the query string.
    artist = request.args.get("artist", "").strip()
    album = request.args.get("album", "").strip() or None
    if not artist:
        abort(404)
    # Look up what would move to Trash and the artist's debut year for the confirmation page.
    matches = remove_music.find_matches(artist, album)
    year = artist_info.get_artist_start_year(artist)
    return render_template(
        "remove_confirm.html", active="library",
        artist=artist, album=album, matches=matches,
        target=f"{artist} - {album}" if album else artist,
        era=f"Active since {year}" if year else "Debut year unknown",
    )


# Actually move the matched files to Trash (and optionally blacklist the artist),
# synchronously - same as /undo/<batch_id>, just a few file moves, no job/status
# page needed.
@app.route("/library/remove/execute", methods=["POST"])
def remove_execute():
    artist = request.form.get("artist", "").strip()
    album = request.form.get("album", "").strip() or None
    if not artist:
        abort(404)

    # Move the matched files to Trash, then blacklist the artist too if the checkbox was ticked.
    def work():
        removed = remove_music.remove(artist, album)
        if request.form.get("blacklist"):
            music_log.add_blacklisted_artist(artist)
        return removed

    removed, err = _run_locked(work)
    if err:
        flash(err)
    else:
        target = f"{artist} - {album}" if album else artist
        blacklisted_note = " Blacklisted from future recommendations." if request.form.get("blacklist") else ""
        flash(f"Removed {removed} file(s) for {target} to Trash.{blacklisted_note}")
    return redirect(url_for("library_page"))


# Fetch-tracks page - GET shows the form, POST kicks off a background fetch+organize job.
@app.route("/fetch", methods=["GET", "POST"])
def fetch_page():
    if request.method == "POST":
        # Split the textarea into one query per non-blank line, same syntax as the CLI.
        queries = [q.strip() for q in request.form.get("queries", "").splitlines() if q.strip()]
        album = request.form.get("album", "").strip() or None
        if not queries:
            flash('Enter at least one "Artist - Title" line.')
            return redirect(url_for("fetch_page"))
        # Start the job and send the browser straight to its live status page.
        job_id = start_job(
            "fetch", f"Fetching {len(queries)} track(s)",
            lambda: fetch_recommendations.main(queries, forced_album=album),
            return_url=url_for("fetch_page"),
        )
        return redirect(url_for("job_page", job_id=job_id))
    return render_template("fetch.html", active="fetch")


# Find-gaps landing page - just the scan form.
@app.route("/gaps")
def gaps_page():
    return render_template("gaps.html", active="gaps")


# Kick off a background gap scan (optionally limited to one artist) and redirect to its status page.
@app.route("/gaps/scan", methods=["POST"])
def gaps_scan():
    artist = request.form.get("artist", "").strip() or None
    job_id = start_job(
        "gaps_scan", "Scanning for incomplete albums", lambda: _run_gaps_scan(artist),
        return_url=url_for("gaps_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Fetch whatever the user checked off on a completed gap scan's results, one album at a time - same
# forced-album approach fill_gaps.py uses so nothing splits into Singles.
@app.route("/gaps/fill", methods=["POST"])
def gaps_fill():
    # Look up the scan job the checkboxes refer back to.
    scan_job = JOBS.get(request.form.get("scan_job_id", ""))
    if not scan_job or scan_job["kind"] != "gaps_scan":
        abort(404)
    # Resolve the checked checkbox indices back to their (artist, album, missing) items.
    selected = {int(i) for i in request.form.getlist("idx")}
    items = [item for i, item in enumerate(scan_job["result"] or []) if i in selected]
    if not items:
        flash("Nothing selected.")
        return redirect(url_for("gaps_page"))

    # Fetch each selected album's missing tracks, forced onto its existing album folder.
    def work():
        for item in items:
            queries = [f"{item['artist']} - {title}" for title in item["missing"]]
            print(f"\n=== {item['artist']} / {item['album']} ({len(queries)} tracks) ===")
            fetch_recommendations.main(queries, forced_album=item["album"])

    job_id = start_job("gaps_fill", f"Filling {len(items)} album gap(s)", work, return_url=url_for("gaps_page"))
    return redirect(url_for("job_page", job_id=job_id))


# Undo page - lists every logged batch with a "Revert" button per row.
@app.route("/undo")
def undo_page():
    batches = [
        {"batch_id": b["batch_id"], "entries": b["entries"], "sample": undo_batch.format_sample(b["entries"])}
        for b in undo_batch.get_batches()
    ]
    return render_template("undo.html", active="undo", batches=batches)


# Revert one batch to Trash, synchronously - it's just a few file moves, no job/status page needed.
@app.route("/undo/<batch_id>", methods=["POST"])
def undo_revert(batch_id):
    def work():
        # Capture undo_batch.undo()'s prints so its summary line can be shown as a flash message.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            undo_batch.undo(batch_id)
        return buf.getvalue().strip()

    output, err = _run_locked(work)
    flash(err or output or "Nothing happened.")
    return redirect(url_for("undo_page"))


# Dashboard page - regenerates dashboard.py's HTML fresh on every request (no need to write it to
# disk first) with a small "back to app" link injected at the top.
@app.route("/dashboard")
def dashboard_page():
    html = dashboard.build_html()
    back_link = ('<p style="padding:16px 24px 0;font:14px system-ui,sans-serif">'
                 '<a href="/" style="color:#2a78d6">&larr; Back to app</a></p>')
    return html.replace("<body>", "<body>" + back_link, 1)


# Get-New-Music page - GET shows the run-parameters form (the web equivalent of confirm_run_params.py's
# tkinter dialog), POST kicks off Stage A (Phase 0-2, headless) and redirects to its status page.
@app.route("/recommend", methods=["GET", "POST"])
def recommend_page():
    if request.method == "POST":
        # Refuse to start a run with no CLI to run it - the form is disabled for this already, but a
        # direct POST could still get here.
        if not _claude_available():
            flash("The claude CLI isn't on PATH - see the note on this page.")
            return redirect(url_for("recommend_page"))

        library_mode = request.form.get("library_mode", "existing")
        seed = request.form.get("seed", "").strip()
        # A new/empty library has nothing else to seed recommendations from - require the field,
        # same validation confirm_run_params.py's dialog does.
        if library_mode == "new" and not seed:
            flash("Enter a few genres or artists you like to seed recommendations for a new library.")
            return redirect(url_for("recommend_page"))

        # Parse a numeric field, treating blank as "not set" rather than zero.
        def int_or_none(name):
            raw = request.form.get(name, "").strip()
            return int(raw) if raw else None

        # Same five values Phase 0.5's confirm dialog would have produced.
        params = {
            "library_mode": library_mode,
            "seed_taste": seed if library_mode == "new" else None,
            "desired_count": int_or_none("count"),
            "grab_count": int_or_none("grab"),
            "included_types": request.form.getlist("types") or [k for k, _ in RECOMMEND_TYPES],
        }

        job_id = start_job(
            "recommend_stage_a", "Building recommendations", lambda: _run_stage_a(params),
            return_url=url_for("recommend_page"),
        )
        return redirect(url_for("job_page", job_id=job_id))
    return render_template(
        "recommend.html", active="recommend", types=RECOMMEND_TYPES, claude_available=_claude_available()
    )


# Approve a Stage A result and kick off Stage B (Phase 3, headless) to actually fetch it.
@app.route("/recommend/approve/<job_id>", methods=["POST"])
def recommend_approve(job_id):
    # Only a finished, successful Stage A job can be approved.
    job = JOBS.get(job_id)
    if not job or job["kind"] != "recommend_stage_a" or job["status"] != "done" or not job["result"]:
        abort(404)
    batch_id = job["result"]["batch_id"]
    tracks = job["result"]["tracks"]

    new_job_id = start_job(
        "recommend_stage_b", f"Fetching {len(tracks)} approved track(s)",
        lambda: _run_stage_b(batch_id, tracks), return_url=url_for("home"),
    )
    return redirect(url_for("job_page", job_id=new_job_id))


# Playlist page - GET shows the seed-tracks/name form, POST kicks off Stage A (Phase 1-2,
# headless) and redirects to its status page.
@app.route("/playlist", methods=["GET", "POST"])
def playlist_page():
    if request.method == "POST":
        # Refuse to start a run with no CLI to run it, same guard recommend_page uses.
        if not _claude_available():
            flash("The claude CLI isn't on PATH - see the note on this page.")
            return redirect(url_for("playlist_page"))

        # Pull the playlist name and one seed track per non-blank textarea line.
        name = request.form.get("name", "").strip()
        seed_tracks = [q.strip() for q in request.form.get("seed_tracks", "").splitlines() if q.strip()]
        if not name:
            flash("Enter a playlist name.")
            return redirect(url_for("playlist_page"))
        if not seed_tracks:
            flash('Enter at least one seed "Artist - Title" line.')
            return redirect(url_for("playlist_page"))

        # Start Stage A and send the browser straight to its live status page.
        job_id = start_job(
            "playlist_stage_a", f"Building playlist candidates for {name!r}",
            lambda: _run_playlist_stage_a(seed_tracks), return_url=url_for("playlist_page"),
        )
        JOBS[job_id]["playlist_name"] = name  # remembered for the approve step below
        return redirect(url_for("job_page", job_id=job_id))
    return render_template("playlist.html", active="playlist", claude_available=_claude_available())


# Approve a playlist Stage A result and create the actual Navidrome playlist from whichever
# proposed tracks stayed checked - purely mechanical (navidrome_playlist.py), no second
# headless claude call needed.
@app.route("/playlist/approve/<job_id>", methods=["POST"])
def playlist_approve(job_id):
    # Only a finished, successful playlist Stage A job can be approved.
    job = JOBS.get(job_id)
    if not job or job["kind"] != "playlist_stage_a" or job["status"] != "done" or not job["result"]:
        abort(404)

    # Resolve the checked checkbox indices back to their proposed "Artist - Title" queries.
    name = request.form.get("name", "").strip() or job.get("playlist_name") or "New Playlist"
    all_tracks = job["result"].get("tracks", [])
    selected = {int(i) for i in request.form.getlist("idx")}
    tracks = [t["query"] for i, t in enumerate(all_tracks) if i in selected]
    if not tracks:
        flash("Nothing selected.")
        return redirect(url_for("job_page", job_id=job_id))

    # Start Stage B (the actual playlist creation) and send the browser to its status page.
    new_job_id = start_job(
        "playlist_stage_b", f"Creating playlist {name!r}",
        lambda: _run_playlist_create(name, tracks), return_url=url_for("playlist_page"),
    )
    return redirect(url_for("job_page", job_id=new_job_id))


# Settings page - every config.py path plus Navidrome/claude-CLI status, read-only except for the
# music-root form below.
@app.route("/settings")
def settings_page():
    paths = {
        "MUSIC_ROOT": config.MUSIC_ROOT,
        "LIBRARY_DIR": config.LIBRARY_DIR,
        "INCOMING_DIR": config.INCOMING_DIR,
        "TRASH_DIR": config.TRASH_DIR,
        "LOG_PATH": config.LOG_PATH,
        "AGENT_LOG_PATH": config.AGENT_LOG_PATH,
        "DASHBOARD_PATH": config.DASHBOARD_PATH,
    }
    return render_template(
        "settings.html", active="settings", paths=paths,
        navidrome_configured=_navidrome_configured(), claude_available=_claude_available(),
    )


# Change MUSIC_ROOT - same setx mechanism set_music_root.py uses. Doesn't affect this already-running
# process (env vars are read once at import time) - the settings page tells the user to restart.
@app.route("/settings/root", methods=["POST"])
def settings_change_root():
    new_root = request.form.get("music_root", "").strip()
    if not new_root:
        flash("No path given. Nothing was saved.")
        return redirect(url_for("settings_page"))
    # Capture set_music_root.main()'s prints so its confirmation lines show as a flash message.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        set_music_root.main(new_root)
    flash(buf.getvalue().strip())
    return redirect(url_for("settings_page"))


# Job status page - shared by every background job kind, the template branches on job["kind"].
@app.route("/job/<job_id>")
def job_page(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    return render_template("job.html", active=None, job=job)


# Polled by the job status page's JS every ~1.5s for live log updates.
@app.route("/api/job/<job_id>")
def api_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    return jsonify({"status": job["status"], "log": job["log"]})


# Run a batch of quick checks on the pure job-log/parsing/formatting logic.
def _selftest():
    # JobLogWriter buffers partial writes into complete lines, same as real print() calls would.
    job = {"log": []}
    w = _JobLogWriter(job)
    w.write("Hello ")
    w.write("world\n")
    w.write("second line\n")
    assert job["log"] == ["Hello world", "second line"]

    # Stage A result-block parsing pulls the JSON out of the delimited block, ignoring any preamble.
    text = (
        "Some preamble text about what Phase 1/2 did.\n\n"
        "===RECOMMEND_RESULT_JSON===\n"
        '{"batch_id": "b1", "tracks": [{"query": "A - B", "reason": "good fit"}]}\n'
        "===END_RECOMMEND_RESULT_JSON==="
    )
    result = _parse_stage_a_result(text)
    assert result["batch_id"] == "b1"
    assert result["tracks"][0]["query"] == "A - B"

    # A missing block fails loudly instead of silently returning an empty list.
    try:
        _parse_stage_a_result("no block here")
        assert False, "expected RuntimeError"
    except RuntimeError:
        pass

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or start the server.
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        # 127.0.0.1 only - this shells out to yt-dlp/claude and manages a local file library,
        # never expose it to the LAN.
        app.run(host="127.0.0.1", port=args.port, debug=False, threaded=True)
