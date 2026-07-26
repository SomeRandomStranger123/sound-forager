# Confirm Run Parameters
# SomeRandomStranger123
# 7/26/2026
# GUI dialog for Phase 0.5 of the music pipeline - confirms whether this is
# an existing or new/empty library (and, if new, seed genres/artists to use in
# place of owned-library context), the total final track count, how many raw
# candidates to grab before filtering, and which of the 7 recommendation types
# to run this pass.
#
# Prints one line of JSON to stdout and exits 0 on Confirm, 1 on Cancel/close.
#
#     python confirm_run_params.py --count 20 --grab 40 --exclude wildcard-trending

# Import necessary modules
import argparse
import json
import sys
import tkinter as tk
from tkinter import ttk

# The 7 recommendation types Phase 1 can spawn, in the order they're shown/checked.
TYPES = [
    ("owned-taste", "Owned-taste"),
    ("most-played", "Most-played"),
    ("wildcard-adjacent-genres", "Wildcard: adjacent/neighboring genres"),
    ("wildcard-deep-cuts", "Wildcard: deep cuts / B-sides"),
    ("wildcard-influencer-adjacent", "Wildcard: influencer/adjacent artists"),
    ("wildcard-trending", "Wildcard: currently trending"),
    ("wildcard-different-era", "Wildcard: different era/decade"),
]

FINAL_COUNT_CAP = 200  # Highest allowed value for the "total final count" field.
GRAB_COUNT_CAP = 300   # Highest allowed value for the "amount to grab" field.


# Cap a pre-fill value at `cap`, or pass through None unchanged.
def clamp(value, cap):
    if value is None:
        return None
    return min(value, cap)


# Build the CLI arg parser shared by the real dialog and --selftest.
def _build_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--count", type=int, default=None, help="total final count")
    parser.add_argument("--grab", type=int, default=None, help="raw candidates to grab")
    parser.add_argument("--exclude", nargs="*", default=[], choices=[k for k, _ in TYPES])
    parser.add_argument(
        "--new-library", action="store_true", help="pre-select new/empty library"
    )
    parser.add_argument("--seed", default="", help="pre-filled seed genres/artists")
    return parser


