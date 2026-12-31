#!/usr/bin/env bash
# Paper trade S2 (rvol_orb, frozen config) on the run_research.sh names plus SPY.
# Start it before 09:20 ET each trading day: it first loads 50 prior sessions from the same
# feed (cached in data/warmup/ for restarts), then streams.
# Orders go to your Alpaca PAPER account and Alpaca fills them (BROKER=sim: the built-in
# simulated fills instead). It ends by itself after 16:05 ET once nothing is open, and
# exits at once on a day the market is closed; ./install_paper_s2_schedule.sh starts it
# every weekday morning. Ctrl-C mid-day leaves positions at Alpaca with their stop and
# target; restart to manage them and to exit at 15:55.
#   ./run_paper_s2.sh            SIP bars: what was backtested (needs Alpaca's paid live data)
#   FEED=iex ./run_paper_s2.sh   free IEX bars: the volume rules see a few percent of the tape
set -euo pipefail
cd "$(dirname "$0")"
FEED=${FEED:-sip}
BROKER=${BROKER:-alpaca}
U=$(sed -n '/^U=/,/NOW$/p' run_research.sh | sed 's/^U=//' | tr -d '\\\n ')
mkdir -p results
.venv/bin/daytrader --config configs/rvol_orb.toml --journal "data/paper_s2_${BROKER}_$FEED.db" \
  paper --symbols "$U,SPY" --feed "$FEED" --broker "$BROKER" --stop-after 16:05 2>&1 | tee -a "results/paper_s2_${BROKER}_$FEED.log"
