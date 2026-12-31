#!/usr/bin/env bash
# S2 forward test (HANDOFF_STRATEGIES.md 2.7): the frozen rule and its benchmark on every
# trading day from START, replayed on SIP minute bars, the data every S2 backtest used.
# Run it each evening after 16:20 ET (the free plan's history ends 15 minutes ago).
# Earlier: today is left out until tomorrow. Both arms, the same fill model as the
# backtests, so this is the record; the live paper session is a check that it matches.
#
# If a live paper journal exists (run_paper_s2.sh), its trades are set against the
# replay's, day by day. The same symbols and entry minutes should appear when the live
# bars were SIP; the P&L gap is Alpaca's real fills against the backtest's fill model,
# which is what paper trading measures. On IEX bars the signals themselves differ.
# Today's simulated session (2026-12-31, before the Alpaca broker): LIVE=data/paper_s2_iex.db
set -euo pipefail
cd "$(dirname "$0")"

START=2026-12-31   # frozen: the first forward day. Never move it, never restart the count
WARM_FROM=2026-10-01  # 60+ sessions before START: S2 needs 20, the engine's default is 50
LIVE=${LIVE:-data/paper_s2_${BROKER:-alpaca}_${FEED:-sip}.db}  # run_paper_s2.sh's journal

DT=.venv/bin/daytrader
C=configs/rvol_orb.toml
U=$(sed -n '/^U=/,/NOW$/p' run_research.sh | sed 's/^U=//' | tr -d '\\\n ')
retry() { for n in 1 2 3 4 5 6; do "$@" && return 0; echo "attempt $n failed, retrying in 90s" >&2; sleep 90; done; return 1; }

# the last complete session: today after 16:20 ET, else yesterday
if [ "$(TZ=America/New_York date +%H%M)" -ge 1620 ]; then
  END=$(TZ=America/New_York date +%F)
else
  END=$(TZ=America/New_York date -v-1d +%F 2>/dev/null || TZ=America/New_York date -d yesterday +%F)
fi
if [[ "$END" < "$START" ]]; then echo "nothing to test before $START (last complete day $END)"; exit 0; fi

DB=data/forward_s2_$END.db
REPLAY=data/forward_s2_replay.db
OUT=results/forward_s2; mkdir -p "$OUT" data
for old in data/forward_s2_20*.db; do [ "$old" = "$DB" ] || rm -f "$old"; done

retry $DT fetch --symbols "$U,SPY" --start $WARM_FROM --end "$END" --feed sip --out "$DB" | tail -3
rm -f "$REPLAY"  # a backtest journal continues an existing account: start clean
$DT --config $C --journal "$REPLAY" backtest "$DB" --paired --start $START | tee "$OUT/$END.txt"

if [ -f "$LIVE" ] && command -v sqlite3 >/dev/null; then
  echo
  echo "LIVE vs REPLAY ($LIVE), rule trades by day; matched = same symbol and entry minute"
  sqlite3 -header -column "$REPLAY" "
    ATTACH '$LIVE' AS live;
    WITH r AS (SELECT symbol, substr(opened_at, 1, 16) AS m, pnl FROM main.trades WHERE substr(opened_at, 1, 10) >= '$START'),
         l AS (SELECT symbol, substr(opened_at, 1, 16) AS m, pnl FROM live.trades WHERE substr(opened_at, 1, 10) >= '$START'),
         d AS (SELECT substr(m, 1, 10) AS day FROM r UNION SELECT substr(m, 1, 10) FROM l)
    SELECT day,
           (SELECT count(*) FROM r WHERE substr(m, 1, 10) = day) AS replay,
           (SELECT count(*) FROM l WHERE substr(m, 1, 10) = day) AS live,
           (SELECT count(*) FROM r JOIN l USING (symbol, m) WHERE substr(r.m, 1, 10) = day) AS matched,
           printf('%.2f', (SELECT coalesce(sum(pnl), 0) FROM r WHERE substr(m, 1, 10) = day)) AS replay_pnl,
           printf('%.2f', (SELECT coalesce(sum(pnl), 0) FROM l WHERE substr(m, 1, 10) = day)) AS live_pnl
    FROM d ORDER BY day;" | tee -a "$OUT/$END.txt"
fi
echo "saved to $OUT/$END.txt"
