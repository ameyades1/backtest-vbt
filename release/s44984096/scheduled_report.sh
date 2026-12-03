#!/usr/bin/env bash
# Evening run for the Windows scheduled task "S44984096 report" (weekdays 18:30 IST):
# refreshes prices, runs live.py report (orders, PDF, live/dashboard.html). Output appended to live/scheduled.log.
# NSE holidays are harmless: the report then just repeats the last trading day.
cd "$(dirname "$0")" || exit 1
LOG=../../live/scheduled.log
{
  echo "=== $(date '+%Y-%m-%d %H:%M') ==="
  ../../.venv/bin/python live.py report --refresh 2>&1 | grep -v "^Downloading "
  echo "exit ${PIPESTATUS[0]}"
} >> "$LOG"
