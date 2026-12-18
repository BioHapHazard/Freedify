#!/bin/bash
# Freedify + Soulseek installer for macOS (Apple Silicon or Intel).
#
# Sets up, and starts at every login:
#   - slskd        (Soulseek client, nothing shared)       ~/.freedify/slskd
#   - rclone mount (Google Drive folder as the library)    ~/FreedifyLibrary
#   - Freedify     (http://localhost:8000)
#
# Safe to re-run: finished steps are skipped. See SOULSEEK_SETUP.md.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TOOLS="$HOME/.freedify"
BIN="$TOOLS/bin"
SLSKD_DIR="$TOOLS/slskd"
SLSKD_APP_DIR="$HOME/.local/share/slskd"
DOWNLOADS="$HOME/slskd-downloads"
LIBRARY="${FREEDIFY_LIBRARY:-$HOME/FreedifyLibrary}"
REMOTE="${FREEDIFY_REMOTE:-gdrive}"
DRIVE_FOLDER="${FREEDIFY_DRIVE_FOLDER:-Freedify}"
CACHE_LIMIT="${FREEDIFY_CACHE_LIMIT:-15G}"
AGENTS="$HOME/Library/LaunchAgents"
LOGS="$HOME/Library/Logs/Freedify"
UID_NUM="$(id -u)"

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
ok()   { printf '    %s\n' "$*"; }
die()  { printf '\n\033[31mError:\033[0m %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
step "Checking this Mac"
[ "$(uname -s)" = "Darwin" ] || die "This installer is for macOS."
case "$REPO_DIR" in
    "$HOME/Documents"*|"$HOME/Desktop"*|"$HOME/Downloads"*)
        die "Move the Freedify folder out of Documents/Desktop/Downloads (e.g. to ~/Freedify).
macOS blocks background services from reading those folders." ;;
esac
case "$(uname -m)" in
    arm64)  SLSKD_ARCH="osx-arm64"; RCLONE_ARCH="osx-arm64" ;;
    x86_64) SLSKD_ARCH="osx-x64";   RCLONE_ARCH="osx-amd64" ;;
    *) die "Unsupported CPU: $(uname -m)" ;;
esac
ok "CPU: $(uname -m)"

PY=""
for cand in python3.13 python3.12 python3.11 python3.14 python3; do
    if command -v "$cand" >/dev/null 2>&1 &&
       "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        PY="$(command -v "$cand")"; break
    fi
done
[ -n "$PY" ] || die "Python 3.10+ not found. Install it with:  brew install python@3.13"
ok "Python: $PY ($("$PY" -V 2>&1))"

FFMPEG="$(command -v ffmpeg || true)"
[ -n "$FFMPEG" ] || die "ffmpeg not found. Install it with:  brew install ffmpeg"
ok "ffmpeg: $FFMPEG"

mkdir -p "$BIN" "$SLSKD_DIR" "$SLSKD_APP_DIR" "$DOWNLOADS" "$LIBRARY" "$AGENTS" "$LOGS"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ---------------------------------------------------------------------------
step "rclone (Google Drive mount)"
if [ -x "$BIN/rclone" ]; then
    ok "already installed: $("$BIN/rclone" version 2>/dev/null | head -1)"
else
    # The Homebrew build of rclone can't mount, so use the official binary.
    curl -fsSL -o "$TMP/rclone.zip" "https://downloads.rclone.org/rclone-current-$RCLONE_ARCH.zip"
    unzip -q "$TMP/rclone.zip" -d "$TMP/rclone"
    cp "$TMP"/rclone/rclone-*/rclone "$BIN/rclone"
    chmod 755 "$BIN/rclone"
    ok "installed $("$BIN/rclone" version 2>/dev/null | head -1)"
fi

# ---------------------------------------------------------------------------
step "slskd (Soulseek client)"
if [ -x "$SLSKD_DIR/slskd" ]; then
    ok "already installed in $SLSKD_DIR"
else
    URL="$(curl -fsSL https://api.github.com/repos/slskd/slskd/releases/latest |
           grep -o "https://[^\"]*-$SLSKD_ARCH\.zip" | head -1 || true)"
    [ -n "$URL" ] || die "Couldn't find the latest slskd $SLSKD_ARCH release on GitHub."
    curl -fsSL -o "$TMP/slskd.zip" "$URL"
    unzip -q -o "$TMP/slskd.zip" -d "$SLSKD_DIR"
    chmod 755 "$SLSKD_DIR/slskd"
    ok "installed $(basename "$URL" .zip)"
