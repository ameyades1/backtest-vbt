"""Tests written to kill the mutants tests/mutate.py found alive in rules.py (5 Dec 2026): exact boundaries
(price equal to the stop, cash exactly enough, day 25 exactly), indicator periods, and the buy-stop/one-trade
windows. Mutants left alive are equivalent (see the end of this file)."""
import numpy as np
import pandas as pd
import pytest

import rules
from conftest import extend, setup_history
from test_rules import SETUP, base, controlled, trades, always_bull, week_low   # noqa: F401  (fixtures)

D = pd.Timestamp


# ---- parameters and the periods actually passed to the indicators ----------------------------------------------
def test_parameters_are_the_published_strategy():
    assert (rules.STOCH, rules.OVERSOLD, rules.TREND_EMA, rules.RSI_MIN, rules.MARKET_SMA) == ((14, 14, 3, 3), 30, 61, 50, 200)
    assert (rules.SUPERTREND, rules.TIME_STOP_DAYS, rules.TIME_STOP_R) == ((10, 3.0), 25, 0.25)
    assert (rules.RISK, rules.MAX_POSITIONS, rules.POS_CAP, rules.SLIPPAGE) == (0.01, 10, 0.20, 0.001)
    assert (rules.DD_HALVE, rules.DD_PAUSE, rules.PAUSE_DAYS, rules.LIQUID_RATE) == (10, 15, 21, 6.5)


def test_indicator_periods_used(monkeypatch):
    seen = {}
    real_rsi, real_stoch, real_st = rules.rsi, rules.stoch_rsi, rules.supertrend_bullish
    monkeypatch.setattr(rules, "rsi", lambda c, n=14: seen.setdefault("rsi", n) and real_rsi(c, n))
    monkeypatch.setattr(rules, "stoch_rsi", lambda c, *a: seen.setdefault("stoch", a) and real_stoch(c, *a))
    monkeypatch.setattr(rules, "supertrend_bullish", lambda w, *a: seen.setdefault("st", a) and real_st(w, *a))
    rules.stock_trades(setup_history(SETUP), pd.Series(True, index=setup_history(SETUP).index))
    assert seen == {"rsi": 14, "stoch": (14, 14, 3, 3), "st": (10, 3.0)}


def test_daily_condition_uses_the_months_last_trading_day(controlled, monkeypatch):
    """Daily EMA above the close only on the month's last day: no setup (not the day before)."""
    df, cfg = controlled
    ema = rules.ema
    def e(close, span):
        s = ema(close, span)
        if s.index[-1] == df.index[-1] and len(s) == len(df):
            s = s.copy(); s.iloc[-1] = 101.0
        return s
    monkeypatch.setattr(rules, "ema", e)
    assert not rules.setups(df)["setup"].iat[-1]


# ---- exact price boundaries ---------------------------------------------------------------------------------------
def test_entry_day_close_exactly_at_stop_exits(base, monkeypatch):
    df, lvl = base
    stop = week_low(extend(df, [("flat", 1)]), "2026-11-27")
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "l": stop * 0.98, "c": stop}, ("flat", 30)])
    assert trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]["reason"] == "stop-entry-day"


