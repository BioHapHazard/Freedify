#!/bin/bash
# Stops and removes Freedify's background services on macOS.
# Leaves your music (Google Drive), downloads, slskd settings and .env untouched.
set -u
UID_NUM="$(id -u)"
for label in com.freedify.server com.freedify.library com.freedify.slskd; do
    launchctl bootout "gui/$UID_NUM/$label" >/dev/null 2>&1 && echo "stopped $label"
    rm -f "$HOME/Library/LaunchAgents/$label.plist"
done
LIBRARY="${FREEDIFY_LIBRARY:-$HOME/FreedifyLibrary}"
if mount | grep -q " on $LIBRARY "; then
    diskutil umount force "$LIBRARY" >/dev/null 2>&1 && echo "unmounted $LIBRARY"
fi
echo "Done. To remove the tools too: rm -rf ~/.freedify ~/.local/share/slskd"
