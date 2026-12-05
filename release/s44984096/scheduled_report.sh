#!/usr/bin/env bash
# Evening run for the Windows scheduled task "S44984096 report" (weekdays 18:30 IST):
# refreshes prices, runs live.py report (orders, PDF, live/dashboard.html), then journal_sync.py (journal workbook). Output appended to live/scheduled.log.
# NSE holidays are harmless: the report then just repeats the last trading day.
cd "$(dirname "$0")" || exit 1
LOG=../../live/scheduled.log
{
  echo "=== $(date '+%Y-%m-%d %H:%M') ==="
  ../../.venv/bin/python live.py report --refresh 2>&1 | grep -v "^Downloading "
  echo "exit ${PIPESTATUS[0]}"
  # trading journal workbook (path in live/journal_sync.json); skipped with a message if Excel has it open
  [ -f ../../live/journal_sync.json ] && ../../.venv/bin/python journal_sync.py 2>&1
} >> "$LOG"