def test_open_exactly_at_stop_is_a_gap_exit(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    df = extend(df, [{"o": stop, "h": stop * 1.02, "l": stop * 1.0, "c": stop * 1.01}, ("flat", 30)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "stop-gap" and t["exit_date"] == D("2026-12-02")


def test_low_exactly_at_stop_sells(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    df = extend(df, [{"o": lvl, "h": lvl * 1.01, "l": stop, "c": lvl}, ("flat", 30)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "stop" and t["exit_date"] == D("2026-12-02")


# ---- time stop: day 25 exactly, the close used, and only once ---------------------------------------------------
def _held(base, closes_r):
    """Entry Thu 3 Dec 2026 (day 25 = Mon 28 Dec, a trading day); then one candle per entry of closes_r (in R)."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.99, "h": lvl * 0.995, "l": lvl * 0.98, "c": lvl * 0.99}] * 2 +
                [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    e = lvl
    rows = [{"o": e + r * (e - stop), "h": (e + r * (e - stop)) * 1.001, "l": (e + r * (e - stop)) * 0.999,
             "c": e + r * (e - stop)} for r in closes_r]
    return extend(df, rows), stop


def test_time_stop_fires_on_day_25_using_the_previous_close(base, monkeypatch):
    # sessions after entry: 4 Dec ... 24 Dec (15 sessions) high, 25 Dec low, 28 Dec high, then high
    df, _ = _held(base, [0.6] * 15 + [0.1] + [0.6] * 10)
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["entry_date"] == D("2026-12-03")
    assert t["reason"] == "time-stop" and t["exit_date"] == D("2026-12-28")


def test_time_stop_not_rechecked_on_day_26(base, monkeypatch):
    df, _ = _held(base, [0.6] * 16 + [0.1] * 10)          # 25 Dec high, 28 Dec onward low
    assert trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]["exit_date"] is None


# ---- buy-stop window and one trade at a time ---------------------------------------------------------------------
def test_buy_stop_expires_even_when_data_ends_the_month_after(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.9, "h": lvl * 0.95, "l": lvl * 0.88, "c": lvl * 0.9}] * 23 +        # December
                [{"o": lvl * 1.1, "h": lvl * 1.12, "l": lvl * 1.09, "c": lvl * 1.1}] * 5)            # early Jan
    assert trades(df, bull=always_bull, monkeypatch=monkeypatch) == []


def _two_setups(monkeypatch, exit_rows):
    """Trade from the Nov setup, stopped out by exit_rows; a forced Dec setup whose buy-stop is hit in January."""
    monkeypatch.setattr(rules, "supertrend_bullish", lambda w, *a: pd.Series(True, index=w.index))
    df = setup_history(SETUP)
    lvl = float(rules.setups(df)["High"].iat[-1])
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    df = exit_rows(df, lvl, stop)
    df = extend(df, [{"o": lvl * 1.2, "h": lvl * 1.25, "l": lvl * 1.19, "c": lvl * 1.2}] * 10)
    m = rules.setups(df)
    forced = m.copy(); forced["setup"] = False
    forced.loc[[D(SETUP), D("2026-12-31")], "setup"] = True
    monkeypatch.setattr(rules, "setups", lambda d: forced)
    return rules.stock_trades(df, pd.Series(True, index=df.index))


def test_exit_on_the_months_last_day_frees_the_stock_for_next_month(monkeypatch):
    up = lambda df, lvl, stop: extend(df, [{"c": lvl * 1.15}] * 21 + [{"o": lvl * 1.1, "h": lvl * 1.1, "l": stop * 0.99, "c": stop}])
    ts = _two_setups(monkeypatch, up)
    assert ts[0]["exit_date"] == D("2026-12-31")
    assert [t["signal_month"] for t in ts] == [D(SETUP), D("2026-12-31")]


def test_exit_on_the_first_day_of_the_buy_stop_month_blocks_that_setup(monkeypatch):
    up = lambda df, lvl, stop: extend(df, [{"c": lvl * 1.15}] * 22 + [{"o": lvl * 1.1, "h": lvl * 1.1, "l": stop * 0.99, "c": stop}])
    ts = _two_setups(monkeypatch, up)
    assert ts[0]["exit_date"] == D("2027-01-01")
    assert [t["signal_month"] for t in ts] == [D(SETUP)]


# ---- money ---------------------------------------------------------------------------------------------------------
def test_cash_exactly_enough_is_not_capped():
    q, _ = rules.shares(1_000_000, 1.0, 500, 460, 1e9)
    assert rules.shares(1_000_000, 1.0, 500, 460, q * rules.buy_price(500)) == (q, False)


def test_trim_of_one_share():
    assert rules.trim(100, 2010, 1_000_000) == 1           # cap allows 99 shares


def test_drawdown_rule_starts_at_full_risk():
    assert rules.DrawdownRule(100.0).mult == 1.0


# Equivalent mutants (cannot change any result, left alive on purpose):
#   - dd >= DD_HALVE / DD_PAUSE vs >: drawdown is never exactly 10.000% or 15.000% in floating point
#   - 0 <= n in trim(): n == 0 returns 0 either way
#   - first >= len(days) vs >, b + 1 < len(m) variants that only differ on the last month (no days after it)
#   - wi >= 0, last_week[j] >= 0 variants: always true once 61 months of history exist
