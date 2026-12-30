#!/usr/bin/env bash
# HANDOFF_STRATEGIES.md section 7, steps 1 and 2.
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
uv sync
uv run pytest -q

DT=.venv/bin/daytrader   # run directly, not through uv, so the memory figure is daytrader's own
OUT=results/$(date +%Y%m%d-%H%M); mkdir -p "$OUT" data
if [ "$(uname)" = Darwin ]; then TIMEIT=(/usr/bin/time -l); else TIMEIT=(/usr/bin/time -v); fi
retry() { for n in 1 2 3 4 5 6; do "$@" && return 0; echo "attempt $n failed, retrying in 90s" >&2; sleep 90; done; return 1; }
# stdout (the report) and stderr (progress, timing) both stream live and are saved
timed() {
  local name=$1; shift
  echo "== $name: started $(date +%H:%M) ==" >&2
  "${TIMEIT[@]}" "$@" 2> >(tee "$OUT/$name.time" >&2) | tee "$OUT/$name.txt"
}

# ---- Step 1a: S1, SPY last half hour ----
retry $DT fetch --symbols SPY --start 2016-01-01 --end 2026-12-01 --adjustment all --out data/spy.db
C=configs/spy_momentum.toml
timed s1_rule        $DT --config $C backtest data/spy.db
timed s1_benchmark   $DT --config $C --set strategy.spy_momentum.require_positive_morning=false backtest data/spy.db
timed s1_to_close    $DT --config $C --set strategy.spy_momentum.exit_at=15:59 --set risk.flatten_at=15:59 backtest data/spy.db

# ---- Step 1b: ORB walk-forward re-run on the original 5 symbols (same command as the NO-GO run) ----
retry $DT fetch --symbols AAPL,MSFT,NVDA,AMD,META --start 2025-01-01 --end 2026-12-01 --out data/orb5.db
timed orb5_walkforward $DT walkforward data/orb5.db --grid range_minutes=5,15,30 --grid reward_risk=1.5,2,3

# ---- Steps 1c + 2: 100-symbol store, S2 on it, timings and file size ----
U=AAPL,MSFT,NVDA,AMZN,META,GOOGL,AVGO,TSLA,JPM,V,MA,UNH,XOM,LLY,JNJ,PG,HD,COST,ABBV,MRK,\
CVX,KO,PEP,BAC,ADBE,CRM,NFLX,AMD,ORCL,CSCO,INTC,QCOM,TXN,AMAT,MU,LRCX,KLAC,ADI,MRVL,PANW,\
CRWD,SNOW,PLTR,UBER,ABNB,SHOP,PYPL,COIN,MSTR,SMCI,ARM,DIS,NKE,SBUX,MCD,T,VZ,TMUS,CMCSA,WFC,\
C,GS,MS,SCHW,AXP,BA,CAT,DE,GE,HON,LMT,RTX,UPS,FDX,F,GM,RIVN,DAL,UAL,CCL,\
PFE,BMY,GILD,AMGN,CVS,MRNA,ABT,TMO,ISRG,LOW,TGT,OXY,COP,SLB,FCX,SOFI,HOOD,DELL,IBM,NOW
start=$(date +%s)
retry $DT fetch --symbols "$U" --start 2025-01-01 --end 2026-12-01 --out data/stocks100.db | tee "$OUT/fetch100.txt"
echo "fetch wall time: $(( $(date +%s) - start ))s" | tee -a "$OUT/fetch100.txt"
ls -lh data/stocks100.db | tee "$OUT/store_size.txt"

C=configs/rvol_orb.toml
timed s2_rule      $DT --config $C backtest data/stocks100.db
timed s2_benchmark $DT --config $C --set strategy.rvol_orb.volume_filter=false backtest data/stocks100.db

# Slowest step, last: ORB 3x3 walk-forward on 100 symbols, ~40 full passes over the data
# (roughly 30-90 min). Prints one "window i/N" line per window. Ctrl-C is safe here:
# everything above is already saved.
timed orb100_walkforward $DT walkforward data/stocks100.db --grid range_minutes=5,15,30 --grid reward_risk=1.5,2,3

echo; echo "== summary =="; grep -H "Verdict" "$OUT"/*.txt || true
grep -HE "maximum resident|Maximum resident|real|Elapsed" "$OUT"/*.time || true
echo "all output in $OUT"
