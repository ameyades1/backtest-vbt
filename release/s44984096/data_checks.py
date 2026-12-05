"""Price-data checks run by live.py report before it prints any order. Problems come back as (level, symbol, text):
level "error" means the list must not be acted on (the report says so at the top); "warn" means check by hand.

Checked for the index and every stock you hold or have a buy-stop in:
  - a candle exists for the report day (the index: and it is not stale against today's date);
  - prices are positive, complete and consistent (low <= open, close <= high), dates unique;
  - an overnight move of more than 25% (a split, bonus, demerger, bad tick, or real news);
  - history rewritten since the last report (Yahoo re-adjusts the whole past after a split or bonus): the close on
    a recent date is compared with the one saved by the previous report (<dir>/price_snapshot.json).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BIG_MOVE = 0.25            # overnight change flagged as a warning
REWRITE_TOL = 0.005        # history differing by more than 0.5% counts as rewritten
STALE_DAYS = 4             # index data older than this many calendar days (live run, no --date): error


def check_frame(sym, df, day, held):
    """Problems in one symbol's daily candles up to `day`."""
    out = []
    lvl = "error" if held else "warn"
    if df is None or df.empty:
        return [(lvl, sym, "no price data")]
    if not df.index.is_unique:
        out.append(("error", sym, "duplicate dates in the price data"))
        df = df[~df.index.duplicated(keep="last")]                 # keep checking the rest
    if day not in df.index:
        out.append((lvl, sym, f"no candle for {day:%d %b %Y}"))
    px = df[["Open", "High", "Low", "Close"]]
    recent = px.iloc[-60:]
    if recent.isna().any().any():
        out.append(("error", sym, "missing prices in the last 60 days"))
    if (recent <= 0).any().any():
        out.append(("error", sym, "zero or negative prices in the last 60 days"))
    bad = (recent.Low > recent[["Open", "Close"]].min(axis=1) + 1e-9) | (recent.High < recent[["Open", "Close"]].max(axis=1) - 1e-9)
    if bad.any():
        out.append(("error", sym, f"inconsistent candle on {bad[bad].index[-1]:%d %b %Y} (low/high outside open/close)"))
    if len(df) >= 2 and day in df.index:
        i = df.index.get_loc(day)
        if i >= 1:
            prev = df.Close.iat[i - 1]
            ch = df.Open.iat[i] / prev - 1 if prev > 0 else 0
            if abs(ch) > BIG_MOVE:
                out.append(("warn", sym, f"opened {ch * 100:+.0f}% vs the previous close on {day:%d %b}: split, "
                                         f"bonus, demerger or news? Check before acting"))
    return out


def check_index(idx_close, day, live_run, today=None):
    out = []
    if day not in idx_close.index:
        out.append(("error", "INDEX", f"no NIFTY 500 close for {day:%d %b %Y}"))
    if live_run:
        today = pd.Timestamp(today or pd.Timestamp.today().normalize())
        age = (today - idx_close.index[-1]).days
        if age > STALE_DAYS:
            out.append(("error", "INDEX", f"latest NIFTY 500 close is {idx_close.index[-1]:%d %b %Y}, {age} days old: "
                                          f"run with --refresh, or the download failed"))
    if idx_close.iloc[-60:].isna().any() or (idx_close.iloc[-60:] <= 0).any():
        out.append(("error", "INDEX", "missing or zero index closes in the last 60 days"))
    return out


def snapshot(frames, day, lookback=20):
    """{symbol: [date, close]} for a date `lookback` sessions before `day` (an old, settled close)."""
    snap = {}
    for s, df in frames.items():
        d = df[df.index <= day]
        if len(d) > lookback:
            snap[s] = [str(d.index[-lookback - 1].date()), float(d.Close.iat[-lookback - 1])]
    return snap


def check_rewrites(frames, old):
    """History rewritten since the snapshot: [(warn, sym, text)] and {sym: ratio old/new}."""
    out, ratios = [], {}
    for s, (d, c) in (old or {}).items():
        df = frames.get(s)
        if df is None or pd.Timestamp(d) not in df.index:
            continue
        now = float(df.at[pd.Timestamp(d), "Close"])
        if now > 0 and abs(c / now - 1) > REWRITE_TOL:
            r = c / now
            ratios[s] = r
            out.append(("warn", s, f"price history changed x{r:.3f} since the last report (split/bonus adjusted?): "
                                   f"buy-stops and stops are re-derived from the new data; move your orders"))
    return out, ratios


def run(d, day, idx_close, frames, held, live_run, today=None):
    """All checks; saves a new snapshot in <d>/price_snapshot.json. Returns problems."""
    probs = check_index(idx_close, day, live_run, today)
    for s, df in frames.items():
        probs += check_frame(s, df, day, s in held)
    f = Path(d) / "price_snapshot.json"
    old = json.load(open(f)) if f.exists() else {}
    rw, _ = check_rewrites(frames, old)
    probs += rw
    json.dump(snapshot(frames, day), open(f, "w"), indent=1)
    return probs


def banner(probs):
    errs = [p for p in probs if p[0] == "error"]
    if not errs:
        return None
    return "DATA PROBLEM: do not act on this list until it is fixed: " + "; ".join(f"{s}: {t}" for _, s, t in errs)
