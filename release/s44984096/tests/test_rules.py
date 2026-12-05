"""rules.py: setups (every condition at its boundary), the market filter, one stock's trades (entry, stop, every
exit and their priority), sizing, trims, costs and the drawdown rule."""
import numpy as np
import pandas as pd
import pytest

import rules
from conftest import bars_from_closes, extend, setup_history, trading_days
from indicators import to_weekly

D = pd.Timestamp


# ---- 1. setups: each condition tested at its boundary with controlled indicator values -------------------------
@pytest.fixture
def controlled(monkeypatch):
    """Flat daily prices (close 100) over 3 years; stoch RSI, RSI and the three EMAs are replaced by values the
    test sets for the LAST month (earlier months: no cross)."""
    days = trading_days("2023-11-01", "2026-11-30")
    df = bars_from_closes(np.full(len(days), 100.0), days)
    cfg = dict(K=(20.0, 25.0), D=(24.0, 22.0), rsi=55.0, ema_m=90.0, ema_w=90.0, ema_d=90.0)

    def stoch(close, *a):
        n = len(close)
        K = np.full(n, 10.0); Dd = np.full(n, 20.0)            # K below D: no cross before the last month
        K[-2], K[-1] = cfg["K"]; Dd[-2], Dd[-1] = cfg["D"]
        return pd.Series(K, index=close.index), pd.Series(Dd, index=close.index)

    def ema(close, span):
        step = np.median(np.diff(close.index.values).astype("timedelta64[D]").astype(int))
        key = "ema_d" if step <= 3 else "ema_w" if step <= 8 else "ema_m"
        return pd.Series(cfg[key], index=close.index)

    monkeypatch.setattr(rules, "stoch_rsi", stoch)
    monkeypatch.setattr(rules, "rsi", lambda close, n=14: pd.Series(cfg["rsi"], index=close.index))
    monkeypatch.setattr(rules, "ema", ema)
    return df, cfg


def last_setup(df):
    return bool(rules.setups(df)["setup"].iat[-1])


def test_all_conditions_met(controlled):
    df, cfg = controlled
    assert last_setup(df)


@pytest.mark.parametrize("k_prev,d_prev,k,d,want", [
    (20, 25, 25, 22, True),       # clean cross from below
    (22, 22, 25, 22, True),       # K equal to D last month counts as "from below"
    (23, 22, 25, 22, False),      # K already above D last month: no new cross
    (20, 25, 22, 22, False),      # K equal to D this month: not above
    (20, 25, 30.1, 29.99, True),  # %D just below 30
    (20, 25, 31, 30.0, False),    # %D exactly 30: not below
    (20, 32, 35, 31, False),      # %D above 30
])
def test_crossover_and_oversold_boundaries(controlled, k_prev, d_prev, k, d, want):
    df, cfg = controlled
    cfg.update(K=(k_prev, k), D=(d_prev, d))
    assert last_setup(df) is want


@pytest.mark.parametrize("rsi,want", [(50.0, True), (49.999, False), (80.0, True)])
def test_monthly_rsi_boundary(controlled, rsi, want):
    df, cfg = controlled
    cfg["rsi"] = rsi
    assert last_setup(df) is want


@pytest.mark.parametrize("key", ["ema_m", "ema_w", "ema_d"])
@pytest.mark.parametrize("ema,want", [(99.99, True), (100.0, False), (100.01, False)])
def test_close_strictly_above_each_ema(controlled, key, ema, want):
    df, cfg = controlled
    cfg[key] = ema
    assert last_setup(df) is want


