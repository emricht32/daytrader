#!/usr/bin/env bash
# Strategies A and B on the format 2 store, each --paired against their shared benchmark,
# plus the ablations. Checks the store first (HANDOFF_STRATEGIES_REVIEW.md "Next run"):
# exactly the run_research.sh symbols plus SPY, format 2, trade counts and VWAP on every bar.
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
uv sync

DT=.venv/bin/daytrader
DB=data/stocks101_v2.db
OUT=results/ab-$(date +%Y%m%d-%H%M); mkdir -p "$OUT" data
retry() { for n in 1 2 3 4 5 6; do "$@" && return 0; echo "attempt $n failed, retrying in 90s" >&2; sleep 90; done; return 1; }
# the report on stdout and the log on stderr both stream live and are saved
run() { local name=$1; shift; echo "== $name: started $(date +%H:%M) ==" >&2; "$@" 2> >(tee "$OUT/$name.log" >&2) | tee "$OUT/$name.txt"; }

# The 100 names from run_research.sh. Strip only the leading "U=" (tr -d 'U=' would delete
# every U: UNH -> NH, MU -> M).
U=$(sed -n '/^U=/,/NOW$/p' run_research.sh | sed 's/^U=//' | tr -d '\\\n ')
# resumable: symbols already complete are skipped, missing ones are added
retry $DT fetch --symbols "$U,SPY" --start 2025-01-01 --end 2026-12-01 --out $DB | tee "$OUT/fetch.txt"

# ---- store check: stop before any run if the data is wrong ----
.venv/bin/python - "$DB" "$U,SPY" <<'PY' | tee "$OUT/store_check.txt"
import sqlite3, sys
from pathlib import Path
from daytrader.feeds import BarStore

path, wanted = Path(sys.argv[1]), set(sys.argv[2].split(","))
with BarStore.open(path) as store:
    print(f"format {store.format}, meta {store.meta}")
    assert store.format == "2", "format 1 store: no trade counts; fetch into a new file"
db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
have = {s for (s,) in db.execute("SELECT symbol FROM symbols")}
missing, extra = sorted(wanted - have), sorted(have - wanted)
print(f"{len(have)} symbols; missing {missing or 'none'}; unexpected {extra or 'none'}")
rows = db.execute("SELECT symbol, COUNT(*), SUM(trades IS NULL), SUM(vwap IS NULL) FROM bars GROUP BY symbol").fetchall()
holes = [(s, n, t, v) for s, n, t, v in rows if t or v]
print(f"{sum(n for _, n, _, _ in rows):,} bars; symbols with bars lacking trades/vwap: {holes or 'none'}")
sessions = db.execute("SELECT COUNT(*) FROM days").fetchone()[0]
thin = sorted((n, s) for s, n, _, _ in rows if n < sessions * 300)  # well under 390 bars a session
print(f"{sessions} sessions; symbols under 300 bars/session: {[(s, round(n / sessions)) for n, s in thin] or 'none'}")
if missing or extra or holes:
    sys.exit("store check FAILED: fix the store (a new --out file) before running A or B")
PY

A=configs/participation_momentum.toml
B=configs/big_print_momentum.toml
run a_paired          $DT --config $A backtest $DB --paired
run a_count_only      $DT --config $A --set strategy.participation_momentum.use_vwap=false backtest $DB --paired
run a_vwap_only       $DT --config $A --set strategy.participation_momentum.use_trade_count=false backtest $DB --paired
run b_paired          $DT --config $B backtest $DB --paired
run b_rank_by_return  $DT --config $B --set strategy.big_print_momentum.rank_by=return backtest $DB --paired
echo "saved in $OUT" >&2
