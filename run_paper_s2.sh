#!/usr/bin/env bash
# Paper trade S2 (rvol_orb, frozen config) on the run_research.sh names plus SPY.
# Start it before 09:20 ET each trading day: it first loads 50 prior sessions from the same
# feed (cached in data/warmup/ for restarts), then streams. Ctrl-C after the close.
#   ./run_paper_s2.sh          SIP: what was backtested (needs Alpaca's paid live data)
#   FEED=iex ./run_paper_s2.sh free IEX feed: mechanics only, volume rules won't match
set -euo pipefail
cd "$(dirname "$0")"
FEED=${FEED:-sip}
U=$(sed -n '/^U=/,/NOW$/p' run_research.sh | sed 's/^U=//' | tr -d '\\\n ')
mkdir -p results
.venv/bin/daytrader --config configs/rvol_orb.toml --journal "data/paper_s2_$FEED.db" \
  paper --symbols "$U,SPY" --feed "$FEED" 2>&1 | tee -a "results/paper_s2_$FEED.log"