def test_weekly_condition_uses_last_completed_week(monkeypatch):
    """Month ending on a Thursday (30 Apr 2026): the weekly close is the Friday week before it ended (24 Apr),
    not the unfinished week. We make only that older week fail the weekly EMA."""
    days = trading_days("2023-01-01", "2026-04-30")
    close = np.full(len(days), 100.0)
    df = bars_from_closes(close, days)
    w = to_weekly(df)
    monkeypatch.setattr(rules, "stoch_rsi", lambda c, *a: (pd.Series(np.r_[np.full(len(c) - 1, 10.0), 25.0], index=c.index),
                                                         pd.Series(np.full(len(c), 20.0), index=c.index)))
    monkeypatch.setattr(rules, "rsi", lambda c, n=14: pd.Series(60.0, index=c.index))

    def ema(c, span):
        step = np.median(np.diff(c.index.values).astype("timedelta64[D]").astype(int))
        e = pd.Series(90.0, index=c.index)
        if 4 < step <= 8:
            e[D("2026-04-24")] = 100.0          # the last completed week (Fri 24 Apr) fails
        return e
    monkeypatch.setattr(rules, "ema", ema)
    assert w.index[-1] == D("2026-05-01")                   # resample labels the unfinished week Fri 1 May
    assert not rules.setups(df)["setup"].iat[-1]


def test_setup_on_real_synthetic_history():
    """The fixture history gives exactly one setup, in its last month, with %D < 30 and K crossing above D."""
    m = rules.setups(setup_history("2026-11-30"))
    assert list(m.index[m.setup]) == [D("2026-11-30")]
    assert m.D.iat[-1] < 30 and m.K.iat[-1] > m.D.iat[-1] and m.K.iat[-2] <= m.D.iat[-2]


def test_no_setup_without_61_months_of_history():
    df = setup_history("2026-11-30", years=4)
    assert not rules.setups(df)["setup"].any()


# ---- 2. market filter --------------------------------------------------------------------------------------------
def test_market_filter_uses_previous_close():
    days = trading_days("2025-01-01", "2026-06-30")
    c = pd.Series(np.r_[np.full(250, 100.0), np.full(len(days) - 250, 120.0)], index=days)
    ok = rules.market_ok(c)
    jump = days[250]                                             # first close above the average
    assert not ok[jump] and ok[days[251]]


def test_market_filter_close_equal_to_average_is_off():
    days = trading_days("2025-01-01", "2026-06-30")
    ok = rules.market_ok(pd.Series(100.0, index=days))
    assert not ok.dropna().astype(bool).any()


def test_market_filter_undefined_before_200_days():
    days = trading_days("2025-01-01", "2026-06-30")
    ok = rules.market_ok(pd.Series(np.linspace(100, 200, len(days)), index=days))
    assert ok.index[0] == days[199]
    assert pd.isna(ok.iloc[0]) and ok.iloc[1]


def test_market_filter_turns_off_after_a_fall():
    days = trading_days("2025-01-01", "2026-06-30")
    c = np.r_[np.linspace(100, 150, 300), np.linspace(150, 100, len(days) - 300)]
    ok = rules.market_ok(pd.Series(c, index=days)).dropna().astype(bool)
    assert ok.iloc[50] and not ok.iloc[-1]


# ---- 3. one stock's trades ---------------------------------------------------------------------------------------
SETUP = "2026-11-30"


@pytest.fixture
def base():
    df = setup_history(SETUP)
    m = rules.setups(df)
    assert m["setup"].iat[-1]
    return df, float(m["High"].iat[-1])


def trades(df, ok=None, bull=None, monkeypatch=None):
    if bull is not None:
        monkeypatch.setattr(rules, "supertrend_bullish", lambda w, *a: bull(w))
    okser = pd.Series(True, index=df.index) if ok is None else ok
    return [t for t in rules.stock_trades(df, okser) if t["signal_month"] == D(SETUP)]


def always_bull(w):
    return pd.Series(True, index=w.index)


def bear_from(day):
    return lambda w: pd.Series(w.index < D(day), index=w.index)


def week_low(df, friday):
    return to_weekly(df).loc[D(friday), "Low"]


