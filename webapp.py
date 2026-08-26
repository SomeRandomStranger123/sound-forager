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
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from collections import defaultdict
from urllib.parse import urlsplit

from flask import Flask, Response, abort, flash, jsonify, redirect, render_template, request, url_for

import artist_catalog
import config
import dashboard
import fetch_recommendations
import fill_gaps
import find_duplicate_albums
import find_incomplete_albums
import import_exportify_playlist
import library_integrity_check
import music_age
import music_genre
import music_log
import music_quality
import navidrome_playlist
import navidrome_top
import organize_new_music
import remove_music
import set_music_root
import set_navidrome_credentials
import undo_batch
import upgrade_quality

# Set global variables - app setup
# Resolved either way this runs: straight off disk under `python webapp.py`, or unpacked into
# sys._MEIPASS when frozen into a onedir PyInstaller exe (see build_exe.py) - __file__'s own
# folder isn't reliable once frozen. Used for both MUSIC_DIR and the Flask template_folder below.
base_dir = sys._MEIPASS if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
MUSIC_DIR = base_dir  # cwd every headless `claude` call (and the Navidrome dialog re-invoke) runs from.

app = Flask(__name__, template_folder=os.path.join(base_dir, "templates"))
app.secret_key = os.urandom(24)  # Only used for one-request flash messages - fine to regenerate every start.

# Template filter: show a library file's path as "Artist / Album / file.mp3" instead of the raw
# OS path - used by job.html's integrity-fix checklist to label each flagged file.
app.jinja_env.filters["library_display_path"] = lambda p: os.path.relpath(p, config.LIBRARY_DIR).replace(os.sep, " / ")


# Block cross-origin state-changing requests - defense in depth, not full CSRF protection.
# There's no auth or CORS barrier here (loopback-only dev server), so without this check any
# page open in the same browser could POST straight to routes like /remove/execute and delete
# files. Require the Origin (or, failing that, Referer) header to name this app's own host.
@app.before_request
def _reject_cross_origin_writes():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if not source or urlsplit(source).netloc != request.host:
        abort(403)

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
HEARTBEAT_SECONDS = 20  # How long a headless run can go quiet before _run_claude prints a "still working" line.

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

# Matches the delimited block the music-age-lookup skill's prompt tells Claude to end its reply with.
_AGE_RESULT_BLOCK_RE = re.compile(
    r"===AGE_RESULT_JSON===\s*(\{.*?\})\s*===END_AGE_RESULT_JSON===", re.DOTALL
)

# Matches the delimited block the artist-credit disambiguation prompt tells Claude to end its reply with.
_ARTIST_MATCH_RESULT_BLOCK_RE = re.compile(
    r"===ARTIST_MATCH_RESULT_JSON===\s*(\{.*?\})\s*===END_ARTIST_MATCH_RESULT_JSON===", re.DOTALL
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
        except ClaudeUsageLimitError as e:
            job["log"].append(f"ERROR: Claude usage limit reached - try again after {e.reset_at or 'later'}")
            job["status"] = "error"
            job["error_kind"] = "usage_limit"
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
    # config._safe_which, not shutil.which(), so a same-named claude.exe/.cmd planted in this
    # app's own folder (or the launch cwd) can't get run instead of the real one - see config.py.
    shim_path = config._safe_which("claude")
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


# Check whether a `yt-dlp` binary is reachable on PATH. config._safe_which, not shutil.which() -
# same binary-planting reason as _resolve_claude_exe above.
def _ytdlp_available():
    # resolve_ytdlp() honors an explicit YTDLP_PATH override before falling back to the PATH scan,
    # so this agrees with whatever fetch_recommendations will actually run.
    return config.resolve_ytdlp() != "yt-dlp"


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
    # _single_line, not the raw query - a query containing a newline could otherwise forge a
    # counterfeit "===STAGE_B_RESULT_JSON===" block ahead of the real one, which now matters
    # since this block is actually parsed (_parse_stage_b_result), not just displayed as text.
    lines += [f"- {_single_line(t['query'])}" for t in tracks]
    lines += [
        '',
        'End your final message with exactly one block in this exact format (merging every block '
        "agent's own failed list), followed by a short summary (under 150 words) of what was added "
        'and what failed:',
        '',
        '===STAGE_B_RESULT_JSON===',
        '{"failed_tracks": ["Artist - Title", ...]}',
        '===END_STAGE_B_RESULT_JSON===',
    ]
    return "\n".join(lines)


# Matches the delimited block Stage B's prompt tells Claude to end its reply with.
_STAGE_B_RESULT_BLOCK_RE = re.compile(
    r"===STAGE_B_RESULT_JSON===\s*(\{.*?\})\s*===END_STAGE_B_RESULT_JSON===", re.DOTALL
)


# Pull the failed_tracks list out of Stage B's result text, if present. Tolerant of the block
# being missing OR malformed/truncated - unlike the other _parse_*_result helpers, this block is
# a nicety on top of an already-completed fetch, not the payload itself, so a bad block should
# just mean "no structured failure list," never throw away an otherwise-successful run's result.
def _parse_stage_b_result(text):
    m = _STAGE_B_RESULT_BLOCK_RE.search(text or "")
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
        failed = data.get("failed_tracks", [])
    except (ValueError, TypeError, AttributeError):
        return []
    if not isinstance(failed, list):
        return []
    # Only keep string-ish entries - a model-produced list can't be trusted to hold plain strings.
    return [str(q) for q in failed if isinstance(q, (str, int, float))]


# Print one short, human-readable line for a stream-json event, so a job's log fills in live as
# the run actually progresses instead of staying blank until a (possibly multi-subagent, multi-
# minute) run finishes completely. Deliberately shallow parsing - just enough to show "something
# is happening and here's roughly what," not a full transcript.
def _log_claude_event(event):
    etype = event.get("type")
    if etype == "assistant":
        for block in (event.get("message") or {}).get("content", []):
            # Claude's own running narration ("I'll spawn 8 subagents...") - printing this is
            # what keeps the log from going quiet during the long stretch between spawning a
            # batch of subagents and them all reporting back, which otherwise reads as hung.
            if block.get("type") == "text":
                preview = " ".join((block.get("text") or "").split())[:160]
                if preview:
                    print(f"  {preview}")
                continue
            if block.get("type") != "tool_use":
                continue
            # An assistant turn that used a tool - print which tool and a short detail about it.
            tool_input = block.get("input") or {}
            detail = tool_input.get("description") or tool_input.get("command") or tool_input.get("prompt") or ""
            print(f"  [{block.get('name', 'tool')}] {str(detail)[:100]}".rstrip())
    # A turn-summary event - print its short human-readable status line, if it has one.
    elif etype == "system" and event.get("subtype") == "post_turn_summary":
        detail = event.get("status_detail")
        if detail:
            print(f"  -> {detail}")


# Raised by _run_claude specifically when the final result text matches Claude Code's own
# "hit your usage limit" message, so callers (and the job runner) can tell that apart from any
# other failure and offer a retry instead of just showing a dead-end error.
class ClaudeUsageLimitError(RuntimeError):
    def __init__(self, message, reset_at):
        super().__init__(message)
        self.reset_at = reset_at  # Parsed reset timestamp string, or None if it didn't parse.


# Matches the specific message Claude Code emits in the final result event when a usage limit is
# hit: "Claude AI usage limit reached|<reset_timestamp>".
_USAGE_LIMIT_RE = re.compile(r"Claude AI usage limit reached\|(\d+)")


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
    last_activity = time.monotonic()  # last time a real event (or heartbeat) was printed.
    while True:
        # Check the deadline before every read - kill and fail loudly if time's up.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            proc.kill()
            raise RuntimeError(f"claude CLI timed out after {timeout}s")
        try:
            raw_line = line_queue.get(timeout=min(remaining, 1.0))
        except queue.Empty:
            # No new output yet - a spawned subagent can easily think for 30-60s with nothing
            # streaming from it at all (only the top-level session's own events show up here),
            # so print a periodic reassurance instead of leaving the log looking hung.
            if time.monotonic() - last_activity >= HEARTBEAT_SECONDS:
                print("  ...still working (a subagent is still thinking - this is normal, not stuck)...")
                last_activity = time.monotonic()
            continue  # loop back around so the deadline check above still fires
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
        last_activity = time.monotonic()
        _log_claude_event(event)
        if event.get("type") == "result":
            final_result = event

    proc.wait(timeout=10)  # stdout already closed at this point - just reap the exit code

    # Fail loudly if the run never produced a result at all, or explicitly reported an error.
    if final_result is None:
        raise RuntimeError(f"claude CLI exited {proc.returncode} with no result - see the log above")
    # Check for a usage-limit hit specifically, so callers can offer a retry instead of just
    # showing a dead-end error. Gated on is_error - the same literal message could otherwise show
    # up quoted inside a SUCCESSFUL run's own summary text (e.g. Phase 3 relaying a subagent's
    # failure report), which would wrongly discard a completed fetch as if the whole run failed.
    if final_result.get("is_error"):
        usage_match = _USAGE_LIMIT_RE.search(str(final_result.get("result") or ""))
        if usage_match:
            reset_at = None
            try:
                reset_at = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(int(usage_match.group(1))))
            except (ValueError, OSError, OverflowError):
                pass  # unparseable/out-of-range timestamp - reset_at stays None, caller falls back to "later"
            raise ClaudeUsageLimitError("Claude AI usage limit reached", reset_at)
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


# Collapse a free-text form field to one line and cap its length, before it gets appended into
# a line-structured prompt sent to the headless `claude` CLI. Without this, an embedded newline
# in e.g. "genre_focus"/"avoid" could forge extra instruction lines - including a counterfeit
# "===PLAYLIST_RESULT_JSON===" block - ahead of the real one _parse_playlist_result expects.
def _single_line(text, max_len=300):
    return re.sub(r"\s+", " ", text).strip()[:max_len]


# Build the Phase 1-2 prompt for the headless "playlist" call - gathers the owned-library
# context and proposes a similarity-based tracklist, but stops short of actually creating
# anything in Navidrome (that's a separate, mechanical step once the user approves the list).
# `options` is the small dict of AI-similarity-mode form knobs playlist_page's POST branch builds
# (target_count/genre_focus/from_year/to_year/avoid/allow_repeat_artists) - these are judgment
# calls for the model, not a hard pre-filter, so they're appended as plain instruction lines
# rather than fed into any query/search step.
def _build_playlist_stage_a_prompt(seed_tracks, options):
    lines = [
        'Follow the music-playlist skill for this project '
        '(see .claude\\skills\\music-playlist\\SKILL.md), running Phase 1 and Phase 2 only '
        '(gather owned-library context, then propose a similarity-based tracklist drawn only '
        'from what\'s already owned).',
        '',
        'These are the seed tracks the playlist should feel similar to:',
    ]
    lines += [f"- {t}" for t in seed_tracks]
    lines += ['', 'Additional guidance for this playlist (use your judgment, these are not hard filters):']
    lines.append(f"- Aim for about {options['target_count']} tracks.")
    if options['genre_focus']:
        lines.append(f"- Favor a \"{options['genre_focus']}\" genre feel.")
    if options['from_year'] or options['to_year']:
        lines.append(
            f"- Prefer tracks released between {options['from_year'] or 'any'} and {options['to_year'] or 'any'}."
        )
    if options['avoid']:
        lines.append(f"- Avoid: {options['avoid']}")
    if not options['allow_repeat_artists']:
        lines.append('- Avoid picking multiple tracks from the same artist unless the seeds strongly justify it.')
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


# Build the prompt for the headless "AI age lookup" call - see the music-age-lookup skill
# for the actual fan-out/merge instructions this just points at. `missing` is a list of
# (artist, album_or_None) pairs from music_age.missing_entries - album_or_None is None for
# an artist-level item, an album name for an album-level one. `batch_id` is only used for the
# exact-cost agent log (see log_agent_costs.py) - it has nothing to do with a fetch/undo batch.
def _build_age_lookup_prompt(batch_id, missing):
    lines = [
        'Follow the music-age-lookup skill for this project '
        '(see .claude\\skills\\music-age-lookup\\SKILL.md). '
        f'Use batch id "{batch_id}" (already minted) for the agent-usage logging call it describes.',
        '',
        'Look up a year for every one of these items (an artist debut year, or an album '
        'release year when an album is given):',
        '',
    ]
    lines += [f"- {artist} - {album}" if album else f"- {artist} (artist)" for artist, album in missing]
    return "\n".join(lines)


