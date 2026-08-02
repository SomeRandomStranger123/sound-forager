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
# --dialog shows the same prompts in a native Tkinter window instead of the
# console - webapp.py's Settings page spawns this as a blocking subprocess so
# the password can be entered from the UI without ever passing through the
# browser (see confirm_run_params.py for the same "local GUI dialog, blocking
# subprocess call" pattern). Prints one confirmation/cancellation line to
# stdout and exits 0 on save, 1 on cancel/close/blank field.
#
#     python set_navidrome_credentials.py --dialog
#
# After running, open a new terminal (or restart Claude Code / the web app) so
# the new NAVIDROME_URL / NAVIDROME_USER environment variables are picked up -
# existing processes won't see them until then.

# Import necessary modules
import argparse
import getpass
import sys
import tkinter as tk
from tkinter import ttk

import keyring

from config import _setx

SERVICE_NAME = "navidrome"  # Service name keyring stores the password under.


# Save the password to Windows Credential Manager and the URL/username as env vars.
def _save(url, username, password):
    keyring.set_password(SERVICE_NAME, username, password)
    _setx("NAVIDROME_URL", url)
    _setx("NAVIDROME_USER", username)


# Prompt for the URL/username/password at the console and save them.
def main():
    # Prompt the user for all three credential fields.
    url = input("Navidrome URL (e.g. http://192.168.1.50:4533): ").strip()
    username = input("Navidrome username: ").strip()
    password = getpass.getpass("Navidrome password (hidden): ")

    # Bail out if anything was left blank - don't save a partial credential set.
    if not url or not username or not password:
        print("All three fields are required. Nothing was saved.")
        sys.exit(1)

    _save(url, username, password)

    # Confirm what was saved and where.
    print("\nSaved:")
    print(f"  - password -> Windows Credential Manager (service={SERVICE_NAME!r}, user={username!r})")
    print(f"  - NAVIDROME_URL, NAVIDROME_USER -> persistent user environment variables")
    print("\nOpen a new terminal (or restart Claude Code) before running navidrome_top.py.")


# Same three-field prompt as main(), but as a native Tkinter dialog instead of the console - for
# webapp.py's Settings page to spawn as a blocking subprocess. Prints one line and exits 0/1
# instead of the multi-line confirmation main() prints, since the caller just flashes stdout.
def main_dialog():
    saved = {"ok": False}  # flipped to True only on a clean Save with all three fields filled

    # Build the dialog window and its padded content frame, same visual weight as
    # confirm_run_params.py's dialog.
    root = tk.Tk()
    root.title("Music Pipeline - Navidrome Credentials")
    root.resizable(False, False)

    frame = ttk.Frame(root, padding=16)
    frame.grid()

    row = 0  # Next free grid row - incremented after every widget placed below.

    # breach: URL/Username sit right above the masked Password field with nothing to distinguish
    # them - a fat-fingered paste (e.g. a password manager's autofill landing one field high) would
    # put a real secret into an unmasked field. Spell out which field is actually hidden.
    ttk.Label(
        frame, text="Only Password is hidden - don't paste a secret into URL or Username.",
        foreground="#555",
    ).grid(column=0, row=row, sticky="w", pady=(0, 8))
    row += 1

    ttk.Label(frame, text="Navidrome URL (e.g. http://192.168.1.50:4533):").grid(column=0, row=row, sticky="w")
    row += 1
    url_var = tk.StringVar()
    url_entry = ttk.Entry(frame, textvariable=url_var, width=40)
    url_entry.grid(column=0, row=row, sticky="w", pady=(0, 12))
    row += 1

    ttk.Label(frame, text="Username:").grid(column=0, row=row, sticky="w")
    row += 1
    username_var = tk.StringVar()
    ttk.Entry(frame, textvariable=username_var, width=40).grid(column=0, row=row, sticky="w", pady=(0, 12))
    row += 1

    ttk.Label(frame, text="Password:").grid(column=0, row=row, sticky="w")
    row += 1
    password_var = tk.StringVar()
    ttk.Entry(frame, textvariable=password_var, width=40, show="*").grid(column=0, row=row, sticky="w", pady=(0, 12))
    row += 1

    # Inline error label - blank until a blank-field submit needs to show one.
    error_var = tk.StringVar(value="")
    ttk.Label(frame, textvariable=error_var, foreground="red").grid(column=0, row=row, columnspan=2, sticky="w")
    row += 1

    # Validate all three fields are filled, save, and close the window - mirrors main()'s guard.
    # warden: _save does keyring.set_password() then two _setx() calls - if a _setx fails partway
    # (e.g. Windows' ~1024-char limit) the password is already in Credential Manager but the window
    # would previously just close as if nothing happened, which then flashes a misleading "nothing
    # was saved" back on the Settings page. Catch it and say so instead of hiding the failure.
    def on_save():
        url = url_var.get().strip()
        username = username_var.get().strip()
        password = password_var.get()
        if not url or not username or not password:
            error_var.set("All three fields are required.")
            return
        try:
            _save(url, username, password)
        except Exception as e:
            error_var.set(f"Save failed: {e}")
            return
        saved["ok"] = True
        saved["username"] = username
        root.destroy()

    button_row = ttk.Frame(frame)
    button_row.grid(column=0, row=row, columnspan=2, pady=(4, 0), sticky="w")
    ttk.Button(button_row, text="Save", command=on_save).grid(column=0, row=0, sticky="w")
    ttk.Button(button_row, text="Cancel", command=root.destroy).grid(column=1, row=0, padx=(8, 0), sticky="w")

    url_entry.focus()
    root.mainloop()

    # Print one confirmation/cancellation line and exit 0 (saved) or 1 (cancelled/blank).
    if saved["ok"]:
        print(f"Saved Navidrome credentials for user {saved['username']!r}.")
        sys.exit(0)
    print("Navidrome setup cancelled. Nothing was saved.")
    sys.exit(1)


# Entry point - console prompts by default, or the Tkinter dialog with --dialog.
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dialog", action="store_true", help="show a Tkinter dialog instead of console prompts")
    args = parser.parse_args()
    if args.dialog:
        main_dialog()
    else:
        main()
