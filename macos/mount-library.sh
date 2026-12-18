#!/bin/bash
# Mounts the Google Drive library folder with rclone's NFS mount (no macFUSE needed).
# Run by launchd (com.freedify.library); configured by macos/install.sh.
set -u
: "${RCLONE:?RCLONE not set}" "${REMOTE:?REMOTE not set}" "${DRIVE_FOLDER:?DRIVE_FOLDER not set}"
: "${LIBRARY:?LIBRARY not set}" "${CACHE_LIMIT:=15G}"

mkdir -p "$LIBRARY"

# A crash can leave a dead mount behind, which would stop rclone mounting again.
if mount | grep -q " on $LIBRARY "; then
    echo "Clearing stale mount at $LIBRARY"
    diskutil umount force "$LIBRARY" >/dev/null 2>&1 || umount -f "$LIBRARY" 2>/dev/null || true
fi

echo "Mounting $REMOTE:$DRIVE_FOLDER at $LIBRARY (local cache limit $CACHE_LIMIT)"
exec "$RCLONE" nfsmount "$REMOTE:$DRIVE_FOLDER" "$LIBRARY" \
    --vfs-cache-mode full \
    --vfs-cache-max-size "$CACHE_LIMIT" \
    --vfs-cache-max-age 720h \
    --dir-cache-time 72h \
    --vfs-read-chunk-size 32M \
    --log-level INFO
