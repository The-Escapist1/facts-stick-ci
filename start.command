#!/bin/bash
# ==============================================================================
#  start.command - macOS launcher for the facts. offline assistant
#
#  Double-click this file in Finder. It starts kiwix-serve (offline Wikipedia)
#  and llama-server (the model) on free ports, opens the chat page in your
#  browser, and stops both when it exits.
#  No admin rights. Nothing is installed. Nothing is written outside this drive.
#
#  Usage:  double-click, or:  bash start.command
#          bash start.command --probe     print the resolved paths and exit
# ==============================================================================
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE" || { echo "Cannot enter $HERE"; exit 1; }

# The drive may carry the quarantine flag from the download. Clear it, quietly.
xattr -dr com.apple.quarantine "$HERE" 2>/dev/null

PY=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
        if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
            PY="$cand"
            break
        fi
    fi
done

if [ -z "$PY" ]; then
    echo
    echo "  Python 3.8 or newer was not found on this computer."
    echo "  Install it from python.org (or: xcode-select --install), then try again."
    echo "  Nothing was installed and nothing was changed by this launcher."
    echo
    read -n 1 -s -r -p "  Press any key to close."
    exit 3
fi

"$PY" "$HERE/server.py" "$@"
RC=$?

if [ "$RC" -ne 0 ]; then
    echo
    echo "  The assistant stopped with code $RC. Common causes:"
    echo "   - Gatekeeper blocked bin/macos-arm64/kiwix-serve or llama-server"
    echo "     (System Settings > Privacy & Security > Allow Anyway)"
    echo "   - the model file is missing from models/"
    echo "   - no .zim file in wiki/zim/"
    echo
    read -n 1 -s -r -p "  Press any key to close."
fi
exit "$RC"