# Pull the AGE_RESULT_JSON block out of the AI age-lookup call's result text.
def _parse_age_lookup_result(text):
    m = _AGE_RESULT_BLOCK_RE.search(text or "")
    if not m:
        raise RuntimeError("Couldn't find an AGE_RESULT_JSON block in Claude's output.")
    data = json.loads(m.group(1))
    if "artists" not in data or "albums" not in data:
        raise RuntimeError("AGE_RESULT_JSON block was missing 'artists' or 'albums'.")
    return data


# Job body for the AI age-lookup route - calls Claude headlessly to recall debut/release
# years for whatever's still missing from music_age.py's cache, then records whatever came
# back (tagged source="ai" by record_ai_results, which never overwrites a verified entry).
def _run_age_lookup_ai(missing):
    if not missing:
        print("Nothing missing - every artist/album already has a cached year.")
        return {"written": 0}
    batch_id = music_log.new_batch_id()
    print(f"Batch: {batch_id}")
    print(f"Asking claude headlessly for {len(missing)} missing year(s) (answered from its own "
          f"knowledge, no MusicBrainz/iTunes calls - this is the fast, unverified path)...")
    text = _run_claude(_build_age_lookup_prompt(batch_id, missing), timeout=900)
    print(text)
    result = _parse_age_lookup_result(text)
    album_years = [(a["artist"], a["album"], a["year"]) for a in result["albums"]]
    written = music_age.record_ai_results(result["artists"], album_years)
    print(f"\nRecorded {written} new AI-estimated year(s) (existing verified entries were never "
          f"overwritten).")
    return {"written": written}


# Job body for playlist Stage A - calls Claude headlessly to propose a tracklist from the
# owned library, similar to the given seed tracks.
def _run_playlist_stage_a(seed_tracks, options):
    print("Calling claude headlessly to pick similar owned tracks (this can take a minute or two)...")
    text = _run_claude(_build_playlist_stage_a_prompt(seed_tracks, options), timeout=600)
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
    failed_tracks = _parse_stage_b_result(text)
    return {"batch_id": batch_id, "summary": text, "failed_tracks": failed_tracks}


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


# Build the prompt for the headless "artist-credit disambiguation" call. Some catalog entries
# come back credited under a name that's only a FUZZY match to the artist being scanned (see
# artist_catalog.ARTIST_MATCH_THRESHOLD) - could be a real collaboration credit, an alternate or
# mistagged spelling for this same artist, or a totally different, unrelated artist who just
# happens to have a near-identical name (this bit us for real: scanning "Waterparks" also pulled
# in a Russian artist called "WaterPark", whose name scores 0.947 similarity - too close to a
# real alternate credit to separate with a stricter number). A fuzzy ratio can't tell those two
# cases apart, so this hands the judgment to Claude's own knowledge of the artist's discography.
def _build_artist_match_prompt(artist_name, ambiguous):
    lines = [
        f'For the music artist "{artist_name}", judge whether each of the following iTunes '
        'catalog entries is genuinely a release by that same artist - using your own knowledge '
        'of their discography (studio albums, EPs, singles, remixes, and collaborations) - versus '
        'a different, unrelated artist who just happens to have a similar or homonymous name. '
        'An entry credited under an alternate spelling, a featured-artist/collab credit, or a '
        'mistagged variant should still count as a match if you recognize the album/single as '
        'actually theirs.',
        '',
        'Entries to judge (each with its iTunes collection id, the raw artist credit on file, and '
        'the album/single name):',
        '',
    ]
    lines += [f"- id {c['collection_id']}: credited as \"{c['credited_as']}\" - \"{c['album']}\"" for c in ambiguous]
    lines += [
        '',
        'Respond with exactly one block in this exact format, and nothing else after it:',
        '',
        '===ARTIST_MATCH_RESULT_JSON===',
        '{"matches": [{"collection_id": 123, "match": true}]}',
        '===END_ARTIST_MATCH_RESULT_JSON===',
    ]
    return "\n".join(lines)


# Pull the ARTIST_MATCH_RESULT_JSON block out of the artist-match AI judge call's result text.
def _parse_artist_match_result(text):
    m = _ARTIST_MATCH_RESULT_BLOCK_RE.search(text or "")
    if not m:
        raise RuntimeError("Couldn't find an ARTIST_MATCH_RESULT_JSON block in Claude's output.")
    data = json.loads(m.group(1))
    if "matches" not in data:
        raise RuntimeError("ARTIST_MATCH_RESULT_JSON block had no 'matches' field.")
    return data


# Ask claude headlessly to judge which of the given ambiguous-artist-credit catalog entries are
# genuinely by `artist_name` (see _build_artist_match_prompt for why a similarity threshold alone
# can't do this reliably). Returns {collection_id: bool}. Fails CLOSED on any problem (a malformed
# reply, a timeout, an unparseable block) - every ambiguous entry defaults to "not a match", since
# letting a genuine homonym artist's tracks slip into a fetch (writing the wrong artist's files
# into the library) is worse than a real alternate credit being excluded and needing a re-scan.
def _judge_ambiguous_artist_credits(artist_name, ambiguous):
    print(f"Asking claude to judge {len(ambiguous)} ambiguous artist credit(s) - could be a real "
          f"collab/alternate spelling, or a different, similarly-named artist...")
    try:
        text = _run_claude(_build_artist_match_prompt(artist_name, ambiguous), timeout=300)
        result = _parse_artist_match_result(text)
    except Exception as e:
        print(f"AI disambiguation failed ({e}) - excluding all {len(ambiguous)} ambiguous credit(s) to be safe.")
        return {c["collection_id"]: False for c in ambiguous}
    verdicts = {m.get("collection_id"): bool(m.get("match")) for m in result.get("matches", [])}
    kept = sum(1 for c in ambiguous if verdicts.get(c["collection_id"]))
    print(f"AI judged {kept}/{len(ambiguous)} ambiguous credit(s) as genuine.")
    # Anything claude's reply didn't cover also fails closed, same as a malformed reply would.
    return {c["collection_id"]: verdicts.get(c["collection_id"], False) for c in ambiguous}


# Job body for an artist scan - pulls the artist's full discography via artist_catalog.py,
# then compares each catalog album against the local library (fuzzy folder match, same
# threshold find_incomplete_albums.find_album_match uses) to work out what's missing.
# Every result row carries the artist name too (not just the album), since /artist/fetch
# needs it to build "Artist - Title" queries per selected album.
# `artist_id` is set once the user has already been disambiguated to one exact iTunes artist
# (see resolve_artist()/artist_scan route below) - an ID-scoped lookup structurally cannot
# return a different, same-named artist's albums, so the AI ambiguous-credit judgment step
# below only applies to the legacy no-ID name-search fallback path.
def _run_artist_scan(artist_name, artist_id=None):
    if artist_id is not None:
        catalog = artist_catalog.get_discography_by_id(artist_id)
    else:
        catalog = artist_catalog.get_discography(artist_name)
    if not catalog:
        print(f"No confident iTunes match found for {artist_name!r}.")
        return []

    if artist_id is None:
        # Some catalog entries are only a fuzzy (not exact-token) match on artist credit - could be
        # a real collab/alternate spelling, or a coincidentally similar but genuinely different
        # artist (see _build_artist_match_prompt above for why this needs an AI second opinion
        # instead of a tighter threshold). Ambiguous entries default to excluded if claude isn't
        # available - see _judge_ambiguous_artist_credits's fail-closed note.
        ambiguous = [c for c in catalog if not artist_catalog.is_exact_credit(artist_name, c["credited_as"])]
        if ambiguous:
            if _claude_available():
                verdicts = _judge_ambiguous_artist_credits(artist_name, ambiguous)
            else:
                print(f"claude CLI not found - excluding {len(ambiguous)} ambiguous artist credit(s) "
                      f"without an AI second opinion (rerun once it's installed to have them reviewed).")
                verdicts = {c["collection_id"]: False for c in ambiguous}
            rejected_ids = {cid for cid, ok in verdicts.items() if not ok}
            catalog = [c for c in catalog if c["collection_id"] not in rejected_ids]

    # Find the artist's own library folder, case-insensitively - the on-disk folder name
    # doesn't always match the catalog's canonical spelling/casing (e.g. "MGK" vs "mgk").
    local_artist = next(
        (a for a in _list_library_artists() if a["artist"].lower() == artist_name.lower()), None
    )

    results = []
    for entry in catalog:
        album_name = entry["album"]
        year = entry["year"]

        # Find the best-matching local album folder for this catalog entry, if the artist
        # is owned at all - same fuzzy-match threshold find_album_match() uses.
        local_album = None
        if local_artist and local_artist["albums"]:
            local_album = max(
                local_artist["albums"], key=lambda a: find_incomplete_albums.similarity(a, album_name)
            )
            if find_incomplete_albums.similarity(local_album, album_name) < 0.5:
                local_album = None  # best candidate still wasn't a confident enough match

        if local_album:
            # Owned (at least partially) - compare local tags against the official tracklist.
            album_path = os.path.join(config.LIBRARY_DIR, local_artist["artist"], local_album)
            have = find_incomplete_albums.local_titles(album_path)
            official = find_incomplete_albums.official_track_titles(entry["collection_id"])
            missing = [t for t in official if not any(find_incomplete_albums.similarity(t, h) >= 0.6 for h in have)]
        else:
            # No local folder at all for this album - every official track is missing.
            missing = find_incomplete_albums.official_track_titles(entry["collection_id"])
        owned = local_album is not None and not missing

        print(f"{album_name} ({year or '????'}) - {'owned' if owned else f'{len(missing)} track(s) missing'}")
        results.append({
            "artist": artist_name, "album": album_name, "year": year, "owned": owned, "missing": missing,
            "kind": entry["kind"],  # "single" / "ep" / "album" - lets job.html group the checklist into sections.
        })
    return results


# ---- Routes -----------------------------------------------------------

# Home page's "Library health" card data - whether library_integrity_check.py's/
# find_duplicate_albums.py's scans have ever been run, and (if so) how many distinct artists are
# currently flagged by either one. Reuses the same cache-only artist_has_issue()/
# artist_has_duplicate() accessors library_page already calls per-artist, rather than parsing
# either cache's JSON here - os.path.exists() on the cache path is the only way to tell "never
# scanned" apart from "scanned, found nothing" (both accessors read as False either way). Returns
# None when NEITHER scan has ever run, so home.html can skip the card entirely instead of showing
# an empty/irrelevant one.
def _library_health_summary():
    integrity_scanned = os.path.exists(config.INTEGRITY_CACHE_PATH)
    duplicate_scanned = os.path.exists(config.DUPLICATE_CACHE_PATH)
    if not integrity_scanned and not duplicate_scanned:
        return None
    flagged = sum(
        1 for entry in _list_library_artists()
        if (integrity_scanned and library_integrity_check.artist_has_issue(entry["artist"]))
        or (duplicate_scanned and find_duplicate_albums.artist_has_duplicate(entry["artist"]))
    )
    return {"integrity_scanned": integrity_scanned, "duplicate_scanned": duplicate_scanned, "flagged_count": flagged}


