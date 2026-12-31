#!/usr/bin/env bash
# Volatility-managed momentum (README "Daily strategies"; Barroso & Santa-Clara 2015) on the
# point-in-time universe from run_universe.sh: the picks scaled to the benchmark basket's
# 126-session volatility, never above 1. Full period, each half, 0 bps. Defaults, no tuning.
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
uv sync

DT=.venv/bin/daytrader
CSV=data/universe_2016_2026.csv
[ -s "$CSV" ] || { echo "no $CSV: run ./run_universe.sh first" >&2; exit 1; }
OUT=results/vol-momentum-$(date +%Y%m%d-%H%M); mkdir -p "$OUT"

M=(--strategy momentum --param universe_size=100 --param vol_managed=true)
run() { local name=$1; shift; echo "== $name ==" | tee "$OUT/$name.txt"; $DT "$@" | tee -a "$OUT/$name.txt"; }
run full        daily "$CSV" "${M[@]}"
run first_half  daily "$CSV" "${M[@]}" --end 2021-06-30
run second_half daily "$CSV" "${M[@]}" --start 2021-07-01
run full_slip0  --set paper.slippage_bps=0 daily "$CSV" "${M[@]}"
echo "saved to $OUT"