# Parse CLI args, show the confirm dialog, and print the resulting JSON decision.
def main(args):
    # Pre-fill values may come from parsing free-text - clamp instead of
    # crashing so a too-large number in the request just lands at the cap.
    prefill_count = clamp(args.count, FINAL_COUNT_CAP)
    prefill_grab = clamp(args.grab, GRAB_COUNT_CAP)

    result = {"cancelled": True}  # Overwritten on Confirm; stays cancelled on Cancel/close.

    # Build the dialog window and its padded content frame.
    root = tk.Tk()
    root.title("Music Pipeline - Confirm Run Parameters")
    root.resizable(False, False)

    frame = ttk.Frame(root, padding=16)
    frame.grid()

    # Validation callback that only lets digit keystrokes through a numeric entry.
    digits_only = (root.register(lambda s: s == "" or s.isdigit()), "%P")

    row = 0  # Next free grid row - incremented after every widget placed below.

    # Library-status question: existing library, or new/empty seeded by taste text.
    ttk.Label(frame, text="Library status:").grid(
        column=0, row=row, columnspan=2, sticky="w"
    )
    row += 1
    library_mode_var = tk.StringVar(value="new" if args.new_library else "existing")
    ttk.Radiobutton(
        frame, text="Existing library", variable=library_mode_var, value="existing"
    ).grid(column=0, row=row, sticky="w")
    ttk.Radiobutton(
        frame, text="New / empty library", variable=library_mode_var, value="new"
    ).grid(column=1, row=row, sticky="w")
    row += 1

    # Seed genres/artists field - only meaningful (and only enabled) in new-library mode.
    ttk.Label(
        frame,
        text="Seed genres/artists you like (used instead of your library when new):",
    ).grid(column=0, row=row, columnspan=2, sticky="w")
    row += 1
    seed_var = tk.StringVar(value=args.seed)
    seed_entry = ttk.Entry(frame, textvariable=seed_var, width=40)
    seed_entry.grid(column=0, row=row, columnspan=2, sticky="w", pady=(0, 12))
    row += 1

    # Enable the seed field only while "New / empty library" is selected.
    def sync_seed_entry_state(*_):
        seed_entry.configure(
            state="normal" if library_mode_var.get() == "new" else "disabled"
        )

    library_mode_var.trace_add("write", sync_seed_entry_state)
    sync_seed_entry_state()

    # Total final count field - digits-only, capped, blank means open-ended.
    ttk.Label(
        frame, text=f"Total final count (blank = open-ended, max {FINAL_COUNT_CAP}):"
    ).grid(column=0, row=row, columnspan=2, sticky="w")
    row += 1
    count_var = tk.StringVar(value=str(prefill_count) if prefill_count else "")
    count_entry = ttk.Entry(
        frame, textvariable=count_var, width=10, validate="key", validatecommand=digits_only
    )
    count_entry.grid(column=0, row=row, sticky="w", pady=(0, 12))
    row += 1

    # Amount-to-grab field - digits-only, capped, blank means Phase 1 estimates it.
    ttk.Label(
        frame,
        text=f"Amount of songs to grab (blank = automatic, max {GRAB_COUNT_CAP}):",
    ).grid(column=0, row=row, columnspan=2, sticky="w")
    row += 1
    grab_var = tk.StringVar(value=str(prefill_grab) if prefill_grab else "")
    grab_entry = ttk.Entry(
        frame, textvariable=grab_var, width=10, validate="key", validatecommand=digits_only
    )
    grab_entry.grid(column=0, row=row, sticky="w", pady=(0, 12))
    row += 1

    # Recommendation-type checkboxes - all checked by default, minus anything --exclude named.
    ttk.Label(frame, text="Recommendation types to include this run:").grid(
        column=0, row=row, columnspan=2, sticky="w"
    )
    row += 1

    check_vars = {}
    for key, label in TYPES:
        var = tk.BooleanVar(value=key not in args.exclude)
        check_vars[key] = var
        ttk.Checkbutton(frame, text=label, variable=var).grid(
            column=0, row=row, columnspan=2, sticky="w"
        )
        row += 1

    # Inline error label - blank until a validation problem needs to show one.
    error_var = tk.StringVar(value="")
    ttk.Label(frame, textvariable=error_var, foreground="red").grid(
        column=0, row=row, columnspan=2, sticky="w"
    )
    error_row = row
    row += 1

    # Parse one numeric field's text against its cap, setting the shared error label on failure.
    def parse_capped(raw, cap, field_label):
        raw = raw.strip()
        # Blank means "not set" (open-ended/automatic), not zero.
        if not raw:
            return True, None
        value = int(raw)  # digits-only entry guarantees this won't raise
        # Treat a stray 0 the same as blank rather than a real cap violation.
        if value <= 0:
            return True, None
        # Reject and report anything over the field's cap.
        if value > cap:
            error_var.set(f"{field_label} can't be more than {cap}.")
            return False, None
        return True, value

    # Validate every field and, if clean, populate `result` and close the dialog.
    def on_confirm():
        # Validate both numeric fields against their caps first.
        ok_count, count = parse_capped(count_var.get(), FINAL_COUNT_CAP, "Total final count")
        if not ok_count:
            return
        ok_grab, grab = parse_capped(grab_var.get(), GRAB_COUNT_CAP, "Amount to grab")
        if not ok_grab:
            return
        # Reject a final count that would exceed the grab count, when both are set.
        if count is not None and grab is not None and count > grab:
            error_var.set("Total final count can't be more than amount to grab.")
            return
        # Require at least one recommendation type to be checked.
        included = [key for key, var in check_vars.items() if var.get()]
        if not included:
            error_var.set("Select at least one recommendation type.")
            return
        # Require seed text whenever a new/empty library has nothing else to seed from.
        library_mode = library_mode_var.get()
        seed_taste = seed_var.get().strip()
        if library_mode == "new" and not seed_taste:
            error_var.set("Enter a few genres or artists you like to seed recommendations.")
            return
        # Everything checked out - record the confirmed choices and close the window.
        result.clear()
        result.update(
            {
                "cancelled": False,
                "desired_count": count,
                "grab_count": grab,
                "included_types": included,
                "library_mode": library_mode,
                "seed_taste": seed_taste if library_mode == "new" else None,
            }
        )
        root.destroy()

    # Confirm/Cancel buttons - Cancel (and closing the window) just leaves `result` cancelled.
    ttk.Button(frame, text="Confirm", command=on_confirm).grid(
        column=0, row=row, pady=(12, 0), sticky="w"
    )
    ttk.Button(frame, text="Cancel", command=root.destroy).grid(
        column=1, row=row, pady=(12, 0), sticky="w"
    )

    # Focus the first field and block until the user confirms, cancels, or closes the window.
    count_entry.focus()
    root.mainloop()

    # Print the decision as one line of JSON and exit 0 (confirmed) or 1 (cancelled).
    print(json.dumps(result))
    sys.exit(0 if not result.get("cancelled") else 1)


# Run a handful of quick checks on the pure clamp logic.
def _selftest():
    # Check that a value under the cap passes through unchanged.
    assert clamp(150, FINAL_COUNT_CAP) == 150
    # Check that a value over the cap gets clamped down to it.
    assert clamp(9999, FINAL_COUNT_CAP) == FINAL_COUNT_CAP
    # Check that None (nothing parsed) stays None instead of becoming the cap.
    assert clamp(None, FINAL_COUNT_CAP) is None
    print("All self-tests passed.")


# Entry point - parse CLI args and either run the self-test or show the real dialog.
if __name__ == "__main__":
    args = _build_parser().parse_args()
    if args.selftest:
        _selftest()
    else:
        main(args)