# Home page - library size and recent activity up top (what a household user actually wants at a
# glance), batch/token/cost totals demoted further down. All local disk/log reads, same as before.
@app.route("/")
def home():
    # Read both logs fresh off disk, same as dashboard.py does.
    track_rows = music_log.read_rows()
    agent_rows = music_log.read_agent_rows()
    batches = dashboard.build_batch_summary(track_rows, agent_rows)
    # Roll up total tokens/cost across every logged agent call.
    total_tokens = sum(int(r["tokens"] or 0) for r in agent_rows)
    total_cost = sum(float(r["estimated_cost_usd"] or 0) for r in agent_rows if r["estimated_cost_usd"])
    # batches is already sorted newest-first (see build_batch_summary) - peek at the first entry for "last added".
    last_batch = next(iter(batches.values()), None)
    # Same on-disk walk the /dashboard page uses for its own Library size / Biggest artist tiles.
    artist_totals, total_storage_bytes, artist_count, _album_count, track_count = dashboard.compute_storage_report()
    biggest_artist = next(iter(artist_totals), None)
    stats = {
        "artists": artist_count,                                       # Library size right now, straight off disk.
        "total_songs": f"{track_count:,}",                             # Total mp3s on disk right now.
        "library_size": dashboard._human_size(total_storage_bytes),    # Human-readable total on-disk size.
        "biggest_artist": biggest_artist or "—",
        "biggest_artist_size": dashboard._human_size(artist_totals[biggest_artist]) if biggest_artist else "",
        "batches": len(batches),                                      # Total batches ever logged.
        "added": sum(b["added"] for b in batches.values()),           # Tracks successfully added.
        "duplicate": sum(b["duplicate"] for b in batches.values()),   # Tracks already owned.
        "failed": sum(b["failed"] for b in batches.values()),         # Tracks that failed to fetch.
        "tokens": f"{total_tokens:,}",                                 # Formatted for display.
        "cost": f"${total_cost:.4f}",                                  # Formatted for display.
        "last_added_when": last_batch["timestamp"].split("T")[0] if last_batch else None,  # Just the date part.
        "last_added_count": last_batch["added"] if last_batch else 0,
    }
    # Most recently added tracks, newest first - the track log is append-only oldest-first on disk.
    recent_tracks = [r for r in reversed(track_rows) if r["stage"] == "organize" and r["status"] == "added"][:5]
    return render_template(
        "home.html", active="home", stats=stats, library_dir=config.LIBRARY_DIR, recent_tracks=recent_tracks,
        library_health=_library_health_summary(),
    )


# Walks the library folder structure into plain artist/album-name data, same underlying
# LIBRARY_DIR/SINGLES_ALBUM source library_summary.py uses. Shared by library_page (which
# decorates this with cached age data) and the two age-related routes below, so all three
# agree on exactly what's "in the library" right now.
def _list_library_artists():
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
    return artists


# Decorates one _list_library_artists() entry with whatever debut/release years are already in
# music_age.py's persistent cache, plus which source produced each one ("api" = MusicBrainz/iTunes,
# "ai" = a Claude subagent's recollection - see the refresh routes below) so a template can flag an
# AI-sourced year as an unverified estimate. Cache-only lookups for years - a normal page load must
# stay fast, so nothing here ever calls MusicBrainz/iTunes/claude live; anything not yet cached
# renders as unknown. Genre is different: it already lives on the track files themselves (see
# music_genre.py's docstring), so that one IS read live here - a local disk read per artist, no
# network. Quality (bitrate) is cache-only too, same contract as the year lookups (music_quality.py).
# Shared by library_page (the full listing) and library_artist_page (one artist's drill-down) so
# both agree on exactly what each field means.
#
# has_integrity_issue/has_duplicate are cache-only too, same contract as quality/years above - they
# only ever reflect the last time someone actually ran "Check Integrity"/"Find Duplicates" (see
# library_integrity_check.py/find_duplicate_albums.py's own result caches), never a live re-scan.
def _library_artist_row(entry):
    artist = entry["artist"]
    debut_year = music_age.cached_artist_debut_year(artist)
    artist_path = os.path.join(config.LIBRARY_DIR, artist)
    albums = [
        {
            "name": album,
            "year": music_age.cached_album_release_year(artist, album),
            "source": music_age.cached_album_release_source(artist, album),
            "low_quality": music_quality.album_is_low_quality(os.path.join(artist_path, album)),
            "has_integrity_issue": library_integrity_check.album_has_issue(artist, album),
            "has_duplicate": find_duplicate_albums.album_has_duplicate(artist, album),
        }
        for album in entry["albums"]
    ]
    return {
        "artist": artist,
        "albums": albums,
        "debut_year": debut_year,
        "debut_source": music_age.cached_artist_debut_source(artist),
        "age": music_age.year_to_age(debut_year),
        "genre": music_genre.read_artist_genre(artist_path),
        "low_quality": music_quality.artist_is_low_quality(artist_path),
        "has_integrity_issue": library_integrity_check.artist_has_issue(artist),
        "has_duplicate": find_duplicate_albums.artist_has_duplicate(artist),
    }


# Library page - same artist/album walk as _list_library_artists, decorated via _library_artist_row.
#
# `?genre=` and `?decade=` optionally pre-filter server-side (in addition to the existing
# client-side JS filter/genre-select in library.html) - useful for a direct/bookmarked link, e.g.
# from the decade-browse row this route also builds. Genre matches case-insensitively against
# what's shown ("Unknown" included); decade matches if ANY of an artist's cached album years, or
# their own cached debut year, falls in that decade (via music_age.decade_for_year).
@app.route("/library")
def library_page():
    genre_filter = request.args.get("genre", "").strip().lower()
    decade_param = request.args.get("decade", "").strip()
    # int() itself is the real validity check here (it rejects everything isdigit()/lstrip("-")
    # would've let through by mistake, e.g. "--5" or a non-ASCII digit) - anything that doesn't
    # parse just means "no decade filter" instead of a bare 500.
    try:
        decade_filter = int(decade_param) if decade_param else None
    except ValueError:
        decade_filter = None

    # `?before=` folds in what the old standalone Old Artists page did - same int-parsing-with-
    # fallback pattern as decade above, so a missing/invalid value just means "no filter".
    before_param = request.args.get("before", "").strip()
    try:
        before_filter = int(before_param) if before_param else None
    except ValueError:
        before_filter = None

    # `?issues=1` is what the Home page's Library health card links to - any non-empty value
    # other than "0" turns the filter on, so garbage input (e.g. "?issues=banana") just behaves
    # like "1" instead of 500ing; same "never crash on a bad query string" contract as above.
    issues_filter = request.args.get("issues", "").strip() not in ("", "0")

    artists = []
    genres = set()
    decades = set()  # Every decade any owned artist/album has a cached year in - feeds the browse row.
    for entry in _list_library_artists():
        row = _library_artist_row(entry)
        genre = row["genre"]
        genres.add(genre or "Unknown")

        # Every decade this artist touches, from their debut year and every cached album year.
        entry_decades = {music_age.decade_for_year(a["year"]) for a in row["albums"] if a["year"] is not None}
        if row["debut_year"] is not None:
            entry_decades.add(music_age.decade_for_year(row["debut_year"]))
        decades |= entry_decades

        if genre_filter and (genre or "Unknown").lower() != genre_filter:
            continue
        if decade_filter is not None and decade_filter not in entry_decades:
            continue
        if before_filter is not None and (row["debut_year"] is None or row["debut_year"] >= before_filter):
            continue
        if issues_filter and not (row["has_integrity_issue"] or row["has_duplicate"]):
            continue

        artists.append(row)
    # None-valued decades (an artist/album with no cached year at all) never enter `decades` -
    # only real years do, via decade_for_year's own None-in/None-out contract - so this is safe
    # to sort directly without filtering None back out again.
    return render_template(
        "library.html", active="library", artists=artists, genres=sorted(genres), decades=sorted(decades),
        selected_genre=genre_filter, selected_decade=decade_filter, selected_before=before_param,
        quality_threshold_kbps=music_quality.LOW_QUALITY_KBPS, sep=_REMOVE_SEP,
    )


# One artist's drill-down page - folds the old standalone Remove tab's per-artist tree into
# Library, since "browse the library" and "delete from it" are the same mental task and having
# them on two separate tabs was exactly the tab-overwhelm this route exists to cut down on.
# Shows the same debut-year/genre/per-album-year/quality metadata library_page's row already
# has (via _library_artist_row, reused as-is) plus the same album(/Singles)->track checkbox tree
# remove_page builds (via remove_music.list_tracks(), same per-track ID3-title read remove_page
# already pays for, just scoped to one artist instead of the whole library). The tree posts to
# the same generic /remove/confirm -> /remove/execute flow remove.html already uses - see the
# `return_artist` hidden field below for how execute knows to send the user back here afterward.
@app.route("/library/artist/<artist>")
def library_artist_page(artist):
    match = next((e for e in _list_library_artists() if e["artist"] == artist), None)
    if not match:
        flash(f'"{artist}" isn\'t in the library.')
        return redirect(url_for("library_page"))

    row = _library_artist_row(match)
    # Merge each album's Library metadata (year/source/low_quality, already in row["albums"])
    # with its track list (remove_page's job) - both walks share the exact same album order
    # (straight off match["albums"]), so a plain zip-by-index would work too, but keying off
    # album["name"] here is one line longer and self-documenting about which album is which.
    albums = [
        {**album, "tracks": remove_music.list_tracks(artist, album["name"])}
        for album in row["albums"]
    ]
    singles = remove_music.list_tracks(artist, organize_new_music.SINGLES_ALBUM)
    return render_template(
        "library_artist.html", active="library", artist=row, albums=albums, singles=singles,
        sep=_REMOVE_SEP, quality_threshold_kbps=music_quality.LOW_QUALITY_KBPS,
        undo_batch=_validated_undo_batch(),
    )


# Whether `path`, once resolved through any symlinks/junctions, is still actually inside
# LIBRARY_DIR - shared by every route that turns an already-name-sanitized artist/album back
# into a real filesystem path, so a junction under the library root pointing outside it can't
# be used to read/write files elsewhere. Only call this on input that's already been rejected
# for '/'/'\\'/':'/'.'/'..' segments - realpath() itself is I/O (and, on Windows, a "\\host\share"
# segment makes it a real SMB connection attempt), so it must never run on raw unsanitized input.
def _path_within_library(path):
    try:
        real_path = os.path.realpath(path)
        real_root = os.path.realpath(config.LIBRARY_DIR)
        return os.path.commonpath([real_path, real_root]) == real_root
    except (OSError, ValueError):
        return False  # different drive/UNC root, or realpath itself failed - definitely not inside


# The `?undo_batch=` query param a post-delete redirect carries (see remove_execute) so
# library_artist.html/remove.html can show a delete-flavored "Undo" banner - validated here
# against the log instead of trusted as-is, since it's otherwise reachable un-checked via
# browser Back/bookmark/refresh or a hand-crafted URL naming a totally different (e.g.
# "added") batch, which would show a misleading banner that reverts the wrong thing if clicked.
def _validated_undo_batch():
    batch_id = request.args.get("undo_batch")
    return batch_id if batch_id and undo_batch.is_removed_batch(batch_id) else None


# In-process cache for the Library page's grid view cover art, keyed by (artist, album) ->
# (mime, data) tuple. Only successful lookups are cached - a miss (no folder, no mp3, no APIC
# frame yet) stays uncached so a later /library/fix-integrity repair shows up on the very next
# request instead of being stuck behind a stale "no art" entry until the process restarts.
_COVER_CACHE = {}

# Only these embedded mime types are ever served back out - an APIC frame's mime string comes
# straight from the mp3's own tags (organize_new_music.get_cover does no validation), so a
# malicious file could otherwise get e.g. "text/html" reflected as this route's Content-Type.
_ALLOWED_COVER_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


# Serves one album's embedded cover art (first .mp3 found, sorted) for the Library page's grid
# view. artist/album arrive as raw URL segments, so path separators and "."/".." segments are
# rejected outright before any filesystem call - os.path.realpath() itself is I/O (and, on
# Windows, a "\\host\share" segment makes it a real SMB connection attempt, credentials and
# all), so it must never run on unsanitized input. What's left after that reject is re-checked
# with the same realpath+commonpath containment idiom as sandbox_bootstrap.py/
# generate_sandbox_seed.py as a second layer. Every rejection path 404s the same way so a
# traversal attempt can't distinguish it from a genuinely missing artist/album.
@app.route("/library/album-cover/<artist>/<album>")
def library_album_cover(artist, album):
    # Reject anything that could turn the join below into an absolute path, a UNC path, or a
    # traversal - a bare filename segment never legitimately needs '/', '\', ':', or to be
    # exactly '.'/'..'.
    if any(c in seg for seg in (artist, album) for c in "/\\:") or artist in (".", "..") or album in (".", ".."):
        abort(404)

    album_path = os.path.join(config.LIBRARY_DIR, artist, album)
    if not _path_within_library(album_path):
        abort(404)

    cache_key = (artist, album)
    if cache_key not in _COVER_CACHE:
        cover = None
        if os.path.isdir(album_path):
            # First .mp3 in the folder, sorted for determinism (same convention as
            # music_genre.py's _first_track_path).
            tracks = sorted(f for f in os.listdir(album_path) if f.lower().endswith(".mp3"))
            if tracks:
                try:
                    cover = organize_new_music.get_cover(os.path.join(album_path, tracks[0]))
                except Exception:
                    cover = None  # corrupt/unreadable ID3 data - treat exactly like "no cover"
        if cover is not None:
            _COVER_CACHE[cache_key] = cover
    else:
        cover = _COVER_CACHE[cache_key]

    if cover is None:
        abort(404)
    mime, data = cover
    if mime not in _ALLOWED_COVER_MIMES:
        abort(404)  # unrecognized/spoofed mime in the tag - never reflect it back as a header
    return Response(data, mimetype=mime, headers={
        "Cache-Control": "max-age=86400",
        "X-Content-Type-Options": "nosniff",
    })


