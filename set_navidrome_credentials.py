# Navidrome Credential Setup
# SomeRandomStranger123
# 7/25/2026
# One-time setup: stores your Navidrome password in Windows Credential Manager
# via the `keyring` package, keyed by your Navidrome username, so no script or
# env var ever holds the password in plaintext. The URL and username aren't
# secrets, so those get saved as normal persistent Windows user environment
# variables instead.
#
# Run this yourself, in your own terminal - it prompts interactively (hidden
# password input) so the password never appears in a script, a log, or a chat
# transcript.
#
#     python set_navidrome_credentials.py
#
# After running, open a new terminal (or restart Claude Code) so the new
# NAVIDROME_URL / NAVIDROME_USER environment variables are picked up - existing
# terminal sessions won't see them until then.

# Import necessary modules
import getpass
import sys

import keyring

from config import _setx

SERVICE_NAME = "navidrome"  # Service name keyring stores the password under.


# Prompt for the URL/username/password and save them to keyring + env vars.
def main():
    # Prompt the user for all three credential fields.
    url = input("Navidrome URL (e.g. http://192.168.1.50:4533): ").strip()
    username = input("Navidrome username: ").strip()
    password = getpass.getpass("Navidrome password (hidden): ")

    # Bail out if anything was left blank - don't save a partial credential set.
    if not url or not username or not password:
        print("All three fields are required. Nothing was saved.")
        sys.exit(1)

    # Save the password to Windows Credential Manager and the rest as env vars.
    keyring.set_password(SERVICE_NAME, username, password)
    _setx("NAVIDROME_URL", url)
    _setx("NAVIDROME_USER", username)

    # Confirm what was saved and where.
    print("\nSaved:")
    print(f"  - password -> Windows Credential Manager (service={SERVICE_NAME!r}, user={username!r})")
    print(f"  - NAVIDROME_URL, NAVIDROME_USER -> persistent user environment variables")
    print("\nOpen a new terminal (or restart Claude Code) before running navidrome_top.py.")


# Entry point.
if __name__ == "__main__":
    main()
