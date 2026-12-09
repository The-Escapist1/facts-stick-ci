#!/usr/bin/env bash
# ==============================================================================
#  start.sh - Linux launcher for the facts. offline assistant
#
#  Starts kiwix-serve (offline Wikipedia) and llama-server (the model) on free
#  ports, opens the chat page in your browser, and stops both when it exits.
#  No admin rights. Nothing is installed. Nothing is written outside this drive.
#
#  Usage:  bash start.sh              normal start (or ./start.sh after chmod +x)
#          bash start.sh --probe      print the resolved paths and exit
# ==============================================================================
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE" || { echo "Cannot enter $HERE"; exit 1; }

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
    echo "  Install it with your package manager (sudo apt install python3,"
    echo "  sudo dnf install python3) and run this file again."
    echo "  Nothing was installed and nothing was changed by this launcher."
    echo
    exit 3
fi

# Some file managers run .sh from another directory; the script fixes that above.
"$PY" "$HERE/server.py" "$@"
RC=$?

if [ "$RC" -ne 0 ]; then
    echo
    echo "  The assistant stopped with code $RC. Common causes:"
    echo "   - bin/$("$PY" -c 'import sys;print("windows" if sys.platform.startswith("win") else "macos-arm64" if sys.platform=="darwin" else "linux")')/kiwix-serve or llama-server missing"
    echo "   - the model file is missing from models/"
    echo "   - no .zim file in wiki/zim/"
    echo
fi
exit "$RC"