# Kick off a background job that walks the whole library and populates music_age.py's
# persistent cache via MusicBrainz for whatever artist debut year isn't already known - can
# take minutes purely from the rate-limit sleeps, so this always runs as a job, never inline.
# The "upgrade_ai" form field ("grab it all") also re-looks-up any entry that's currently an AI
# guess, replacing it with a verified MusicBrainz answer - a genuinely-verified entry is still
# never touched either way.
@app.route("/library/refresh-ages/musicbrainz", methods=["POST"])
def library_refresh_ages_musicbrainz():
    upgrade_ai = bool(request.form.get("upgrade_ai"))
    artist_albums = [(e["artist"], e["albums"]) for e in _list_library_artists()]
    what = "debut years (incl. upgrading AI guesses)" if upgrade_ai else "debut years"
    job_id = start_job(
        "library_refresh_ages", f"Looking up {what} for {len(artist_albums)} artist(s) via MusicBrainz",
        lambda: music_age.populate_cache(artist_albums, kinds=("artists",), upgrade_ai=upgrade_ai),
        return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Same as library_refresh_ages_musicbrainz, but for album release years via iTunes instead.
# Split into its own route/button (rather than one combined refresh) so a large library's
# far-more-numerous album lookups can be run independently of the artist ones.
@app.route("/library/refresh-ages/itunes", methods=["POST"])
def library_refresh_ages_itunes():
    upgrade_ai = bool(request.form.get("upgrade_ai"))
    artist_albums = [(e["artist"], e["albums"]) for e in _list_library_artists()]
    album_count = sum(len(albums) for _artist, albums in artist_albums)
    what = "release years (incl. upgrading AI guesses)" if upgrade_ai else "release years"
    job_id = start_job(
        "library_refresh_ages", f"Looking up {what} for {album_count} album(s) via iTunes",
        lambda: music_age.populate_cache(artist_albums, kinds=("albums",), upgrade_ai=upgrade_ai),
        return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Remove one artist's cached debut year, whatever produced it (MusicBrainz or an AI guess),
# turning it back into a genuine gap - for when a cached answer looks wrong and you want the
# next refresh (possibly via a different source than the one that wrote it) to redo it. Cheap
# in-process dict removal, no rate limit involved, so this runs inline rather than as a job.
@app.route("/library/clear-age/artist", methods=["POST"])
def library_clear_artist_age():
    artist = request.form.get("artist", "").strip()
    if artist:
        music_age.clear_artist_entry(artist)
    return redirect(url_for("library_page"))


# Same idea as library_clear_artist_age, for one album's cached release year.
@app.route("/library/clear-age/album", methods=["POST"])
def library_clear_album_age():
    artist = request.form.get("artist", "").strip()
    album = request.form.get("album", "").strip()
    if artist and album:
        music_age.clear_album_entry(artist, album)
    return redirect(url_for("library_page"))


# Third path: instead of querying MusicBrainz/iTunes (rate-limited to ~1 request every 1-3
# seconds), have Claude subagents answer from their own training knowledge - see the
# music-age-lookup skill for the actual fan-out. Much faster since there's no shared rate
# limit to wait on, but every year it produces is a recollection, not a verified lookup
# (see music_age.record_ai_results - it's tagged source="ai" and the Library page marks it
# accordingly). Only asks about genuine gaps (music_age.missing_entries), same as the other
# two buttons, and never overwrites an existing "api" answer.
@app.route("/library/refresh-ages/ai", methods=["POST"])
def library_refresh_ages_ai():
    artist_albums = [(e["artist"], e["albums"]) for e in _list_library_artists()]
    missing = music_age.missing_entries(artist_albums)
    job_id = start_job(
        "library_refresh_ages", f"Asking Claude for {len(missing)} missing year(s)",
        lambda: _run_age_lookup_ai(missing), return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Kick off a background job that fills in missing genre tags via iTunes (see music_genre.py) -
# only for artists whose representative track has no genre at all yet; writes straight onto
# the track files, additive-only, so this always runs as a job (rate-limit sleeps), never
# inline in a page request.
@app.route("/library/refresh-genres", methods=["POST"])
def library_refresh_genres():
    artist_paths = [(e["artist"], os.path.join(config.LIBRARY_DIR, e["artist"])) for e in _list_library_artists()]
    job_id = start_job(
        "library_refresh_genres", f"Looking up genres for {len(artist_paths)} artist(s) via iTunes",
        lambda: music_genre.backfill_missing_genres(artist_paths), return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Kick off a background job that reads the real bitrate off every track not already in
# music_quality.py's cache (see that module's docstring) - purely local disk reads, no network,
# but a full pass opens every mp3 in the library, so this still runs as a job rather than inline.
@app.route("/library/refresh-quality", methods=["POST"])
def library_refresh_quality():
    track_paths = [
        p for e in _list_library_artists()
        for p in music_quality.all_track_paths(os.path.join(config.LIBRARY_DIR, e["artist"]))
    ]
    job_id = start_job(
        "library_refresh_quality", f"Checking bitrate for {len(track_paths)} track(s)",
        lambda: music_quality.refresh_bitrates(track_paths), return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Kick off a background job that walks the whole library checking for damaged files already on
# disk (zero-byte/corrupt, missing cover art, malformed/missing tags) - read-only, same as the
# age-refresh jobs above, so this always runs as a job rather than blocking the request. job.html's
# library_integrity_check branch renders whatever's fixable as a checklist feeding library_fix_integrity.
@app.route("/library/check-integrity", methods=["POST"])
def library_check_integrity():
    # Scan, then persist the results to library_integrity_check's own on-disk cache so the Library
    # page can show a badge on every affected artist/album without re-scanning - see that module's
    # record_scan_results docstring. This is a full, unfiltered scan (no --artist), so the persisted
    # results are safe to treat as "the whole library's current state", not a partial view.
    def _scan_and_record():
        issues = library_integrity_check.scan()
        library_integrity_check.record_scan_results(issues)
        return issues

    job_id = start_job(
        "library_integrity_check", "Checking library for damaged files",
        _scan_and_record, return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Repair whatever the user checked off on a completed integrity scan's results - same
# checked-indices-back-into-the-scan-job convention gaps_fill/artist_fetch use. Only the
# additive-only fixes library_integrity_check.repair_file() knows how to make (missing cover
# art, blank tags) actually change anything; everything else is reported-only.
@app.route("/library/fix-integrity", methods=["POST"])
def library_fix_integrity():
    # Look up the scan job the checkboxes refer back to.
    scan_job = JOBS.get(request.form.get("scan_job_id", ""))
    if not scan_job or scan_job["kind"] != "library_integrity_check":
        abort(404)
    # Resolve the checked checkbox indices back to their (path, [problems]) tuples.
    selected_idx = {int(i) for i in request.form.getlist("idx") if i.isdigit()}
    selected = [item for i, item in enumerate(scan_job["result"] or []) if i in selected_idx]
    if not selected:
        flash("Nothing selected.")
        return redirect(url_for("library_page"))

    job_id = start_job(
        "library_repair", f"Fixing {len(selected)} flagged file(s)",
        lambda: library_integrity_check.repair(selected), return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Checklist page for re-fetching already-flagged low-quality tracks via yt-dlp - only useful once
# yt-dlp cookies are configured (see settings_page's own cookies_ok), since without them yt-dlp
# falls back to the same lower-bitrate android client that (likely) produced the low-quality file
# in the first place, so a re-fetch would just waste time. Read-only: nothing changes until the
# checklist below is submitted to library_upgrade_quality_run.
@app.route("/library/upgrade-quality")
def upgrade_quality_page():
    cookies_ok = config.ytdlp_cookies_ok()  # verifies a static file actually exists, not just that a path was set
    tracks = upgrade_quality.list_low_quality_tracks()
    # Group into one block per album so the page can offer album-level select/unmark, instead of
    # making the user tick every track of an album one at a time. Keyed on (artist, album) rather
    # than relying on list order, so a non-contiguous listing still collapses into one block per
    # album. The form still submits plain per-track "path" values, so upgrade_quality_run needs
    # no knowledge of this grouping at all.
    groups = {}
    for t in tracks:
        groups.setdefault((t["artist"], t["album"]), []).append(t)
    albums = [{"artist": a, "album": alb, "tracks": ts} for (a, alb), ts in groups.items()]
    return render_template("upgrade_quality.html", active="library", cookies_ok=cookies_ok,
                            tracks=tracks, albums=albums)


# Kick off the actual re-fetch as a background job, same start_job pattern as every other
# long-running library walk. Re-resolves the checked paths against a fresh
# list_low_quality_tracks() call rather than trusting whatever the GET page rendered - a track
# could have stopped being low-quality (or been removed) since then.
@app.route("/library/upgrade-quality/run", methods=["POST"])
def upgrade_quality_run():
    cookies_ok = config.ytdlp_cookies_ok()  # verifies a static file actually exists, not just that a path was set
    if not cookies_ok:
        flash("yt-dlp cookies aren't configured - nothing to upgrade with.")
        return redirect(url_for("library_page"))

    current = {t["path"]: t for t in upgrade_quality.list_low_quality_tracks()}
    # dict.fromkeys instead of a plain list comp - de-dupes a repeated path in the submitted form
    # (only reachable via a hand-crafted POST, the real checklist can't produce one) so upgrade_tracks
    # never processes the same track twice off one stale dict snapshot.
    selected = [current[p] for p in dict.fromkeys(request.form.getlist("path")) if p in current]
    if not selected:
        flash("Nothing selected (or nothing on that list is still low-quality).")
        return redirect(url_for("library_page"))

    batch_id = music_log.new_batch_id()
    job_id = start_job(
        "library_upgrade_quality", f"Attempting to upgrade {len(selected)} track(s) to higher quality",
        lambda: upgrade_quality.upgrade_tracks(selected, batch_id), return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Force-download the candidates the user hand-confirmed on a finished upgrade job's "review these"
# list. The matcher rejecting a candidate is usually right (a "Slowed & Reverbed" variant, a
# same-titled song by someone else), so nothing here loosens the matching - this is purely the
# escape hatch for the cases where the user has listened to the YouTube link and knows better.
@app.route("/library/upgrade-quality/confirm/<job_id>", methods=["POST"])
def upgrade_quality_confirm(job_id):
    # Same validate-against-the-originating-job shape recommend_retry/library_fix_integrity use:
    # the picks are only meaningful in the context of that job's own failure list.
    job = JOBS.get(job_id)
    if not job or job["kind"] != "library_upgrade_quality" or job["status"] != "done":
        abort(404)
    failures = (job.get("result") or {}).get("failures") or []
    if not failures:
        abort(404)

    # Resolve one radio pick per failed track. Radios are named by the failure's index in THIS
    # job's list and the chosen id is checked against that same failure's own candidates, so a
    # hand-crafted POST can't smuggle in an arbitrary path to overwrite or an unrelated video id.
    tracks, video_ids = [], {}
    for i, failure in enumerate(failures):
        video_id = request.form.get(f"pick_{i}", "").strip()
        if not video_id or video_id not in {c["video_id"] for c in failure["candidates"]}:
            continue  # nothing picked for this track (or a bogus id) - just skip it
        tracks.append(failure)
        video_ids[failure["path"]] = video_id
    if not tracks:
        flash("Nothing confirmed.")
        return redirect(url_for("library_page"))

    batch_id = music_log.new_batch_id()
    new_job_id = start_job(
        "library_upgrade_quality", f"Upgrading {len(tracks)} confirmed track(s)",
        lambda: upgrade_quality.upgrade_tracks(tracks, batch_id, video_ids=video_ids),
        return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=new_job_id))


# A user-entered Year must be exactly 4 digits - anything else (e.g. "notayear", "1999 (remaster)")
# gets rejected with a form error instead of overwrite_tags silently writing nothing or truncating it.
_YEAR_RE = re.compile(r"^\d{4}$")


# Bulk metadata edit - GET shows a confirm/preview form for one owned album (current tags, read
# straight off the first track), POST applies the edit to every track in that album via
# music_genre.overwrite_tags(), which is NOT additive (see that function's own docstring) -
# unlike every other tag-writer this app uses elsewhere. The two-step GET-then-POST shape IS the
# confirm/preview gate the brief asks for: there's no way to reach the actual write without first
# landing on this page and seeing what's already there.
#
# Only a field the user actually CHANGED from the preview value they were shown gets written -
# comparing submitted vs. preview instead of just "is it blank" is what stops an unedited resubmit
# from wiping a tag: the preview only ever reads track 1, so if track 1 happens to have no
# genre/year but the rest of the album does, submitting the form as-is must never look like the
# user explicitly asked to blank every other track's genre/year too.
#
# `artist`/`album` are resolved ONLY against what _list_library_artists() actually returned right
# now - never joined straight into a filesystem path, since a raw user-typed artist/album string
# would be a path-traversal risk (same concern library_album_cover's docstring calls out for the
# cover-art route). An unrecognized artist/album 404s the same way a cover-art miss does; a
# resolved album path that turns out to sit outside LIBRARY_DIR once symlinks/junctions are
# followed (see _path_within_library) 404s the same way too.
@app.route("/library/edit", methods=["GET", "POST"])
def library_edit_page():
    artist = request.values.get("artist", "").strip()
    album = request.values.get("album", "").strip()
    match = next((e for e in _list_library_artists() if e["artist"] == artist), None)
    if not match or not album or album not in match["albums"]:
        abort(404)

    album_path = os.path.join(config.LIBRARY_DIR, artist, album)
    if not _path_within_library(album_path):
        abort(404)
    track_paths = [
        os.path.join(album_path, f) for f in sorted(os.listdir(album_path))
        if f.lower().endswith(".mp3")
    ] if os.path.isdir(album_path) else []

    # Preview current tags off the first track, same "representative track" idea music_genre.py's
    # own read_artist_genre uses - nothing here has been written yet. Computed up front since both
    # the GET render and the POST's changed-field comparison need it.
    current = organize_new_music.read_tags(track_paths[0]) if track_paths else {}
    preview = {
        "genre": (current.get("genre") or [""])[0],
        "album": (current.get("album") or [album])[0],
        "year": (current.get("date") or [""])[0],
    }

    if request.method == "POST":
        submitted = {
            "genre": request.form.get("genre", "").strip(),
            "album": request.form.get("album_name", "").strip(),
            "year": request.form.get("year", "").strip(),
        }
        if submitted["year"] != preview["year"] and submitted["year"] and not _YEAR_RE.match(submitted["year"]):
            flash(f"\"{submitted['year']}\" isn't a valid year (expected 4 digits, e.g. 1999) - nothing was changed.")
            return render_template(
                "library_edit.html", active="library", artist=artist, album=album,
                track_count=len(track_paths), preview=submitted,
            )

        # Map the changed form fields onto overwrite_tags' ID3 field names - only fields the user
        # actually changed make it into `fields` at all, so an untouched field is left alone on
        # every track instead of being read as "blank in the form -> clear this tag everywhere".
        field_names = {"genre": "genre", "album": "album", "year": "date"}
        fields = {
            field_names[key]: submitted[key] for key in ("genre", "album", "year") if submitted[key] != preview[key]
        }
        if not fields:
            flash(f"Nothing changed for {artist} / {album}.")
            return redirect(url_for("library_page"))

        for path in track_paths:
            music_genre.overwrite_tags(path, **fields)
        flash(f"Updated {', '.join(fields)} on {len(track_paths)} track(s) in {artist} / {album}.")
        return redirect(url_for("library_page"))

    return render_template(
        "library_edit.html", active="library", artist=artist, album=album,
        track_count=len(track_paths), preview=preview,
    )


# Duplicate/near-duplicate album finder - triggered directly from Library's own toolbar (no
# separate results page - the scan's findings surface as badges on Library's rows/cards via
# find_duplicate_albums' persisted cache, same as Check Integrity below it). Runs as a background
# job, same start_job pattern every other long-running library walk in this app uses
# (refresh-quality, refresh-genres, check-integrity) - so a large library's scan doesn't block the
# request/worker, and each group prints straight into the job log as scan() finds it.
@app.route("/library/duplicates/scan", methods=["POST"])
def library_duplicates_scan():
    # Scan, then persist the results to find_duplicate_albums' own on-disk cache so the Library
    # page can show a badge on every affected artist/album without re-running this O(n^2) scan -
    # see that module's record_scan_results docstring.
    def _scan_and_record():
        groups = find_duplicate_albums.scan()
        find_duplicate_albums.record_scan_results(groups)
        return groups

    job_id = start_job(
        "library_duplicates_scan", "Scanning for duplicate albums",
        _scan_and_record, return_url=url_for("library_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Joins artist/album/track into one checkbox value on the Remove tab's browse/confirm forms -
# local artist/album/track names are never expected to contain this exact sequence, and even if
# one did, the worst case is a mis-resolved selection on a local single-user tool, not a security
# issue (everything still resolves through remove_music's own on-disk, case-insensitive lookup).
_REMOVE_SEP = "::"


# Parse the three checkbox groups the Remove tab's browse page (and its own confirm page, via
# hidden fields re-submitting the same selection) post back - into a flat list of plain dicts,
# each `{"kind": "artist"|"album"|"track", "artist": ..., "album": ..., "track": ...}` (album/track
# keys only present when relevant). Shared by remove_confirm and remove_execute below so both
# stages agree on exactly what a submitted selection means.
def _parse_remove_selections(form):
    selections = []
    # Every fully-checked artist - the whole artist's files, not scoped to one album/track.
    for artist in form.getlist("artist"):
        selections.append({"kind": "artist", "artist": artist})
    # Every checked whole album (or Singles) - split the composite value back into artist/album.
    # A value missing the separator can't have come from this app's own checkboxes (a hand-crafted
    # POST, most likely) - skip it rather than let str.split's ValueError turn into a bare 500.
    for val in form.getlist("album"):
        if val.count(_REMOVE_SEP) < 1:
            continue
        artist, album = val.split(_REMOVE_SEP, 1)
        selections.append({"kind": "album", "artist": artist, "album": album})
    # Every checked individual track - split the composite value back into artist/album/track.
    for val in form.getlist("track"):
        if val.count(_REMOVE_SEP) < 2:
            continue
        artist, album, track = val.split(_REMOVE_SEP, 2)
        selections.append({"kind": "track", "artist": artist, "album": album, "track": track})
    return selections


# Whether `name` is a real artist folder directly under the library root - used to validate the
# return_artist hidden field before it's fed to url_for/redirect, so a hand-crafted POST can't
# point the post-delete redirect at an arbitrary /library/artist/<name> URL (see library_artist_page
# for the same allowlist-by-real-folder check on the GET side).
def _is_known_artist(name):
    if not name:
        return False
    artist_path = os.path.join(config.LIBRARY_DIR, name)
    return os.path.isdir(artist_path) and _path_within_library(artist_path)


# Remove tab - browse every owned artist, drill into an album (or Singles) to see individual
# tracks, and check any mix of artists/albums/tracks to remove in one batch. Replaces the old
# scattered per-artist/per-album Library links and Old Artists' bulk-remove form - this is the
# only place removal happens now. Reads every track's ID3 title via remove_music.list_tracks(),
# same cost the Artist/Old Artists pages already accept for a full-library walk, so this can take
# a moment to load on a large library, but stays synchronous (no job) since it's just reads.
@app.route("/remove")
def remove_page():
    artists = []
    # Walk every owned artist, building its album list (each with tracks) plus its Singles tracks.
    for entry in _list_library_artists():
        albums = [
            {"name": album, "tracks": remove_music.list_tracks(entry["artist"], album)}
            for album in entry["albums"]
        ]
        artists.append({
            "artist": entry["artist"],
            "albums": albums,
            "singles": remove_music.list_tracks(entry["artist"], organize_new_music.SINGLES_ALBUM),
        })
    return render_template("remove.html", active="remove", artists=artists, sep=_REMOVE_SEP,
                            undo_batch=_validated_undo_batch())


# Remove-confirmation page - resolves every checked artist/album/track down to the actual file
# paths that would move to Trash, deduping so an overlapping selection (e.g. a whole artist AND
# one of their individual tracks) doesn't double-count, and shows the result before anything
# actually happens. Read-only, no RUN_LOCK needed - the mutating step is remove_execute below.
#
# `return_artist` is only ever set when this selection came from library_artist_page's own tree
# (a hidden field there, not the Remove tab's) - carried through as a hidden field on this page
# too so remove_execute can send the user back to that one artist's page afterward instead of the
# generic /remove tree. Left blank, the whole flow behaves exactly as it always has.
@app.route("/remove/confirm", methods=["POST"])
def remove_confirm():
    selections = _parse_remove_selections(request.form)
    return_artist = request.form.get("return_artist", "").strip()
    if not _is_known_artist(return_artist):
        return_artist = ""
    fallback_url = url_for("library_artist_page", artist=return_artist) if return_artist else url_for("remove_page")
    if not selections:
        flash("Nothing selected.")
        return redirect(fallback_url)

    # Resolve every selection to its real file paths, deduping by path.
    seen = set()
    matches = []
    for sel in selections:
        for path in remove_music.find_matches(sel["artist"], sel.get("album"), sel.get("track")):
            if path not in seen:
                seen.add(path)
                matches.append(path)

    # Only a whole-artist selection makes the "stop recommending" checkbox meaningful.
    whole_artists = sorted({s["artist"] for s in selections if s["kind"] == "artist"})

    return render_template(
        "remove_confirm.html", active="remove", sep=_REMOVE_SEP,
        selections=selections, matches=matches, whole_artists=whole_artists, return_artist=return_artist,
    )


# Actually move every resolved file to Trash under one shared batch id (so undo_batch.py can
# revert the whole multi-item submission as one batch), and blacklist every whole-artist
# selection too if the checkbox was ticked - synchronously, same as the old single-target
# remove_execute, just looped over a mixed batch of artist/album/track selections instead of one.
#
# See remove_confirm's docstring for `return_artist` - same deal here, it's what decides whether
# this redirects back to library_artist_page or the plain /remove tab once the removal's done.
@app.route("/remove/execute", methods=["POST"])
def remove_execute():
    selections = _parse_remove_selections(request.form)
    return_artist = request.form.get("return_artist", "").strip()
    if not _is_known_artist(return_artist):
        return_artist = ""
    return_url = url_for("library_artist_page", artist=return_artist) if return_artist else url_for("remove_page")
    if not selections:
        flash("Nothing selected.")
        return redirect(return_url)
    # Only a whole-artist selection gets blacklisted below - not one of their albums/tracks.
    whole_artists = sorted({s["artist"] for s in selections if s["kind"] == "artist"})

    # Remove every selection under one shared batch id, then blacklist whole-artist selections.
    def work():
        batch_id = music_log.new_batch_id()
        removed = sum(
            remove_music.remove(sel["artist"], sel.get("album"), sel.get("track"), batch_id=batch_id)
            for sel in selections
        )
        if request.form.get("blacklist"):
            for artist in whole_artists:
                music_log.add_blacklisted_artist(artist)
        return removed, batch_id

    result, err = _run_locked(work)
    if err:
        flash(err)
    else:
        removed, batch_id = result
        blacklisted_note = f" Blacklisted {len(whole_artists)} artist(s)." if request.form.get("blacklist") and whole_artists else ""
        flash(f"Removed {removed} file(s) to Trash.{blacklisted_note}")
        # Carry the batch id back to the return page as a query param (instead of `|safe`-ing the
        # flash message with an inline undo link/form) so the plain-text flash contract above stays
        # intact - the return page itself renders the actual "Undo" banner/form off this param.
        if removed:
            return_url = f"{return_url}{'&' if '?' in return_url else '?'}undo_batch={batch_id}"
    return redirect(return_url)


# Acquire landing page - just links out to the 5 acquire sub-pages, nothing else.
@app.route("/acquire")
def acquire_page():
    return render_template("acquire.html", active="acquire")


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


# Import-playlist landing page - just the CSV upload + playlist-name form.
@app.route("/import-playlist")
def import_playlist_page():
    return render_template("import_playlist.html", active="import_playlist")


# Save the uploaded Exportify CSV to a throwaway temp path, parse it, and check every track
# against Navidrome as a background job - same "scan first, confirm before the big fetch" shape
# as gaps_scan/gaps_fill, since this can kick off a large yt-dlp batch just like that page can.
@app.route("/import-playlist/check", methods=["POST"])
def import_playlist_check():
    name = request.form.get("name", "").strip()
    upload = request.files.get("csv_file")
    if not name:
        flash("Enter a playlist name.")
        return redirect(url_for("import_playlist_page"))
    if not upload or not upload.filename:
        flash("Choose an Exportify CSV file.")
        return redirect(url_for("import_playlist_page"))

    # Save to a throwaway temp path - the upload's own filename is never trusted for the path.
    fd, tmp_path = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    upload.save(tmp_path)

    def work():
        try:
            queries = import_exportify_playlist.parse_exportify_csv(tmp_path)
            if not queries:
                print("No usable tracks found in that CSV.")
                return {"queries": [], "owned": [], "missing": [], "name": name}
            owned, missing = import_exportify_playlist.check_library(queries)
            print(f"{len(queries)} track(s) in the playlist: {len(owned)} already owned, {len(missing)} missing.")
            if missing:
                print("\nWould fetch:")
                for q in missing:
                    print(f"  {q}")
            return {"queries": queries, "owned": owned, "missing": missing, "name": name}
        finally:
            os.remove(tmp_path)

    job_id = start_job(
        "import_check", "Checking playlist against the library", work, return_url=url_for("import_playlist_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Once the check job's counts are confirmed, fetch whatever's missing and build the playlist -
# same "approve, then a second job does the mutating part" shape as recommend/playlist's stage B.
@app.route("/import-playlist/fetch", methods=["POST"])
def import_playlist_fetch():
    check_job = JOBS.get(request.form.get("check_job_id", ""))
    if not check_job or check_job["kind"] != "import_check":
        abort(404)
    result = check_job["result"] or {}
    queries, missing, name = result.get("queries") or [], result.get("missing") or [], result.get("name") or "Imported Playlist"
    if not queries:
        flash("Nothing to import.")
        return redirect(url_for("import_playlist_page"))

    job_id = start_job(
        "import_fetch", f"Importing {name!r} ({len(queries)} track(s))",
        lambda: import_exportify_playlist.fetch_and_build_playlist(queries, missing, name),
        return_url=url_for("import_playlist_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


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


# Artist page - just the artist-name search form.
@app.route("/artist")
def artist_page():
    return render_template("artist.html", active="artist")


# Kick off a background artist-discography scan and redirect to its status page. If the artist
# name is shared by multiple real iTunes artists, disambiguates BEFORE any discography is
# fetched: resolve_artist() is a single cheap synchronous API call, so it runs inline here
# rather than needing its own background job just to ask the user which one they meant.
@app.route("/artist/scan", methods=["POST"])
def artist_scan():
    artist = request.form.get("artist", "").strip()
    if not artist:
        flash("Enter an artist name.")
        return redirect(url_for("artist_page"))

    # An artist_id already on the form means the user just confirmed a pick from
    # artist_pick.html - go straight to the scan job with that id. Must be a bare
    # int: iTunes' lookup endpoint accepts comma-separated ids, so anything else
    # (e.g. a forged "123,456") could silently merge two artists' discographies.
    artist_id = request.form.get("artist_id", "").strip()
    if artist_id and not artist_id.isdigit():
        flash("Invalid artist selection.")
        return redirect(url_for("artist_page"))
    if not artist_id:
        mode, data = artist_catalog.resolve_artist(artist)
        if mode == "pick":
            return render_template("artist_pick.html", active="artist", artist=artist, candidates=data)
        artist_id = data if mode == "auto" else None

    job_id = start_job(
        "artist_scan", f"Scanning {artist}'s discography", lambda: _run_artist_scan(artist, artist_id=artist_id),
        return_url=url_for("artist_page"),
    )
    return redirect(url_for("job_page", job_id=job_id))


# Fetch whatever albums the user checked off on a completed artist scan's results, one album
# at a time - same forced-album approach gaps_fill uses so nothing splits into Singles.
@app.route("/artist/fetch", methods=["POST"])
def artist_fetch():
    # Look up the scan job the checkboxes refer back to.
    scan_job = JOBS.get(request.form.get("scan_job_id", ""))
    if not scan_job or scan_job["kind"] != "artist_scan":
        abort(404)
    # Resolve the checked checkbox indices back to their result rows, keeping only ones that
    # actually have a missing track to fetch (an "already owned" row checked by mistake, or
    # re-checked with nothing missing, would just re-fetch nothing).
    selected = {int(i) for i in request.form.getlist("idx")}
    items = [item for i, item in enumerate(scan_job["result"] or []) if i in selected and item["missing"]]
    if not items:
        flash("Nothing selected.")
        return redirect(url_for("artist_page"))

    # Fetch each selected album's missing tracks, forced onto its catalog album name.
    def work():
        for item in items:
            queries = [f"{item['artist']} - {title}" for title in item["missing"]]
            print(f"\n=== {item['artist']} / {item['album']} ({len(queries)} tracks) ===")
            fetch_recommendations.main(queries, forced_album=item["album"])

    job_id = start_job("artist_fetch", f"Fetching {len(items)} album(s)", work, return_url=url_for("artist_page"))
    return redirect(url_for("job_page", job_id=job_id))


# Undo page - lists every logged batch with a "Revert" button per row.
@app.route("/undo")
def undo_page():
    batches = [
        {"batch_id": b["batch_id"], "entries": b["entries"], "kind": b["kind"],
         "sample": undo_batch.format_sample(b["entries"])}
        for b in undo_batch.get_batches()
    ]
    return render_template("undo.html", active="undo", batches=batches)


# Revert (or, for a remove_execute batch, restore) one batch synchronously - it's just a few file
# moves either way, no job/status page needed. See undo_batch.undo()'s own docstring for which
# direction a given batch_id actually goes.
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


# In-app listening stats - "Most Played" and "Top Genres", both built from navidrome_top.py's
# on-disk cache (config.TOP_SONGS_CACHE_PATH), never a live Navidrome call on a normal page load
# (that real API call takes ~10s - see navidrome_top.py's own docstring). The cache is only ever
# populated by the Refresh button below.
#
# "Top Genres" rolls each cached track's own playCount up by genre, joined through an
# artist -> genre lookup built once per request from _list_library_artists() (the same live,
# cache-free ID3 genre read the Library page already does per artist) - a Navidrome track has no
# genre field of its own in this API response, only the owned-library side does.
@app.route("/stats")
def stats_page():
    cache = navidrome_top.load_cached_top_songs()
    tracks = cache["tracks"]
    top_tracks = sorted(tracks, key=lambda t: t.get("playCount", 0), reverse=True)[:25]

    artist_genre = {
        e["artist"].lower(): music_genre.read_artist_genre(os.path.join(config.LIBRARY_DIR, e["artist"])) or "Unknown"
        for e in _list_library_artists()
    }
    genre_totals = defaultdict(int)
    for t in tracks:
        genre_totals[artist_genre.get((t.get("artist") or "").lower(), "Unknown")] += t.get("playCount", 0)
    top_genres = sorted(genre_totals.items(), key=lambda kv: -kv[1])

    return render_template(
        "stats.html", active="stats", top_tracks=top_tracks, top_genres=top_genres,
        fetched_at=cache["fetched_at"], navidrome_configured=_navidrome_configured(),
    )


# Manual refresh button - the only thing that ever calls navidrome_top.fetch_top_songs() live.
# Runs synchronously (one ~10s HTTP round trip, not a rate-limited batch like music_age.py's
# refresh jobs) rather than through the job machinery, same "quick one-shot action" treatment
# library_clear_artist_age gets.
@app.route("/stats/refresh", methods=["POST"])
def stats_refresh():
    if not _navidrome_configured():
        flash("Navidrome isn't configured - run set_navidrome_credentials.py first.")
        return redirect(url_for("stats_page"))
    import keyring
    base_url = os.environ.get("NAVIDROME_URL") or config._registry_env("NAVIDROME_URL")
    user = os.environ.get("NAVIDROME_USER") or config._registry_env("NAVIDROME_USER")
    password = keyring.get_password("navidrome", user)
    try:
        token = navidrome_top.login(base_url, user, password)
        tracks = navidrome_top.fetch_top_songs(base_url, token, limit=50)
        navidrome_top.save_top_songs_cache(tracks)
        flash(f"Refreshed - {len(tracks)} track(s) fetched from Navidrome.")
    except RuntimeError as e:
        flash(f"Refresh failed: {e}")
    return redirect(url_for("stats_page"))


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
    # Resolve the checked checkbox indices back to their proposed tracks, same pattern as
    # playlist_approve - lets the user uncheck specific recommendations before fetching instead
    # of it being all-or-nothing.
    all_tracks = job["result"]["tracks"]
    selected = {int(i) for i in request.form.getlist("idx")}
    tracks = [t for i, t in enumerate(all_tracks) if i in selected]
    if not tracks:
        flash("Nothing selected.")
        return redirect(url_for("job_page", job_id=job_id))

    new_job_id = start_job(
        "recommend_stage_b", f"Fetching {len(tracks)} approved track(s)",
        lambda: _run_stage_b(batch_id, tracks), return_url=url_for("home"),
    )
    # Stash the same batch id/track list a retry would need - a Stage B job must stay retryable
    # on its own even after its Stage A job is gone (re-running Stage A would produce a different,
    # newly-generated recommendation list, not a retry of this one).
    JOBS[new_job_id]["retry_batch_id"] = batch_id
    JOBS[new_job_id]["retry_tracks"] = tracks
    return redirect(url_for("job_page", job_id=new_job_id))


# Retry a failed (or partially-failed) Stage B fetch, without going through a whole new Stage A
# recommendation run. `mode=failed_only` retries just what Stage B itself reported as failed
# (falls back to the full approved list if that's empty/absent); anything else retries everything.
@app.route("/recommend/retry/<job_id>", methods=["POST"])
def recommend_retry(job_id):
    job = JOBS.get(job_id)
    if not job or job["kind"] != "recommend_stage_b" or not job.get("retry_tracks"):
        abort(404)
    # Retryable if the run errored outright, or finished "done" but self-reported some failed
    # tracks (see job.html's failed_tracks-on-done case).
    has_failed_tracks = bool((job.get("result") or {}).get("failed_tracks"))
    if job["status"] != "error" and not (job["status"] == "done" and has_failed_tracks):
        abort(404)

    batch_id = job["retry_batch_id"]
    tracks = job["retry_tracks"]
    if request.form.get("mode") == "failed_only":
        failed = (job.get("result") or {}).get("failed_tracks") or []
        if failed:
            # Match case/whitespace-insensitively - failed_tracks is free-form text an AI
            # subagent produced, not guaranteed to be byte-identical to the original query
            # (different dash character, added whitespace, etc.).
            failed_queries = {fetch_recommendations._normalize(q) for q in failed}
            matched = [t for t in tracks if fetch_recommendations._normalize(t.get("query", "")) in failed_queries]
            # A non-empty failed list that matched nothing is a formatting mismatch, not "nothing
            # to retry" - silently launching a 0-track fetch would look like a success to the
            # user while actually retrying nothing. Fall back to the full list instead.
            tracks = matched or tracks

    new_job_id = start_job(
        "recommend_stage_b", f"Fetching {len(tracks)} approved track(s)",
        lambda: _run_stage_b(batch_id, tracks), return_url=url_for("home"),
    )
    JOBS[new_job_id]["retry_batch_id"] = batch_id
    JOBS[new_job_id]["retry_tracks"] = tracks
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

        # AI-similarity mode's extra knobs - all judgment calls fed into the Stage A prompt as
        # plain instructions (see _build_playlist_stage_a_prompt), not a pre-filter. No "only
        # owned tracks" toggle here - the music-playlist skill's Phase 1-2 is already hardcoded
        # to owned-only, so that toggle would be a no-op.
        options = {
            "target_count": request.form.get("target_count", "").strip() or "20",
            "genre_focus": _single_line(request.form.get("genre_focus", "")),
            "from_year": request.form.get("from_year", "").strip(),
            "to_year": request.form.get("to_year", "").strip(),
            "avoid": _single_line(request.form.get("avoid", "")),
            "allow_repeat_artists": bool(request.form.get("allow_repeat_artists")),
        }

        # Start Stage A and send the browser straight to its live status page.
        job_id = start_job(
            "playlist_stage_a", f"Building playlist candidates for {name!r}",
            lambda: _run_playlist_stage_a(seed_tracks, options), return_url=url_for("playlist_page"),
        )
        JOBS[job_id]["playlist_name"] = name  # remembered for the approve step below
        return redirect(url_for("job_page", job_id=job_id))

    # Fetch the genre list for the "By options" tab's dropdown - gracefully empty (with a hint
    # in the template) if Navidrome isn't configured or unreachable, never crash the page over it.
    nd_configured = _navidrome_configured()
    genres, genre_error = [], None
    if nd_configured:
        try:
            genres, lock_err = _run_locked(navidrome_playlist.list_genres)
            genre_error = lock_err
        except RuntimeError as e:
            genre_error = str(e)
    else:
        genre_error = "Navidrome isn't configured - run set_navidrome_credentials.py first."

    # Manage tab's data - same server-playlist list playlist_manage_page used to gather on its
    # own route, folded in here now that Build/Manage are one page behind a client-side toggle.
    playlists, manage_error = [], None
    if nd_configured:
        try:
            playlists, lock_err = _run_locked(navidrome_playlist.list_playlists)
            manage_error = lock_err
        except RuntimeError as e:
            manage_error = str(e)

    # Which tab to show first - lets playlist_manage_page's redirect (and the delete route) land
    # on the Manage tab instead of always resetting back to Build.
    initial_view = "manage" if request.args.get("view") == "manage" else "build"

    return render_template(
        "playlist.html", active="playlist", claude_available=_claude_available(),
        navidrome_configured=nd_configured, genres=genres or [], genre_error=genre_error,
        playlists=playlists or [], manage_error=manage_error, initial_view=initial_view,
    )


# Preview the tracklist a "By options" request would produce - purely mechanical (getRandomSongs),
# nothing is created in Navidrome until the user confirms on the next page.
@app.route("/playlist/options/preview", methods=["POST"])
def playlist_options_preview():
    if not _navidrome_configured():
        flash("Navidrome isn't configured - run set_navidrome_credentials.py first.")
        return redirect(url_for("playlist_page"))

    # Pull the criteria from the form, falling back to sane defaults for anything blank/invalid
    # rather than erroring out over it.
    name = request.form.get("name", "").strip() or "New Playlist"
    genres = request.form.getlist("genre")  # multi-select checkboxes - empty means "any genre"
    from_year_raw = request.form.get("from_year", "").strip()
    to_year_raw = request.form.get("to_year", "").strip()
    count_raw = request.form.get("count", "").strip()
    from_year = int(from_year_raw) if from_year_raw.isdigit() else None
    to_year = int(to_year_raw) if to_year_raw.isdigit() else None
    # Clamp to the same 1-200 the form's own `max` already advertises - that attribute is
    # client-side only, so a hand-crafted request could otherwise ask for an arbitrarily large
    # `size` on every one of the (also unbounded) genre calls below.
    count = max(1, min(200, int(count_raw))) if count_raw.isdigit() else 25
    # Cap how many genre calls one request can trigger - fetch_random_songs makes one serialized
    # Subsonic call per genre, so this is also a cap on how many calls a single request can queue.
    genres = genres[:10]
    order = request.form.get("order", "shuffled").strip().lower()
    # Comma- or newline-separated free-text field - split on either.
    exclude_artists = [a.strip() for a in re.split(r"[,\n]", request.form.get("exclude_artists", "")) if a.strip()]

    try:
        songs, lock_err = _run_locked(
            lambda: navidrome_playlist.preview_options_tracks(genres, from_year, to_year, count, order, exclude_artists)
        )
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_page"))
    if lock_err:
        flash(lock_err)
        return redirect(url_for("playlist_page"))

    # Build the preview rows - album (year) as the extra info column, matching what a listener
    # would actually recognize a track by.
    tracks = [
        {
            "id": s.get("id"), "artist": s.get("artist", ""), "title": s.get("title", ""),
            "info": f"{s.get('album', '')} ({s.get('year')})" if s.get("year") else s.get("album", ""),
        }
        for s in songs
    ]
    if not tracks:
        flash("No tracks matched those criteria - try a wider genre or year range.")
        return redirect(url_for("playlist_page"))
    return render_template("playlist_confirm.html", active="playlist", name=name, tracks=tracks, skipped=[])


# Live search for the "Manual pick" builder's search-and-pick widget - polled by the page's JS
# on every debounced keystroke. Every result already carries a real Navidrome song id, so this
# mode skips the preview/confirm detour entirely and posts straight to /playlist/create.
# Deliberately NOT run through _run_locked/RUN_LOCK: that lock exists to serialize job bodies
# that redirect the process-global sys.stdout or move files on disk - a read-only Subsonic
# search does neither, and gating a debounced per-keystroke endpoint behind the same mutex as
# every long-running job means a search in flight could make an unrelated "Create playlist"
# click fail with "another job is already running", and vice versa.
@app.route("/playlist/search-tracks")
def playlist_search_tracks():
    if not _navidrome_configured():
        return jsonify({"error": "Navidrome isn't configured - run set_navidrome_credentials.py first."}), 400
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"tracks": []})
    try:
        tracks = navidrome_playlist.search_library(query)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"tracks": tracks})


# Create the actual Navidrome playlist from whichever confirmed track ids stayed checked - the
# shared final step for both the options-based and manual builders, same "purely mechanical, no
# AI" shape as the seed-track flow's own Stage B (_run_playlist_create).
@app.route("/playlist/create", methods=["POST"])
def playlist_create():
    name = request.form.get("name", "").strip() or "New Playlist"
    song_ids = request.form.getlist("song_id")
    if not song_ids:
        flash("Nothing selected.")
        return redirect(url_for("playlist_page"))

    try:
        _, lock_err = _run_locked(lambda: navidrome_playlist.create_playlist_from_ids(name, song_ids))
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_page"))
    if lock_err:
        flash(lock_err)
        return redirect(url_for("playlist_page"))

    flash(f"Created playlist {name!r} with {len(song_ids)} track(s).")
    return redirect(url_for("playlist_page"))


# Playlist management is now the Manage tab of the combined /playlist page - this route stays
# only so any old bookmarks/direct links still land somewhere sane.
@app.route("/playlist/manage")
def playlist_manage_page():
    return redirect(url_for("playlist_page", view="manage"))


# Delete one playlist from the Navidrome server - irreversible on Navidrome's side, gated by a
# JS confirm() in the template (same pattern remove_confirm/undo use for destructive actions).
@app.route("/playlist/manage/delete/<playlist_id>", methods=["POST"])
def playlist_delete(playlist_id):
    try:
        _, lock_err = _run_locked(lambda: navidrome_playlist.remove_playlist(playlist_id))
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_manage_page"))
    flash(lock_err or "Playlist deleted.")
    return redirect(url_for("playlist_manage_page"))


# Edit one playlist's tracks - Manage tab's row-level drill-down (same "list row -> dedicated
# edit page" shape as library_artist_page), showing its current ordered tracks (checkbox table,
# same visual pattern as playlist_confirm.html) to remove from, plus the same Manual-pick
# search-and-pick widget playlist_page's Build tab uses, to add more in the same visit.
@app.route("/playlist/manage/edit/<playlist_id>")
def playlist_manage_edit(playlist_id):
    if not _navidrome_configured():
        flash("Navidrome isn't configured - run set_navidrome_credentials.py first.")
        return redirect(url_for("playlist_page", view="manage"))

    # getPlaylist (the tracks call below) doesn't carry the playlist's own name - only
    # getPlaylists' summary list does - so fetch that first and confirm this id is still real.
    try:
        playlists, lock_err = _run_locked(navidrome_playlist.list_playlists)
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_page", view="manage"))
    if lock_err:
        flash(lock_err)
        return redirect(url_for("playlist_page", view="manage"))
    match = next((p for p in playlists if p["id"] == playlist_id), None)
    if not match:
        flash("That playlist no longer exists on the server.")
        return redirect(url_for("playlist_page", view="manage"))

    try:
        tracks, lock_err = _run_locked(lambda: navidrome_playlist.list_playlist_tracks(playlist_id))
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_page", view="manage"))
    if lock_err:
        flash(lock_err)
        return redirect(url_for("playlist_page", view="manage"))

    return render_template("playlist_edit.html", active="playlist", playlist=match, tracks=tracks or [])


# Remove whichever tracks got left unchecked on the edit page - the checkboxes there are
# checked-by-default ("keep this one"), same convention as playlist_confirm.html's own table, but
# a plain HTML form only submits checked boxes, so "what to remove" is whatever position is
# missing from the submitted `idx` set rather than anything read directly off the request.
#
# Removal is by POSITION (Subsonic has no by-id removal), so the position list only means what
# the user intended if the playlist hasn't changed since the edit page was rendered - a stale
# reload (bfcache Back button after an earlier removal already shifted every later position down
# by one, or a second browser tab) would otherwise silently remove the WRONG track with no error.
# `tid` carries this render's track id per position (always submitted, checkbox state or not) so
# the actual current playlist can be re-fetched and compared position-for-position before
# anything is mutated - any mismatch (length or id) aborts instead of guessing.
@app.route("/playlist/manage/edit/<playlist_id>/remove", methods=["POST"])
def playlist_manage_edit_remove(playlist_id):
    if not _navidrome_configured():
        flash("Navidrome isn't configured - run set_navidrome_credentials.py first.")
        return redirect(url_for("playlist_page", view="manage"))

    submitted_tids = request.form.getlist("tid")
    total = len(submitted_tids)
    try:
        kept = {int(i) for i in request.form.getlist("idx")}
    except ValueError:
        flash("Malformed request - reload the page and try again.")
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))
    indices_to_remove = [i for i in range(total) if i not in kept]
    if not indices_to_remove:
        flash("Nothing unchecked to remove.")
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))

    try:
        current, lock_err = _run_locked(lambda: navidrome_playlist.list_playlist_tracks(playlist_id))
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))
    if lock_err:
        flash(lock_err)
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))
    current = current or []
    if len(current) != total or any(current[i]["id"] != submitted_tids[i] for i in range(total)):
        flash("This playlist changed on the server since this page loaded - reload and try again.")
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))

    try:
        _, lock_err = _run_locked(
            lambda: navidrome_playlist.remove_tracks_from_playlist(playlist_id, indices_to_remove)
        )
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))
    flash(lock_err or f"Removed {len(indices_to_remove)} track(s).")
    return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))


