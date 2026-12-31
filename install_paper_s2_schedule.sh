#!/usr/bin/env bash
# Auto-start for S2 paper trading. run_paper_s2.sh skips market holidays and ends by
# itself after the close, so nothing needs a Ctrl-C.
#   ./install_paper_s2_schedule.sh               install (FEED and BROKER as set now, default iex / alpaca)
#   FEED=sip ./install_paper_s2_schedule.sh      SIP bars (Alpaca's paid live data)
#   ./install_paper_s2_schedule.sh --uninstall   remove it
#
# macOS: a launchd job runs ./run_paper_s2.sh every weekday at 08:50 ET (converted to this
#   Mac's time zone). The Mac must be awake then (launchd runs a missed job when it wakes,
#   but after 09:30 ET S2 has missed its opening range and won't trade that day).
#   caffeinate keeps it awake while the session runs; a closed lid on battery still sleeps.
# Linux: two systemd user timers, both on New York time (systemd 235+): the session at
#   08:50 ET and ./run_forward_s2.sh (the nightly SIP replay) at 16:30 ET, weekdays.
#   Lingering is enabled so they run without a login. Logs: journalctl --user -u daytrader-*
#
# Run it on ONE machine only: two sessions would trade the same paper account.
set -euo pipefail
cd "$(dirname "$0")"
FEED=${FEED:-iex}
BROKER=${BROKER:-alpaca}
REPO=$(pwd)

if [ "$(uname -s)" = "Linux" ]; then
  UNITS="$HOME/.config/systemd/user"
  if [ "${1:-}" = "--uninstall" ]; then
    systemctl --user disable --now daytrader-paper-s2.timer daytrader-forward-s2.timer 2>/dev/null || true
    rm -f "$UNITS"/daytrader-paper-s2.{service,timer} "$UNITS"/daytrader-forward-s2.{service,timer}
    systemctl --user daemon-reload
    echo "removed the daytrader timers"
    exit 0
  fi
  version=$(systemctl --version | awk 'NR == 1 {print $2}')
  if [ "${version:-0}" -lt 235 ]; then
    echo "systemd $version is too old for time zones in timers (need 235+)" >&2
    exit 1
  fi
  command -v sqlite3 >/dev/null || echo "note: install sqlite3 for run_forward_s2.sh's live-vs-replay table" >&2
  mkdir -p "$UNITS" results
  cat > "$UNITS/daytrader-paper-s2.service" <<UNIT
[Unit]
Description=daytrader S2 paper session (ends by itself after the close)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO
Environment=FEED=$FEED BROKER=$BROKER
ExecStart=$REPO/run_paper_s2.sh
# stop like Ctrl-C: open positions stay at Alpaca with their stop and target
KillSignal=SIGINT
TimeoutStopSec=60
UNIT
  cat > "$UNITS/daytrader-paper-s2.timer" <<UNIT
[Unit]
Description=daytrader S2 paper session, weekdays 08:50 New York time

[Timer]
OnCalendar=Mon..Fri 08:50 America/New_York
Persistent=false

[Install]
WantedBy=timers.target
UNIT
  cat > "$UNITS/daytrader-forward-s2.service" <<UNIT
[Unit]
Description=daytrader S2 forward test (nightly SIP replay of both arms)
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$REPO
Environment=FEED=$FEED BROKER=$BROKER
ExecStart=$REPO/run_forward_s2.sh
UNIT
  cat > "$UNITS/daytrader-forward-s2.timer" <<UNIT
[Unit]
Description=daytrader S2 forward test, weekdays 16:30 New York time

[Timer]
OnCalendar=Mon..Fri 16:30 America/New_York
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --now daytrader-paper-s2.timer daytrader-forward-s2.timer
  loginctl enable-linger "$USER" 2>/dev/null \
    || echo "warning: couldn't enable lingering; run: sudo loginctl enable-linger $USER (else the timers stop at logout)" >&2
  echo "installed: session weekdays 08:50 ET, forward test 16:30 ET (FEED=$FEED BROKER=$BROKER)"
  systemctl --user list-timers 'daytrader-*' --no-pager
  echo "logs: journalctl --user -u daytrader-paper-s2 -f; session log: results/paper_s2_${BROKER}_$FEED.log"
  echo "run it now to test: systemctl --user start daytrader-paper-s2"
  exit 0
fi

if [ "$(uname -s)" != "Darwin" ]; then
  echo "unsupported system $(uname -s): macOS (launchd) or Linux (systemd) only" >&2
  exit 1
fi
LABEL=com.daytrader.paper-s2
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "removed $LABEL"
  exit 0
fi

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
