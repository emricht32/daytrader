#!/usr/bin/env bash
# Momentum on a point-in-time universe (HANDOFF_STRATEGIES.md 2.5, README "Daily strategies"):
# daily bars for every US stock Alpaca lists, delisted too, then 12-1 momentum where each
# month end only the 100 most-traded stocks as of that day are eligible. Full period, then
# each half on its own. One run each, defaults, no tuning.
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
uv sync

DT=.venv/bin/daytrader
CSV=data/universe_2016_2026.csv
OUT=results/universe-$(date +%Y%m%d-%H%M); mkdir -p "$OUT" data
retry() { for n in 1 2 3 4 5 6; do "$@" && return 0; echo "attempt $n failed, retrying in 90s" >&2; sleep 90; done; return 1; }

# resumable: finished batches are kept in data/universe_2016_2026.parts/. The .json manifest
# is written last (with the file's size, checked on every read), so only a finished build has
# one; a file from before as-traded closes (no "raw_close": true) is rebuilt from scratch.
MANIFEST=${CSV%.csv}.json
if ! grep -q '"raw_close": true' "$MANIFEST" 2>/dev/null; then
  rm -rf "$CSV" "$MANIFEST" "${CSV%.csv}.parts"
  retry $DT universe --start 2016-01-01 --end 2026-12-01 --out "$CSV" | tee "$OUT/universe.txt"
fi

M=(--strategy momentum --param universe_size=100)
run() { local name=$1; shift; echo "== $name ==" | tee "$OUT/$name.txt"; $DT "$@" | tee -a "$OUT/$name.txt"; }
run full        daily "$CSV" "${M[@]}"
run first_half  daily "$CSV" "${M[@]}" --end 2021-06-30
run second_half daily "$CSV" "${M[@]}" --start 2021-07-01
run full_slip0  --set paper.slippage_bps=0 daily "$CSV" "${M[@]}"
echo "saved to $OUT"