fi
# Downloaded with curl, so there's no quarantine flag, but clear it in case the zip
# came from a browser. Apple Silicon only runs signed code: ad-hoc sign if needed.
xattr -dr com.apple.quarantine "$SLSKD_DIR" 2>/dev/null || true
for f in "$SLSKD_DIR/slskd" "$SLSKD_DIR"/*.dylib; do
    [ -f "$f" ] || continue
    codesign -v "$f" >/dev/null 2>&1 || codesign --force -s - "$f" >/dev/null 2>&1 || true
done

# ---------------------------------------------------------------------------
step "slskd settings"
SLSKD_YML="$SLSKD_APP_DIR/slskd.yml"
KEY_FILE="$TOOLS/api_key"
yaml_quote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/''/g")"; }

if [ -f "$SLSKD_YML" ] && grep -q "freedify:" "$SLSKD_YML"; then
    ok "keeping existing $SLSKD_YML"
    [ -f "$KEY_FILE" ] || die "$SLSKD_YML exists but $KEY_FILE is missing. Delete $SLSKD_YML and re-run."
else
    echo "    Pick a NEW Soulseek username and password (Soulseek creates the account"
    echo "    the first time it logs in; if the name is taken, login fails — pick another)."
    SLSK_USER=""
    while [ -z "$SLSK_USER" ]; do read -r -p "    Soulseek username: " SLSK_USER; done
    SLSK_PASS=""
    while [ -z "$SLSK_PASS" ]; do read -r -s -p "    Soulseek password: " SLSK_PASS; echo; done
    API_KEY="$(openssl rand -hex 24)"
    WEB_PASS="$(openssl rand -hex 8)"
    printf '%s' "$API_KEY" > "$KEY_FILE"
    chmod 600 "$KEY_FILE"
    if [ -f "$SLSKD_YML" ]; then mv "$SLSKD_YML" "$SLSKD_YML.bak"; ok "old config saved as slskd.yml.bak"; fi
    cat > "$SLSKD_YML" <<EOF
# Written by Freedify's macos/install.sh
directories:
  downloads: $(yaml_quote "$DOWNLOADS")
shares:
  directories: []          # nothing is shared
web:
  port: 5030
  ip_address: 127.0.0.1    # web UI / API only reachable from this Mac
  https:
    disabled: true
  authentication:
    username: admin
    password: $(yaml_quote "$WEB_PASS")
    api_keys:
      freedify:
        key: $(yaml_quote "$API_KEY")
        role: readwrite
        cidr: 127.0.0.1/32,::1/128
soulseek:
  username: $(yaml_quote "$SLSK_USER")
  password: $(yaml_quote "$SLSK_PASS")
  listen_port: 50300
EOF
    chmod 600 "$SLSKD_YML"
    ok "wrote $SLSKD_YML"
    ok "slskd web UI: http://127.0.0.1:5030  (login: admin / $WEB_PASS)"
fi
API_KEY="$(cat "$KEY_FILE")"

# ---------------------------------------------------------------------------
step "Google Drive"
if "$BIN/rclone" listremotes 2>/dev/null | grep -qx "$REMOTE:"; then
    ok "rclone remote '$REMOTE' already set up"
else
    echo "    A browser window will open: sign in to the Google account with your storage."
    echo "    (rclone only gets access to files it creates itself.)"
    "$BIN/rclone" config create "$REMOTE" drive scope=drive.file
    ok "connected"
fi
"$BIN/rclone" mkdir "$REMOTE:$DRIVE_FOLDER"
ok "library folder: Google Drive/$DRIVE_FOLDER"

# ---------------------------------------------------------------------------
step "Freedify (Python packages — this can take a few minutes the first time)"
if [ ! -x "$REPO_DIR/.venv/bin/python" ]; then
    "$PY" -m venv "$REPO_DIR/.venv"
fi
"$REPO_DIR/.venv/bin/python" -m pip install -q --upgrade pip
"$REPO_DIR/.venv/bin/python" -m pip install -q -r "$REPO_DIR/app/requirements.txt"
ok "packages installed"

ENV_FILE="$REPO_DIR/.env"
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"
# KEY=VALUE pairs; a leading '?' only sets the key if it isn't already there.
"$REPO_DIR/.venv/bin/python" - "$ENV_FILE" \
    "SLSKD_URL=http://127.0.0.1:5030" \
    "SLSKD_API_KEY=$API_KEY" \
    "SLSKD_DOWNLOADS_DIR=$DOWNLOADS" \
    "CACHE_DIR=$LIBRARY" \
    "LIBRARY_MODE=true" \
    "FFMPEG_PATH=$FFMPEG" \
    "?SOULSEEK_MODE=only" <<'PYEOF'
import sys, re
path, pairs = sys.argv[1], sys.argv[2:]
lines = open(path, encoding="utf-8").read().splitlines()
for pair in pairs:
    only_if_missing = pair.startswith("?")
    key, value = pair.lstrip("?").split("=", 1)
    pat = re.compile(rf"^\s*{re.escape(key)}\s*=")
    idx = next((i for i, l in enumerate(lines) if pat.match(l)), None)
    if idx is None:
        lines.append(f"{key}={value}")
    elif not only_if_missing:
        lines[idx] = f"{key}={value}"
open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
PYEOF
ok "updated $ENV_FILE"

# ---------------------------------------------------------------------------
step "Background services (start at login, restart if they stop)"
xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

write_agent() {  # label, logname, workdir, env (KEY=VAL;...), program args...
    local label="$1" logname="$2" workdir="$3" env="$4"; shift 4
    local plist="$AGENTS/$label.plist" args="" envxml="" kv
    for a in "$@"; do args="$args        <string>$(xml_escape "$a")</string>
"; done
    local IFS=';'
    for kv in $env; do
        [ -n "$kv" ] || continue
        envxml="$envxml        <key>$(xml_escape "${kv%%=*}")</key><string>$(xml_escape "${kv#*=}")</string>
"
    done
    unset IFS
    cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$label</string>
    <key>ProgramArguments</key>
    <array>
$args    </array>
    <key>WorkingDirectory</key><string>$(xml_escape "$workdir")</string>
    <key>EnvironmentVariables</key>
    <dict>
$envxml    </dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ThrottleInterval</key><integer>30</integer>
    <key>StandardOutPath</key><string>$(xml_escape "$LOGS/$logname.log")</string>
    <key>StandardErrorPath</key><string>$(xml_escape "$LOGS/$logname.log")</string>
</dict>
</plist>
EOF
    launchctl bootout "gui/$UID_NUM/$label" >/dev/null 2>&1 || true
    launchctl bootstrap "gui/$UID_NUM" "$plist"
    ok "$label running (log: $LOGS/$logname.log)"
}

write_agent com.freedify.slskd slskd "$SLSKD_DIR" "APP_DIR=$SLSKD_APP_DIR" \
    "$SLSKD_DIR/slskd"
write_agent com.freedify.library library "$HOME" \
    "RCLONE=$BIN/rclone;REMOTE=$REMOTE;DRIVE_FOLDER=$DRIVE_FOLDER;LIBRARY=$LIBRARY;CACHE_LIMIT=$CACHE_LIMIT" \
    /bin/bash "$REPO_DIR/macos/mount-library.sh"
write_agent com.freedify.server freedify "$REPO_DIR" "LIBRARY=$LIBRARY" \
    /bin/bash "$REPO_DIR/macos/start-freedify.sh"

# ---------------------------------------------------------------------------
step "Checking it works"
HEALTH=""
for _ in $(seq 1 30); do
    HEALTH="$(curl -fsS http://127.0.0.1:8000/api/soulseek/health 2>/dev/null || true)"
    case "$HEALTH" in *'"logged_in":true'*) break ;; esac
    sleep 4
done
case "$HEALTH" in
    *'"logged_in":true'*) ok "Freedify is up and slskd is logged in to Soulseek." ;;
    *'"reachable":true'*) ok "Freedify is up, but slskd isn't logged in to Soulseek yet."
                          ok "Check http://127.0.0.1:5030 — the username may be taken (edit $SLSKD_YML, then"
                          ok "run: launchctl kickstart -k gui/$UID_NUM/com.freedify.slskd)" ;;
    "") ok "Freedify didn't answer yet. Check the logs in $LOGS" ;;
    *)  ok "Health: $HEALTH" ;;
esac

cat <<EOF

Done. Open http://localhost:8000
  - From your phone: install Tailscale on both devices, then open http://<this-mac's-name>:8000
  - If macOS asks whether slskd or python may accept incoming connections, click Allow.
  - Keep the Mac awake: see "Keep the Mac awake" in SOULSEEK_SETUP.md.
EOF
