#!/usr/bin/env bash
# Evening run for the Windows scheduled task "S44984096 report" (weekdays 18:30 IST):
# refreshes prices, runs live.py report (orders, PDF, live/dashboard.html), then journal_sync.py (journal workbook). Output appended to live/scheduled.log.
# NSE holidays are harmless: the report then just repeats the last trading day.
# Overrides (for tests): LIVE_DIR (account folder), PY (python), REFRESH=0 (no download), REPORT_ARGS (extra args).
cd "$(dirname "$0")" || exit 1
LIVE_DIR=${LIVE_DIR:-../../live}
PY=${PY:-../../.venv/bin/python}
[ "${REFRESH:-1}" = 0 ] && R="" || R="--refresh"
LOG=$LIVE_DIR/scheduled.log
{
  echo "=== $(date '+%Y-%m-%d %H:%M') ==="
  $PY live.py --dir "$LIVE_DIR" report $R $REPORT_ARGS 2>&1 | grep -v "^Downloading "
  RC=${PIPESTATUS[0]}; echo "exit $RC"
  # trading journal workbook (path in <live>/journal_sync.json); skipped with a message if Excel has it open
  [ -f "$LIVE_DIR/journal_sync.json" ] && $PY journal_sync.py --dir "$LIVE_DIR" 2>&1
  exit $RC
} >> "$LOG"