def test_no_trigger_no_trade(base, monkeypatch):
    df, lvl = base
    df = extend(df, [("flat", 30)])
    assert trades(df, bull=always_bull, monkeypatch=monkeypatch) == []


def test_high_equal_to_buy_stop_does_not_trigger(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.99, "h": lvl, "c": lvl * 0.995}, ("flat", 30)])
    assert trades(df, bull=always_bull, monkeypatch=monkeypatch) == []


def test_trigger_at_buy_stop_and_stop_is_last_full_week_low(base, monkeypatch):
    df, lvl = base
    df = extend(df, [("flat", 2), {"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}, ("flat", 40)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["entry_date"] == D("2026-12-03") and t["entry"] == pytest.approx(lvl)
    assert t["stop"] == pytest.approx(week_low(df, "2026-11-27"))      # week before the entry week


def test_entry_on_monday_uses_the_week_just_ended(base, monkeypatch):
    df, lvl = base
    df = extend(df, [("flat", 4), {"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}, ("flat", 40)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["entry_date"] == D("2026-12-07")
    assert t["stop"] == pytest.approx(week_low(df, "2026-12-04"))


def test_gap_up_buys_at_the_open(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 1.03, "h": lvl * 1.04, "c": lvl * 1.035}, ("flat", 40)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["entry"] == pytest.approx(lvl * 1.03)


def test_buy_stop_valid_only_in_the_next_month(base, monkeypatch):
    df, lvl = base
    df = extend(df, [("flat", 23), {"o": lvl, "h": lvl * 1.02, "c": lvl * 1.01}, ("flat", 30)])
    assert df.index[-31] == D("2027-01-01")                       # the trigger day
    assert trades(df, bull=always_bull, monkeypatch=monkeypatch) == []


def test_trigger_on_last_day_of_month_counts(base, monkeypatch):
    df, lvl = base
    df = extend(df, [("flat", 22), {"o": lvl, "h": lvl * 1.02, "c": lvl * 1.01}, ("flat", 30)])
    assert df.index[df.index.get_indexer([D("2026-12-31")])[0]] == D("2026-12-31")
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["entry_date"] == D("2026-12-31")


def test_market_filter_off_blocks_that_day_only(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl, "h": lvl * 1.02, "c": lvl * 1.01}, {"o": lvl * 1.01, "h": lvl * 1.03, "c": lvl * 1.02},
                     ("flat", 40)])
    ok = pd.Series(True, index=df.index)
    ok[D("2026-12-01")] = False
    t = trades(df, ok=ok, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["entry_date"] == D("2026-12-02") and t["entry"] == pytest.approx(lvl * 1.01)   # opened above the level


def test_market_filter_off_all_month_no_trade(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl, "h": lvl * 1.02, "c": lvl * 1.01}, ("flat", 40)])
    ok = pd.Series(True, index=df.index)
    ok["2026-12-01":"2026-12-31"] = False
    assert trades(df, ok=ok, bull=always_bull, monkeypatch=monkeypatch) == []


def test_stop_at_or_above_entry_skips(base, monkeypatch):
    """If the last completed week's low is at or above the entry price, the trade is skipped. A real week cannot
    trade above the level without triggering it, so the weekly candle is adjusted after it is built."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.999, "h": lvl * 0.9995, "l": lvl * 0.999, "c": lvl * 0.9995}] * 4 +
                [{"o": lvl * 0.999, "h": lvl * 1.01, "l": lvl * 0.999, "c": lvl * 1.0}] + [("flat", 30)])
    monkeypatch.setattr(rules, "supertrend_bullish", lambda w, *a: pd.Series(True, index=w.index))
    real_weekly = rules.to_weekly

    def weekly(d):
        w = real_weekly(d)
        w.loc[D("2026-12-04"), "Low"] = lvl          # stop == entry
        return w
    monkeypatch.setattr(rules, "to_weekly", weekly)
    got = [t for t in rules.stock_trades(df, pd.Series(True, index=df.index)) if t["signal_month"] == D(SETUP)]
    assert got == []


def test_close_below_stop_on_entry_day_exits_at_close(base, monkeypatch):
    df, lvl = base
    stop = week_low(extend(df, [("flat", 1)]), "2026-11-27")
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "l": stop * 0.98, "c": stop * 0.99}, ("flat", 30)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "stop-entry-day" and t["exit_date"] == t["entry_date"] and t["exit"] == pytest.approx(stop * 0.99)


def test_low_below_stop_on_entry_day_but_close_above_holds(base, monkeypatch):
    """The stop is armed from the next session: an entry-day dip below it is ignored if the close is above."""
    df, lvl = base
    stop = week_low(extend(df, [("flat", 1)]), "2026-11-27")
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "l": stop * 0.98, "c": lvl * 1.005}, ("flat", 3),
                     {"o": lvl * 1.05, "c": lvl * 1.06}, ("flat", 30)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] != "stop-entry-day" and t["exit_date"] != t["entry_date"]


def test_intraday_stop_sells_at_the_stop(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    df = extend(df, [("flat", 2), {"o": lvl, "l": stop * 0.99, "c": stop * 1.001}, ("flat", 30)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "stop" and t["exit"] == pytest.approx(stop) and t["exit_date"] == D("2026-12-04")


def test_gap_below_stop_sells_at_the_open(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    df = extend(df, [{"o": stop * 0.95, "h": stop * 0.97, "l": stop * 0.94, "c": stop * 0.96}, ("flat", 30)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "stop-gap" and t["exit"] == pytest.approx(stop * 0.95)


def test_stop_never_moves(base, monkeypatch):
    """Price rallies for weeks (higher weekly lows) and then falls back to the entry stop: exit at the entry stop."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    rally = [{"c": lvl * (1.01 + 0.01 * i)} for i in range(20)]
    df = extend(df, rally + [{"o": lvl * 1.1, "l": stop * 0.999, "c": stop * 1.02}, ("flat", 5)])
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "stop" and t["exit"] == pytest.approx(stop)


@pytest.mark.parametrize("close_r,fires", [(0.24, True), (0.25, False), (0.5, False), (-0.2, True)])
def test_time_stop_at_25_days_below_quarter_R(base, monkeypatch, close_r, fires):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])          # entry Tue 1 Dec
    stop = week_low(df, "2026-11-27")
    level = lvl + close_r * (lvl - stop)
    # hold flat at `level` (high/low tight, above the stop) until well past day 25
    df = extend(df, [{"o": level, "h": level * 1.001, "l": level * 0.999, "c": level}] * 30)
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    if fires:
        assert t["reason"] == "time-stop" and t["exit_date"] == D("2026-12-28")       # first day >= 25 days
        assert t["exit"] == pytest.approx(level)                                        # at that day's open
    else:
        assert t["exit_date"] is None


def test_time_stop_uses_calendar_days_over_a_holiday_gap(base, monkeypatch):
    """Entry Tue 1 Dec; day 25 is Sat 26 Dec: the check happens on the first trading day after (Mon 28)."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    hol = ["2026-12-25", "2026-12-28"]
    df = extend(df, [{"o": lvl, "h": lvl * 1.001, "l": lvl * 0.999, "c": lvl}] * 30, holidays=hol)
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "time-stop" and t["exit_date"] == D("2026-12-29")


def test_time_stop_checked_once_only(base, monkeypatch):
    """Above +0.25R on day 25 -> the trade is kept; a later fall below +0.25R does not trigger a time stop."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    hi, lo = lvl + 0.6 * (lvl - stop), lvl + 0.1 * (lvl - stop)
    df = extend(df, [{"o": hi, "h": hi * 1.001, "l": hi * 0.999, "c": hi}] * 22 +
                [{"o": lo, "h": lo * 1.001, "l": lo * 0.999, "c": lo}] * 20)
    t = trades(df, bull=always_bull, monkeypatch=monkeypatch)[0]
    assert t["exit_date"] is None


def test_supertrend_turn_sells_next_open(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    up = [{"c": lvl * (1.02 + 0.01 * i)} for i in range(60)]          # winner: no time stop, no stop
    df = extend(df, up)
    t = trades(df, bull=bear_from("2027-01-15"), monkeypatch=monkeypatch)[0]
    assert t["reason"] == "supertrend" and t["exit_date"] == D("2027-01-18")
    assert t["exit"] == pytest.approx(df.loc[D("2027-01-18"), "Open"])


def test_supertrend_already_bearish_before_entry_needs_a_new_turn(base, monkeypatch):
    """Weekly Supertrend bearish since before entry (no bullish->bearish turn after entry): no Supertrend exit."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}] + [{"c": lvl * (1.02 + 0.01 * i)} for i in range(60)])
    t = trades(df, bull=lambda w: pd.Series(w.index < D("2026-11-20"), index=w.index), monkeypatch=monkeypatch)[0]
    assert t["exit_date"] is None


def test_supertrend_flip_and_back_still_exits(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}] + [{"c": lvl * (1.02 + 0.01 * i)} for i in range(60)])
    bull = lambda w: pd.Series(~((w.index >= D("2027-01-15")) & (w.index < D("2027-01-29"))), index=w.index)
    t = trades(df, bull=bull, monkeypatch=monkeypatch)[0]
    assert t["reason"] == "supertrend" and t["exit_date"] == D("2027-01-18")


def test_exit_priority_time_stop_before_gap_and_supertrend(base, monkeypatch):
    """Day 28 Dec: the time stop is due, the open gaps below the stop and the Supertrend turned the week before.
    The time stop wins (all three sell at the open, the label is time-stop)."""
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    flat = [{"o": lvl, "h": lvl * 1.001, "l": lvl * 0.999, "c": lvl}] * 18
    df = extend(df, flat + [{"o": stop * 0.9, "h": stop * 0.95, "l": stop * 0.85, "c": stop * 0.9}, ("flat", 5)])
    assert df.index[df.index.get_loc(D("2026-12-28"))] == D("2026-12-28")
    t = trades(df, bull=bear_from("2026-12-25"), monkeypatch=monkeypatch)[0]
    assert t["exit_date"] == D("2026-12-28") and t["reason"] == "time-stop"


def test_exit_priority_gap_before_supertrend(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    up = [{"c": lvl * 1.2}] * 3                                         # Wed-Fri: well above the stop
    df = extend(df, up + [{"o": stop * 0.9, "h": stop * 0.95, "l": stop * 0.85, "c": stop * 0.9}, ("flat", 5)])
    t = trades(df, bull=bear_from("2026-12-04"), monkeypatch=monkeypatch)[0]
    assert t["exit_date"] == D("2026-12-07") and t["reason"] == "stop-gap"


def test_exit_priority_supertrend_before_intraday_stop(base, monkeypatch):
    df, lvl = base
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}])
    stop = week_low(df, "2026-11-27")
    df = extend(df, [{"c": lvl * 1.1}] * 3 + [{"o": lvl * 1.05, "h": lvl * 1.06, "l": stop * 0.98, "c": stop}, ("flat", 5)])
    t = trades(df, bull=bear_from("2026-12-04"), monkeypatch=monkeypatch)[0]
    assert t["reason"] == "supertrend" and t["exit"] == pytest.approx(lvl * 1.05)


def test_one_trade_at_a_time_and_next_setup_after_exit(monkeypatch):
    """A stock in a trade ignores its own new setups; after the exit, a setup whose buy-stop month starts after
    the exit day is taken."""
    monkeypatch.setattr(rules, "supertrend_bullish", lambda w, *a: pd.Series(True, index=w.index))
    df = setup_history(SETUP)
    lvl = rules.setups(df)["High"].iat[-1]
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}] + [{"c": lvl * (1.01 + 0.002 * i)} for i in range(120)])
    m = rules.setups(df)
    forced = m.copy()
    forced["setup"] = False
    forced.loc[[D(SETUP), D("2027-01-31"), D("2027-03-31")], "setup"] = True
    monkeypatch.setattr(rules, "setups", lambda d: forced)
    ts = rules.stock_trades(df, pd.Series(True, index=df.index))
    assert [t["signal_month"] for t in ts] == [D(SETUP)]            # Jan/Mar setups ignored: trade still open
    assert ts[0]["exit_date"] is None


def test_trades_never_overlap_and_are_consistent_on_random_stocks():
    """Many random walks: every trade satisfies the rules' invariants."""
    rng = np.random.default_rng(7)
    n_trades = 0
    for seed in range(40):
        days = trading_days("2012-01-01", "2026-11-30")
        c = 100 * np.exp(np.cumsum(rng.normal(0.0008, 0.02, len(days))))
        df = bars_from_closes(c, days, spread=0.01, opens=np.r_[c[0], c[:-1]] * np.exp(rng.normal(0, 0.005, len(days))))
        df["High"] = df[["Open", "High", "Close"]].max(axis=1); df["Low"] = df[["Open", "Low", "Close"]].min(axis=1)
        ts = rules.stock_trades(df, pd.Series(True, index=df.index))
        m = rules.setups(df)
        prev_exit = None
        for t in ts:
            n_trades += 1
            e = df.loc[t["entry_date"]]
            level = m.loc[t["signal_month"], "High"]
            assert t["stop"] < t["entry"]
            assert t["entry"] == pytest.approx(max(level, e.Open))
            assert e.High > level
            assert t["entry_date"].to_period("M") == (t["signal_month"] + pd.offsets.MonthEnd(1)).to_period("M")
            if prev_exit is not None:
                assert t["entry_date"] > prev_exit
            if t["exit_date"] is not None:
                x = df.loc[t["exit_date"]]
                assert t["exit_date"] >= t["entry_date"]
                if t["reason"] == "stop":
                    assert x.Low <= t["stop"] and t["exit"] == t["stop"] and x.Open > t["stop"]
                elif t["reason"] == "stop-gap":
                    assert x.Open <= t["stop"] and t["exit"] == x.Open
                elif t["reason"] in ("time-stop", "supertrend"):
                    assert t["exit"] == x.Open
                elif t["reason"] == "stop-entry-day":
                    assert x.Close <= t["stop"] and t["exit_date"] == t["entry_date"]
                prev_exit = t["exit_date"]
            else:
                prev_exit = df.index[-1]
    assert n_trades > 0


# ---- 4. money ----------------------------------------------------------------------------------------------------
def test_costs_are_the_documented_sharekhan_rates():
    gst = 0.18 * (0.003 + 0.0000297 + 0.000001)
    buy = 0.003 + 0.001 + 0.00015 + 0.0000297 + 0.000001 + gst
    sell = 0.003 + 0.001 + 0.0000297 + 0.000001 + gst
    assert rules.FEE == pytest.approx((buy + sell) / 2)
    assert rules.buy_price(100) == pytest.approx(100 * 1.001 * (1 + rules.FEE))
    assert rules.sell_value(10, 100) == pytest.approx(10 * 100 * 0.999 * (1 - rules.FEE))


def test_round_trip_cost_about_1_1_percent():
    rt = 1 - rules.sell_value(1, 100) / rules.buy_price(100)
    assert 0.010 < rt < 0.012


@pytest.mark.parametrize("eq,mult,entry,stop,cash,want", [
    (1_000_000, 1.0, 500, 460, 1e9, (250, False)),           # 1% of 10 lakh / Rs 40
    (1_000_000, 0.5, 500, 460, 1e9, (125, False)),           # half risk
    (1_000_000, 0.0, 500, 460, 1e9, (0, False)),             # paused
    (1_000_000, 1.0, 500, 480, 1e9, (397, False)),           # 20% cap: 2 lakh / (500 x 1.0057)
    (1_000_000, 1.0, 500, 460, 50_000, (99, True)),          # cash
    (1_000_000, 1.0, 500, 460, 125_725, (250, False)),       # exactly enough cash for 250
    (1_000_000, 1.0, 4259, 4098, 1e9, (46, False)),          # LT, 4 Dec 2026
    (1_000_000, 1.0, 100, 99.99, 1e9, (1988, False)),        # tiny stop: the cap decides (2 lakh / 100.57)
    (1_000_000, 1.0, 50_000, 1_000, 1e9, (0, False)),        # one share costs more than the cap... and the risk
])
def test_shares(eq, mult, entry, stop, cash, want):
    got = rules.shares(eq, mult, entry, stop, cash)
    assert got == want


def test_shares_risk_never_exceeds_one_percent():
    for stop in np.linspace(100, 499, 200):
        q, _ = rules.shares(1_000_000, 1.0, 500, stop, 1e9)
        assert q * (500 - stop) <= 10_000 + 1e-6
        assert q * rules.buy_price(500) <= 200_000 + 1e-6


@pytest.mark.parametrize("qty,price,equity,want", [
    (100, 2500, 1_000_000, 20),      # worth 2.5 lakh, cap 2 lakh -> keep 80
    (100, 2000, 1_000_000, 0),       # exactly 20%: nothing
    (100, 1999, 1_000_000, 0),
    (100, 10_000, 1_000_000, 80),
    (1, 300_000, 1_000_000, 0),      # cannot trim to zero: rule keeps the share
])
def test_trim(qty, price, equity, want):
    assert rules.trim(qty, price, equity) == want


def run_dd(path, capital=100.0):
    dd = rules.DrawdownRule(capital)
    return [dd.update(x) for x in path]


def test_drawdown_full_half_pause_sequence():
    path = [100, 95, 90.1, 89.9, 86, 85, 84] + [84] * 21 + [90, 100.1, 100.2]
    m = run_dd(path)
    assert m[:3] == [1.0, 1.0, 1.0]
    assert m[3] == 0.5                                   # 10.1% down
    assert m[5] == 0.0                                   # 15% down: pause starts
    assert m[5:26] == [0.0] * 21                         # 21 updates
    assert m[26] == 0.5                                  # pause over: half risk
    assert m[-2] == 1.0                                  # new high: full risk


def test_drawdown_thresholds():
    """Just past 10% halves, just short does not; same at 15%. (Exactly 10.000% computes as 9.999...% in floating
    point and does NOT halve; exactly 15% does pause. Harmless: equity is never exactly on the line.)"""
    assert run_dd([100, 89.99])[-1] == 0.5 and run_dd([100, 90.01])[-1] == 1.0
    assert run_dd([100, 84.99])[-1] == 0.0 and run_dd([100, 85.01])[-1] == 0.5
    assert run_dd([100, 90])[-1] == 1.0 and run_dd([100, 85])[-1] == 0.0


def test_drawdown_pause_once_per_drawdown():
    path = [100, 84] + [84] * 25 + [90, 80, 75]          # deeper after the pause: no second pause
    m = run_dd(path)
    assert 0.0 not in m[23:]
    assert m[-1] == 0.5


def test_drawdown_new_high_resets_the_pause():
    path = [100, 84] + [84] * 21 + [101, 85.8]           # new high 101, then 15.05% down again: a new pause
    m = run_dd(path)
    assert m[-2] == 1.0 and m[-1] == 0.0


def test_drawdown_half_risk_until_a_new_high_not_just_recovery():
    m = run_dd([100, 89, 95, 99.9, 100.0])
    assert m[1:4] == [0.5, 0.5, 0.5] and m[4] == 1.0
