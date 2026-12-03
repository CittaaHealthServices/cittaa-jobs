#!/bin/bash
# One-time setup on a Mac: installs the Instagram reader for Schools Leads and schedules it for 11:30 PM daily.
# Usage (from the repo folder):  bash instagram/setup_mac.sh <INGEST_KEY> [instagram-username]
set -euo pipefail
KEY="${1:-}"
IG_USER="${2:-}"
if [ -z "$KEY" ]; then echo "Usage: bash instagram/setup_mac.sh <INGEST_KEY> [instagram-username]"; exit 1; fi

REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOME_DIR="$HOME/.schools_leads"
mkdir -p "$HOME_DIR"

echo "1/4 Creating a Python environment in $HOME_DIR/venv"
PY=$(command -v python3)
"$PY" -m venv "$HOME_DIR/venv"
"$HOME_DIR/venv/bin/pip" install --quiet --upgrade pip
"$HOME_DIR/venv/bin/pip" install --quiet instaloader ocrmac requests

echo "2/4 Saving settings"
cat > "$HOME_DIR/settings.env" <<EOF
SITE_URL=https://schoolleads.cittaahealth.com
INGEST_KEY=$KEY
IG_USER=$IG_USER
EOF
chmod 600 "$HOME_DIR/settings.env"

if [ -n "$IG_USER" ]; then
  echo "3/4 Logging in to Instagram as $IG_USER (asked once; the session is saved on this Mac)"
  "$HOME_DIR/venv/bin/instaloader" --login "$IG_USER" || echo "Login skipped; it will try without logging in."
else
  echo "3/4 No Instagram login given; it will read profiles logged out"
fi

echo "4/4 Scheduling it for 11:30 PM every day"
PLIST="$HOME/Library/LaunchAgents/in.cittaa.schoolsleads.instagram.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>in.cittaa.schoolsleads.instagram</string>
  <key>ProgramArguments</key><array>
    <string>$HOME_DIR/venv/bin/python</string><string>$REPO/instagram/run_instagram.py</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>23</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>$HOME_DIR/launchd.log</string>
  <key>StandardErrorPath</key><string>$HOME_DIR/launchd.log</string>
</dict></plist>
EOF
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

echo
echo "Done. It runs every day at 11:30 PM (if the Mac was asleep, it runs when it wakes)."
echo "Run it now to test:   $HOME_DIR/venv/bin/python $REPO/instagram/run_instagram.py --only teacher_jobs_hyderabad"
echo "Log:                  $HOME_DIR/run.log"
