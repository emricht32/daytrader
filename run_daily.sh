#!/usr/bin/env bash
# The daily strategies (README "Daily strategies"): fetch daily bars for the run_research.sh
# names plus SPY, then run momentum and trend, each paired with its benchmark, at 2 bps and
# 0 bps of slippage per side. One run each, no tuning.
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
uv sync

DT=.venv/bin/daytrader
CSV=data/daily_2016_2026.csv
OUT=results/daily-$(date +%Y%m%d-%H%M); mkdir -p "$OUT" data
retry() { for n in 1 2 3 4 5 6; do "$@" && return 0; echo "attempt $n failed, retrying in 90s" >&2; sleep 90; done; return 1; }

# Strip only the leading "U=" (tr -d 'U=' would delete every U: UNH -> NH, MU -> M).
U=$(sed -n '/^U=/,/NOW$/p' run_research.sh | sed 's/^U=//' | tr -d '\\\n ')
# 'all' folds dividends into the prices, so buy-and-hold is a total return
[ -s "$CSV" ] || retry $DT fetch --timeframe 1Day --adjustment all --symbols "$U,SPY" \
  --start 2016-01-01 --end 2026-12-01 --out "$CSV" | tee "$OUT/fetch.txt"

for s in 2 0; do
  for strategy in momentum trend; do
    echo "== $strategy, slippage $s bps ==" | tee "$OUT/${strategy}_slip$s.txt"
    $DT --set paper.slippage_bps=$s daily "$CSV" --strategy $strategy | tee -a "$OUT/${strategy}_slip$s.txt"
  done
done
echo "saved to $OUT"
