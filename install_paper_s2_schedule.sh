#!/usr/bin/env bash
# Auto-start for S2 paper trading: a macOS launchd job that runs ./run_paper_s2.sh every
# weekday at 08:50 ET (converted to this Mac's time zone). run_paper_s2.sh skips market
# holidays and ends by itself after the close, so nothing needs a Ctrl-C.
#   ./install_paper_s2_schedule.sh               install (FEED and BROKER as set now, default iex / alpaca)
#   FEED=sip ./install_paper_s2_schedule.sh      SIP bars (Alpaca's paid live data)
#   ./install_paper_s2_schedule.sh --uninstall   remove it
# The Mac must be awake at that time (launchd runs a missed job when it wakes, but after
# 09:30 ET S2 has missed its opening range and won't trade that day). caffeinate keeps it
# awake while the session runs; a closed lid on battery still sleeps.
set -euo pipefail
cd "$(dirname "$0")"
LABEL=com.daytrader.paper-s2
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "removed $LABEL"
  exit 0
fi

FEED=${FEED:-iex}
BROKER=${BROKER:-alpaca}
REPO=$(pwd)
# 08:50 ET in local time (US zones all change clocks on the same dates, so the offset holds)
read -r HOUR MINUTE < <(.venv/bin/python -c '
from datetime import datetime, time
from zoneinfo import ZoneInfo
et = datetime.combine(datetime.now(ZoneInfo("America/New_York")).date(), time(8, 50), ZoneInfo("America/New_York"))
local = et.astimezone()
print(local.hour, local.minute)')

days=""
for weekday in 1 2 3 4 5; do
  days+="<dict><key>Weekday</key><integer>$weekday</integer><key>Hour</key><integer>$HOUR</integer><key>Minute</key><integer>$MINUTE</integer></dict>"
done

mkdir -p "$(dirname "$PLIST")" results
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>ProgramArguments</key>
  <array><string>/usr/bin/caffeinate</string><string>-i</string><string>$REPO/run_paper_s2.sh</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>FEED</key><string>$FEED</string><key>BROKER</key><string>$BROKER</string>
        <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StartCalendarInterval</key><array>$days</array>
  <key>StandardOutPath</key><string>$REPO/results/launchd_paper_s2.log</string>
  <key>StandardErrorPath</key><string>$REPO/results/launchd_paper_s2.log</string>
</dict>
</plist>
PLIST
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
printf 'installed %s: weekdays at %02d:%02d local (08:50 ET), FEED=%s BROKER=%s\n' "$LABEL" "$HOUR" "$MINUTE" "$FEED" "$BROKER"
echo "log: $REPO/results/launchd_paper_s2.log; session log: results/paper_s2_${BROKER}_$FEED.log"
echo "run it now to test: launchctl kickstart gui/$(id -u)/$LABEL"
