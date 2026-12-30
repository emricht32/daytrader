#!/usr/bin/env bash
# Strategies A and B on the format 2 store, each --paired against their shared benchmark,
# plus direct ablation comparisons (--against). Checks the store first (HANDOFF_STRATEGIES_REVIEW.md "Next run"):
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
# Coverage is checked from the REQUESTED list: a symbol recorded as fetched with zero bars
# fails, and so does one that misses >2% of the store's sessions. To accept a documented
# gap (say, a later IPO), list it: ALLOW_PARTIAL=ARM,RIVN ./run_ab.sh
.venv/bin/python - "$DB" "$U,SPY" "${ALLOW_PARTIAL:-}" 2025-01-01 2026-12-01 <<'PY' | tee "$OUT/store_check.txt"
import sqlite3, sys
from datetime import date
from pathlib import Path
from daytrader.feeds import BarStore

path, wanted, allowed = Path(sys.argv[1]), sys.argv[2].split(","), set(filter(None, sys.argv[3].split(",")))
start, end = sys.argv[4], sys.argv[5]
problems = []
with BarStore.open(path) as store:
    meta = store.meta
print(f"format {meta.get('format')}, meta {meta}")
if meta.get("format") != "2":
    problems.append("format 1 store: no trade counts; fetch into a new file")
if (meta.get("start"), meta.get("end")) != (start, end):
    problems.append(f"store covers {meta.get('start')}..{meta.get('end')}, wanted {start}..{end}")
db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
sessions = [date.fromisoformat(d) for (d,) in db.execute("SELECT day FROM days ORDER BY day")]
print(f"{len(sessions)} sessions, {sessions[0] if sessions else '-'}..{sessions[-1] if sessions else '-'}")
extra = sorted({s for (s,) in db.execute("SELECT symbol FROM symbols")} - set(wanted))
if extra:
    problems.append(f"unexpected symbols (not requested): {extra}")
# regular-session bars of one ET day share one UTC date, so ts / 86400 numbers sessions
query = "SELECT COUNT(*), COUNT(DISTINCT ts / 86400), SUM(trades IS NULL), SUM(vwap IS NULL) FROM bars WHERE symbol = ?"
for symbol in wanted:
    bars, days, no_trades, no_vwap = db.execute(query, (symbol,)).fetchone()
    if not bars:
        problems.append(f"{symbol}: no bars")
        continue
    if no_trades or no_vwap:
        problems.append(f"{symbol}: {no_trades} bars without trades, {no_vwap} without VWAP")
    if days < 0.98 * len(sessions) and symbol not in allowed:
        problems.append(f"{symbol}: {days} of {len(sessions)} sessions")
    if days < 0.98 * len(sessions) or bars < days * 300:
        print(f"  note {symbol}: {bars:,} bars on {days} sessions ({bars / days:.0f}/session)")
print(f"{len(wanted)} requested symbols checked")
if problems:
    print("store check FAILED:", *problems, sep="\n  ")
    sys.exit(1)
print("store check passed")
PY

A=configs/participation_momentum.toml
B=configs/big_print_momentum.toml
P=strategy.participation_momentum
run a_paired            $DT --config $A backtest $DB --paired
# A: both conditions vs each one alone (which half does the work?)
run a_vs_count_only     $DT --config $A backtest $DB --against $P.use_vwap=false
run a_vs_vwap_only      $DT --config $A backtest $DB --against $P.use_trade_count=false
run b_paired            $DT --config $B backtest $DB --paired
# B: size rank vs return rank at the same 1.5x threshold (the ranking's effect alone)
run b_vs_rank_by_return $DT --config $B backtest $DB --against strategy.big_print_momentum.rank_by=return
echo "saved in $OUT" >&2