# Add whichever tracks got picked in the edit page's reused search-and-pick widget - same
# `song_id` hidden-input shape playlist_create already consumes from the Manual-pick panel.
@app.route("/playlist/manage/edit/<playlist_id>/add", methods=["POST"])
def playlist_manage_edit_add(playlist_id):
    if not _navidrome_configured():
        flash("Navidrome isn't configured - run set_navidrome_credentials.py first.")
        return redirect(url_for("playlist_page", view="manage"))

    song_ids = request.form.getlist("song_id")
    if not song_ids:
        flash("Nothing selected to add.")
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))

    try:
        _, lock_err = _run_locked(lambda: navidrome_playlist.add_tracks_to_playlist(playlist_id, song_ids))
    except RuntimeError as e:
        flash(str(e))
        return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))
    flash(lock_err or f"Added {len(song_ids)} track(s).")
    return redirect(url_for("playlist_manage_edit", playlist_id=playlist_id))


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


# Settings page - every config.py path plus Navidrome/claude-CLI/yt-dlp status, read-only except
# for the forms below (music root, cutoff year, cost budget, yt-dlp cookies, Navidrome dialog).
@app.route("/settings")
def settings_page():
    paths = {
        "MUSIC_ROOT": config.MUSIC_ROOT,
        "LIBRARY_DIR": config.LIBRARY_DIR,
        "INCOMING_DIR": config.INCOMING_DIR,
        "TRASH_DIR": config.TRASH_DIR,
        "LOG_PATH": config.LOG_PATH,
        "AGENT_LOG_PATH": config.AGENT_LOG_PATH,
        "AGENT_DB_PATH": config.AGENT_DB_PATH,
        "DASHBOARD_PATH": config.DASHBOARD_PATH,
        "AGE_CACHE_PATH": config.AGE_CACHE_PATH,
    }
    claude_ok = _claude_available()
    ytdlp_ok = _ytdlp_available()
    navidrome_ok = _navidrome_configured()
    cookies_ok = config.ytdlp_cookies_ok()  # verifies a static file actually exists, not just that a path was set
    # Only "configured" if MUSIC_ROOT was actually set by the user, not just defaulted to ~/Music.
    music_root_ok = bool(os.environ.get("MUSIC_ROOT") or config._registry_env("MUSIC_ROOT"))
    # First-run setup checklist - the three required rows block a real feature outright if unset,
    # the other two just make an already-working feature better.
    checklist = [
        {"name": "claude CLI", "reason": "Required for Get New Music", "configured": claude_ok, "required": True, "anchor": None},
        {"name": "yt-dlp on PATH", "reason": "Required for Fetch/Acquire downloads", "configured": ytdlp_ok, "required": True, "anchor": None},
        {"name": "Navidrome", "reason": "Required for Build Playlist / Listening Stats / Navidrome-based recommendations", "configured": navidrome_ok, "required": True, "anchor": "navidrome"},
        {"name": "yt-dlp cookies", "reason": "Optional - unlocks higher-bitrate downloads", "configured": cookies_ok, "required": False, "anchor": "ytdlp-cookies"},
        {"name": "MUSIC_ROOT", "reason": "Optional - defaults under your home folder, most people want their real music drive", "configured": music_root_ok, "required": False, "anchor": "music-root"},
    ]
    all_required_ok = all(item["configured"] for item in checklist if item["required"])
    return render_template(
        "settings.html", active="settings", paths=paths, min_artist_year=config.MIN_ARTIST_YEAR,
        cost_budget=config.MUSIC_COST_BUDGET,
        navidrome_configured=navidrome_ok, claude_available=claude_ok, ytdlp_available=ytdlp_ok,
        ytdlp_cookies_from_browser=config.YTDLP_COOKIES_FROM_BROWSER, ytdlp_cookies_file=config.YTDLP_COOKIES_FILE,
        # Whether the FILE path (not a browser session - that can't be verified ahead of an actual
        # yt-dlp call) actually exists right now, so the cookies card can show a clear verdict
        # instead of just echoing back whatever path happens to be set.
        ytdlp_cookies_file_exists=bool(config.YTDLP_COOKIES_FILE) and os.path.isfile(config.YTDLP_COOKIES_FILE),
        checklist=checklist, all_required_ok=all_required_ok,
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


# Set (or clear, on a blank submit) the music-pipeline recommendation cutoff - same setx
# mechanism settings_change_root uses above. Read by the music-pipeline skill's Phase 0/1
# (see SKILL.md) as a soft steer away from recommending artists older than this year;
# doesn't touch this already-running process's own env until a restart, same as MUSIC_ROOT.
@app.route("/settings/min-artist-year", methods=["POST"])
def settings_change_min_artist_year():
    year = request.form.get("min_artist_year", "").strip()
    if year and not year.isdigit():
        flash("Not a year - nothing was saved.")
        return redirect(url_for("settings_page"))
    config._setx("MUSIC_MIN_ARTIST_YEAR", year)  # blank clears it - _env() treats "" as unset
    flash(f"Recommendation cutoff set to {year}." if year else "Recommendation cutoff cleared.")
    return redirect(url_for("settings_page"))


# Set (or clear, on a blank submit) the music-pipeline's soft daily dollar budget - same
# setx mechanism as the two routes above. Read by the music-pipeline/music-age-lookup skills'
# Phase 0 (see SKILL.md) against music_log.cost_used_since(); doesn't touch this already-running
# process's own env until a restart, same as MUSIC_ROOT/the cutoff year above.
@app.route("/settings/cost-budget", methods=["POST"])
def settings_change_cost_budget():
    amount = request.form.get("cost_budget", "").strip()
    if amount:
        try:
            if float(amount) < 0:
                raise ValueError
        except ValueError:
            flash("Not a dollar amount - nothing was saved.")
            return redirect(url_for("settings_page"))
    config._setx("MUSIC_COST_BUDGET", amount)  # blank clears it - _env() treats "" as unset
    flash(f"Daily cost budget set to ${amount}." if amount else "Daily cost budget cleared.")
    return redirect(url_for("settings_page"))


# Set (or clear, on a blank submit) yt-dlp's cookie source - same setx mechanism as the routes
# above. Neither field is a secret (a browser name or a file path), so this is a plain text form
# like the others. Read by fetch_recommendations.py's _cookie_args() to unlock YouTube's web
# client (higher-bitrate formats); doesn't touch this already-running process's own env until a
# restart, same as MUSIC_ROOT/the cutoff year above.
# warden: a UNC path (\\host\share\...) here makes the next fetch's shutil.copyfile() open an
# outbound SMB connection to whatever host is named, which on Windows means an automatic NetNTLM
# auth attempt - reject that shape outright rather than silently persisting it. setx also fails
# past ~1024 chars, so both calls are guarded instead of letting a long value 500 the request.
@app.route("/settings/ytdlp-cookies", methods=["POST"])
def settings_change_ytdlp_cookies():
    browser = request.form.get("cookies_from_browser", "").strip()
    cookies_file = request.form.get("cookies_file", "").strip()
    # A browser session always wins over a static file (see the hint text on this form, and
    # _cookie_args' own precedence) - if one's being set, drop the file field outright instead of
    # silently re-saving whatever stale value the form happened to still be showing. Without this,
    # switching to a browser here still left the OLD YTDLP_COOKIES_FILE in place (the input just
    # redisplays the currently-saved value until the user notices and clears it by hand), so every
    # cookie-using fetch kept hitting that dead file even after the user thought they'd moved off it.
    if browser:
        cookies_file = ""
    if cookies_file.startswith("\\\\") or cookies_file.startswith("//"):
        flash("Cookies file can't be a network path (\\\\...) - use a local file path. Nothing was saved.")
        return redirect(url_for("settings_page"))
    try:
        config._setx("YTDLP_COOKIES_FROM_BROWSER", browser)  # blank clears it - _env() treats "" as unset
        config._setx("YTDLP_COOKIES_FILE", cookies_file)     # blank clears it - _env() treats "" as unset
    except subprocess.CalledProcessError:
        flash("Couldn't save - one of those values is too long for setx. Nothing was saved.")
        return redirect(url_for("settings_page"))
    # Saved either way (it only takes effect after a restart, so the file could still show up by
    # then), but warn now rather than letting the user discover a typo'd/moved path only after an
    # entire fetch batch has already failed on it, one track at a time.
    if cookies_file and not os.path.isfile(cookies_file):
        flash(f"yt-dlp cookie settings saved, but {cookies_file!r} doesn't exist yet - "
              "fetches using it will fail until that file is there.")
    else:
        flash("yt-dlp cookie settings saved. Restart the web app to pick them up.")
    return redirect(url_for("settings_page"))


# Only one Navidrome dialog subprocess at a time - see settings_navidrome_dialog below.
NAVIDROME_DIALOG_LOCK = threading.Lock()


# Run the Tkinter credential dialog (set_navidrome_credentials.py --dialog) as a blocking
# subprocess, same "spawn a local GUI, block on it" pattern confirm_run_params.py's callers
# already accept - the password is typed straight into that native window and never passes
# through the browser or a request log. sys.executable, not a bare "python", so this keeps
# working regardless of how PATH aliases the python command.
# warden: this blocks a request thread on a human clicking the dialog, with no cap on how long or
# how many can stack up - a timeout keeps one abandoned window from parking a thread forever, and
# the lock keeps a second click (or a second browser tab) from spawning a second overlapping window.
@app.route("/settings/navidrome/dialog", methods=["POST"])
def settings_navidrome_dialog():
    if not NAVIDROME_DIALOG_LOCK.acquire(blocking=False):
        flash("A Navidrome setup window is already open - finish or close that one first.")
        return redirect(url_for("settings_page"))
    try:
        # sys.executable is python.exe under `python webapp.py`, but becomes MusicRedesign.exe
        # itself once frozen (no python.exe to hand a .py script to) - re-invoke that same exe
        # with a hidden flag to run the dialog in-process instead, rather than shelling out to a
        # sibling script that isn't part of the frozen bundle anyway.
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--navidrome-dialog"]
        else:
            script = os.path.join(MUSIC_DIR, "set_navidrome_credentials.py")
            cmd = [sys.executable, script, "--dialog"]
        try:
            result = subprocess.run(
                cmd, cwd=MUSIC_DIR,
                capture_output=True, text=True, timeout=300,
            )
        except subprocess.TimeoutExpired:
            flash("Navidrome setup window timed out after 5 minutes - nothing was saved. Try again.")
            return redirect(url_for("settings_page"))
    finally:
        NAVIDROME_DIALOG_LOCK.release()
    if result.returncode == 0:
        flash(result.stdout.strip() or "Navidrome credentials saved.")
    else:
        flash("Navidrome setup cancelled - nothing was saved.")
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

    # Artist-match result-block parsing pulls the JSON out the same way, ignoring any preamble.
    text = (
        "Some preamble reasoning about each entry.\n\n"
        "===ARTIST_MATCH_RESULT_JSON===\n"
        '{"matches": [{"collection_id": 111, "match": true}, {"collection_id": 222, "match": false}]}\n'
        "===END_ARTIST_MATCH_RESULT_JSON==="
    )
    result = _parse_artist_match_result(text)
    assert result["matches"][0] == {"collection_id": 111, "match": True}
    assert result["matches"][1] == {"collection_id": 222, "match": False}

    # A missing block fails loudly here too, same as the Stage A parser above.
    try:
        _parse_artist_match_result("no block here")
        assert False, "expected RuntimeError"
    except RuntimeError:
        pass

    # Playlist Stage A prompt: the new AI-similarity-mode knobs get threaded in as plain
    # instruction lines, only when they're actually set.
    minimal_options = {
        "target_count": "20", "genre_focus": "", "from_year": "", "to_year": "",
        "avoid": "", "allow_repeat_artists": False,
    }
    prompt = _build_playlist_stage_a_prompt(["Drake - Hotline Bling"], minimal_options)
    assert "Aim for about 20 tracks." in prompt
    assert "Avoid picking multiple tracks from the same artist" in prompt
    assert "genre feel" not in prompt  # blank genre_focus - no line emitted for it

    full_options = {
        "target_count": "15", "genre_focus": "moody indie", "from_year": "1990", "to_year": "1999",
        "avoid": "no holiday songs", "allow_repeat_artists": True,
    }
    prompt = _build_playlist_stage_a_prompt(["Drake - Hotline Bling"], full_options)
    assert 'Favor a "moody indie" genre feel.' in prompt
    assert "between 1990 and 1999" in prompt
    assert "Avoid: no holiday songs" in prompt
    assert "Avoid picking multiple tracks from the same artist" not in prompt  # allowed here

    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or start the server.
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--port", type=int, default=5000)
    # Hidden - not for end users. Lets a frozen exe re-invoke itself to run just the Navidrome
    # credential dialog in-process, since a frozen exe has no python.exe to hand the standalone
    # set_navidrome_credentials.py script to (see settings_navidrome_dialog above).
    parser.add_argument("--navidrome-dialog", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.navidrome_dialog:
        # main_dialog() already sys.exit(0)/(1)s and prints the one line the route expects.
        set_navidrome_credentials.main_dialog()
    elif args.selftest:
        _selftest()
    else:
        # Open the app in the default browser shortly after the server starts - a double-clicked
        # exe has no console someone's watching for a "running on http://..." line to copy/paste.
        url = f"http://127.0.0.1:{args.port}"
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        # 127.0.0.1 only - this shells out to yt-dlp/claude and manages a local file library,
        # never expose it to the LAN.
        app.run(host="127.0.0.1", port=args.port, debug=False, threaded=True)
