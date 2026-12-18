#!/bin/bash
# Starts Freedify once the Google Drive library is mounted.
# Run by launchd (com.freedify.server); configured by macos/install.sh.
cd "$(dirname "$0")/.." || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
LIBRARY="${LIBRARY:-$HOME/FreedifyLibrary}"

# Never start before the mount is up: writing into the bare folder would put the
# library on the laptop's disk, hidden underneath the mount once it appears.
until mount | grep -q " on $LIBRARY "; do
    echo "Waiting for $LIBRARY to be mounted..."
    sleep 10
done

exec ./.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --timeout-keep-alive 120
