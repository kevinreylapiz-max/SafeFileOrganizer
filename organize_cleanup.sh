#!/bin/sh
# SafeFileOrganizer v0.1 -- POSIX launcher (dry-run only).
# Tested on Windows only; Linux/macOS UNTESTED (Q1).
# SAFECLI-R3, SAFECLI-R7, SC-08: this launcher never passes --apply or
# --yes, never elevates privileges, never installs packages, and never
# modifies system settings. It only runs a dry-run.
# If this file has Windows line endings on a POSIX host, run dos2unix first.

set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
APP="$SCRIPT_DIR/organize_cleanup.py"

if [ ! -f "$APP" ]; then
    echo "ERROR: organize_cleanup.py not found next to this launcher." >&2
    echo "Expected: $APP" >&2
    exit 2
fi

PYEXE=
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
        if "$cand" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)' >/dev/null 2>&1; then
            PYEXE="$cand"
            break
        fi
    fi
done

if [ -z "$PYEXE" ]; then
    echo "ERROR: Python 3.10 or later is required." >&2
    exit 2
fi

echo "Running SafeFileOrganizer dry-run..."
echo
"$PYEXE" "$APP"
RC=$?
echo
echo "Exit code: $RC"
exit "$RC"