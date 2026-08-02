# Sandbox Verification Helper - Reusable Test Client Setup
# SomeRandomStranger123
# 8/1/2026
#
# Wraps the boilerplate steps agents have been rebuilding from scratch:
# (1) run generate_sandbox_seed.py for clean disposable data,
# (2) spin up Flask's test client against it,
# (3) guarantee cleanup/reseed afterward even if the test body raises.
#
# This is a dev/verification convenience, never imported by production code paths.
# Only usable if webapp hasn't been imported yet (env vars are read at import time).
#
# Usage:
#     from scripts.sandbox_verify import sandbox_test_client
#
#     with sandbox_test_client() as client:
#         response = client.get('/library')
#         assert response.status_code == 200

import contextlib
import os
import subprocess
import sys
from pathlib import Path


# Seed clean sandbox data, yield a ready-to-use Flask test client, and reseed back to clean
# state afterward, even if the test body raises. Requires: webapp must NOT be imported yet -
# this context manager needs to set env vars before any project modules read config at import
# time. Usage: `with sandbox_test_client() as client: resp = client.get('/library')`.
@contextlib.contextmanager
def sandbox_test_client():
    project_root = Path(__file__).parent.parent
    sandbox_root = project_root / "_sandbox_data"
    seed_script = project_root / "generate_sandbox_seed.py"

    # Reseed to ensure starting with clean state
    subprocess.run(
        [sys.executable, str(seed_script)], check=True, capture_output=True
    )

    # Save and override env vars - same pairs as generate_sandbox_seed.py and sandbox_bootstrap.py
    old_env = {}
    env_vars = [
        ("MUSIC_ROOT", ""),
        ("MUSIC_LIBRARY_DIR", "OrganizedMusic"),
        ("MUSIC_INCOMING_DIR", "Incoming"),
        ("MUSIC_TRASH_DIR", "Trash"),
        ("MUSIC_LOG_PATH", "discovery_log.csv"),
        ("MUSIC_AGENT_LOG_PATH", "agent_usage.csv"),
        ("MUSIC_AGENT_DB_PATH", "agent_usage.db"),
        ("MUSIC_DASHBOARD_PATH", "dashboard.html"),
        ("MUSIC_BLACKLIST_PATH", "blacklist.csv"),
        ("MUSIC_AGE_CACHE_PATH", "age_cache.json"),
        ("MUSIC_SIZE_LOG_PATH", "size_history.csv"),
        ("MUSIC_QUALITY_CACHE_PATH", "quality_cache.json"),
        ("MUSIC_TOP_SONGS_CACHE_PATH", "top_songs_cache.json"),
        ("MUSIC_INTEGRITY_CACHE_PATH", "integrity_cache.json"),
        ("MUSIC_DUPLICATE_CACHE_PATH", "duplicate_cache.json"),
    ]
    for name, rel in env_vars:
        old_env[name] = os.environ.get(name)
        os.environ[name] = str(sandbox_root / rel if rel else sandbox_root)

    try:
        # Import webapp now that env vars are set - config.py's module-level
        # code reads these env vars, so they must be in place before import
        import webapp

        yield webapp.app.test_client()
    finally:
        # Always restore original env vars, even if test body raised
        for name, old_val in old_env.items():
            if old_val is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old_val

        # Reseed to clean state for the next test/run
        subprocess.run(
            [sys.executable, str(seed_script)], check=True, capture_output=True
        )
