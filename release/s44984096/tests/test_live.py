"""live.py scenario tests: every command and every kind of day, on a synthetic market with a temp account.

World: stock AAA gives a setup at the 30 Nov 2026 close (buy-stop = November high); the index trends up (market
filter on). Tests extend AAA's December with the price path they need and run the real commands."""
import json

import numpy as np
import pandas as pd
import pytest

import live, rules, data
from conftest import extend, setup_history, bars_from_closes, trading_days
from indicators import to_weekly

D = pd.Timestamp
SETUP = "2026-11-30"


@pytest.fixture
def world(market, account):
    """Returns build(rows, sym='AAA', capital=1e6, init='2026-11-02') -> (account, level)."""
    def build(rows=(("flat", 40),), sym="AAA", capital=1_000_000, init="2026-11-02", extra=None):
        df = setup_history(SETUP)
        lvl = float(rules.setups(df)["High"].iat[-1])
        rows = [r(lvl) if callable(r) else r for r in rows]
        df = extend(df, list(rows))
        market.add(sym, df)
        for s, d in (extra or {}).items():
            market.add(s, d)
        market.index_like(df.index)
        account("init", "--capital", capital, "--date", init)
        return account, lvl, df
    return build


def stop_before(df, day):
    w = to_weekly(df[df.index < D(day)])
    return float(w[w.index < D(day)]["Low"].iat[-1])


def order(plan, sym="AAA"):
    return next(o for o in plan["orders"] if o["symbol"] == sym)


# ---- init / cash -------------------------------------------------------------------------------------------------
def test_init_creates_account(world):
    acct, _, _ = world()
    st = acct.state
    assert (st["capital"], st["cash"], st["peak"], st["halved"], st["pause_left"]) == (1e6, 1e6, 1e6, False, 0)
    assert acct.journal.action.tolist() == ["init"]


def test_init_refuses_existing_account_unless_forced(world):
    acct, _, _ = world()
    with pytest.raises(SystemExit):
        acct("init", "--capital", 5)
    acct("init", "--capital", 5, "--force")
    assert acct.state["cash"] == 5


def test_commands_need_an_account(market, account):
    with pytest.raises(SystemExit):
        account("cash", 100)


def test_cash_command(world):
    acct, _, _ = world()
    acct("cash", 1003250)
    assert acct.state["cash"] == 1003250 and acct.journal.action.iloc[-1] == "cash"


# ---- month-end report: setups and orders -------------------------------------------------------------------------
def test_month_end_report_lists_the_setup(world):
    acct, lvl, df = world()
    out, plan = acct.report(SETUP)
    assert "[MONTH END]" in out and "AAA.NS" in out
    o = order(plan)
    assert o["buy_stop"] == pytest.approx(lvl) and o["setup_month"] == SETUP and o["valid_until"] == "2026-12-31"
    assert o["stop"] == pytest.approx(stop_before(df, "2026-12-01"))
    want = rules.shares(1e6, 1.0, lvl, o["stop"], np.inf)[0]
    assert o["qty"] == want and want > 0
    assert acct.journal.action.iloc[-1] == "setups" and acct.journal.note.iloc[-1] == "AAA"


def test_month_end_not_friday_warns_about_chartink(world):
    acct, _, _ = world()
    out, _ = acct.report(SETUP)                      # Mon 30 Nov 2026
    assert "Month end is not a Friday" in out


def test_no_setups_in_the_middle_of_the_month(world):
    acct, _, _ = world()
    out, plan = acct.report("2026-11-27")
    assert plan["orders"] == [] and "[MONTH END]" not in out


def test_orders_carry_over_and_stop_follows_the_last_full_week(world):
    acct, lvl, df = world()
    acct.report(SETUP)
    _, p1 = acct.report("2026-12-03")               # Thu: tomorrow Fri, still the week ending 27 Nov
    _, p2 = acct.report("2026-12-04")               # Fri: tomorrow Mon, the week ending 4 Dec is complete
    assert order(p1)["stop"] == pytest.approx(stop_before(df, "2026-12-04"))
    assert order(p2)["stop"] == pytest.approx(stop_before(df, "2026-12-07"))
    assert order(p2)["stop"] != order(p1)["stop"]


def test_triggered_order_reported_with_date_and_price(world):
    acct, lvl, df = world([("flat", 2), lambda l: {"o": l * 0.99, "h": l * 1.01, "c": l * 1.005}, ("flat", 30)])
    acct.report(SETUP)
    out, plan = acct.report("2026-12-04")
    o = order(plan)
    assert o["trig_date"] == "2026-12-03" and o["trig_price"] == pytest.approx(lvl) and o["qty"] == 0
    assert "TRIGGERED 03 Dec" in out


def test_gap_up_trigger_price_is_the_open(world):
    acct, lvl, _ = world([lambda l: {"o": l * 1.04, "h": l * 1.05, "c": l * 1.045}, ("flat", 30)])
    acct.report(SETUP)
    _, plan = acct.report("2026-12-02")
    assert order(plan)["trig_price"] == pytest.approx(lvl * 1.04)


def test_trigger_ignored_while_market_filter_off(world, market):
    acct, lvl, df = world([lambda l: {"o": l * 0.99, "h": l * 1.01, "c": l * 0.98}, ("flat", 30)])
    idx = market.daily[rules.MARKET_INDEX]
    c = idx.Close.to_numpy().copy()
    k = idx.index.get_loc(D(SETUP))
    c[k] = c[k - 1] * 0.5                                     # index crashes on 30 Nov: filter off for 1 Dec
    market.daily[rules.MARKET_INDEX] = bars_from_closes(c, idx.index)
    acct.report(SETUP)
    out, plan = acct.report("2026-12-02")
    assert order(plan)["trig_date"] is None                   # the 1 Dec trade through the buy-stop did not count


def test_market_filter_status_line(world, market):
    acct, _, _ = world()
    out, plan = acct.report(SETUP)
    assert "ON: buy-stops live" in out and plan["market_on"] is True
    idx = market.daily[rules.MARKET_INDEX]
    c = idx.Close.to_numpy().copy()
    c[idx.index.get_loc(D("2026-12-01"))] = c[0] * 0.1
    market.daily[rules.MARKET_INDEX] = bars_from_closes(c, idx.index)
    out, plan = acct.report("2026-12-01")
    assert "OFF: pause all buy-stops" in out and plan["market_on"] is False


def test_stop_above_buy_stop_is_marked_skip(world, monkeypatch):
    acct, lvl, _ = world()
    monkeypatch.setattr(live, "stop_for", lambda df, day: (lvl * 1.01, D("2026-11-27")))
    out, plan = acct.report(SETUP)
    assert order(plan)["stop_above"] is True and "stop above buy-stop: skip" in out


def test_orders_expire_after_their_month(world):
    acct, _, _ = world([("flat", 40)])
    acct.report(SETUP)
    _, plan = acct.report("2026-12-30")
    assert order(plan)                                       # still valid on 31 Dec
    _, plan = acct.report("2026-12-31")                     # month end: new scan; AAA has no new setup
    assert all(o["setup_month"] != SETUP for o in plan["orders"])


def test_setup_ignored_for_a_stock_already_held(world):
    acct, lvl, df = world()
    acct("buy", "AAA", lvl, 10, "--date", "2026-11-30")
    _, plan = acct.report(SETUP)
    assert plan["orders"] == []


def test_be_series_note(world, market):
    market.be = {"AAA.NS"}
    acct, _, _ = world()
    out, _ = acct.report(SETUP)
    assert "BE series" in out


def test_only_nifty500_members_scanned(world, market):
    market.timeline = [("2000-01-01", set())]               # AAA not a member
    acct, _, _ = world()
    _, plan = acct.report(SETUP)
    assert plan["orders"] == []


def test_stock_joining_next_month_is_scanned(world, market):
    """Setups use this month's members plus next month-end's (a stock entering the index in December)."""
    market.timeline = [("2000-01-01", set()), ("2026-12-15", {"AAA"})]
    acct, _, _ = world()
    _, plan = acct.report(SETUP)
    assert [o["symbol"] for o in plan["orders"]] == ["AAA"]


# ---- sizing ------------------------------------------------------------------------------------------------------
def test_quantity_follows_equity_and_risk_mode(world):
    acct, lvl, _ = world()
    acct("cash", 2_000_000)
    _, plan = acct.report(SETUP)
    o = order(plan)
    assert o["qty"] == rules.shares(2e6, 1.0, lvl, o["stop"], np.inf)[0]
    st = acct.state; st.update(halved=True, peak=2_100_000)          # 4.8% below the high: still half risk
    json.dump(st, open(acct.dir / "state.json", "w"))
    _, plan = acct.report("2026-12-01")
    o = order(plan)
    assert plan["mult"] == 0.5 and o["qty"] == rules.shares(2e6, 0.5, lvl, o["stop"], np.inf)[0]


def test_quantity_is_capped_at_20_percent(world):
    acct, lvl, _ = world()
    _, plan = acct.report(SETUP)
    o = order(plan)
    assert o["qty"] * rules.buy_price(lvl) <= 200_000


def test_paused_account_shows_zero_quantity(world):
    acct, lvl, _ = world()
    st = acct.state; st.update(pause_left=10, pause_used=True); json.dump(st, open(acct.dir / "state.json", "w"))
    out, plan = acct.report(SETUP)
    assert plan["mult"] == 0.0 and order(plan)["qty"] == 0 and "PAUSED" in out


# ---- buy / sell --------------------------------------------------------------------------------------------------
def test_buy_sets_stop_cash_and_removes_order(world):
    acct, lvl, df = world([("flat", 2), lambda l: {"o": l * 0.99, "h": l * 1.01, "c": l * 1.005}, ("flat", 30)])
    acct.report(SETUP)
    out = acct("buy", "AAA", round(lvl, 2), 50, "--date", "2026-12-03")
    p = acct.positions.iloc[0]
    assert p.symbol == "AAA.NS" and p.qty == 50 and p.entry == pytest.approx(round(lvl, 2))
    assert p.stop == pytest.approx(stop_before(df, "2026-12-03"))
    assert acct.state["cash"] == pytest.approx(1e6 - 50 * round(lvl, 2) * (1 + rules.FEE))
    assert pd.read_csv(acct.dir / "orders.csv").empty or "AAA.NS" not in set(pd.read_csv(acct.dir / "orders.csv").symbol)
    assert "Time-stop check: first trading day on or after Mon 28 Dec 2026" in out
    j = acct.journal.iloc[-1]
    assert (j.action, j.symbol, j.qty) == ("buy", "AAA.NS", 50) and j.note.startswith(f"stop {p.stop:.2f}")


def test_buy_refused_when_stop_not_below_price(world):
    acct, lvl, df = world()
    with pytest.raises(SystemExit) as e:
        acct("buy", "AAA", stop_before(df, "2026-12-03") * 0.99, 10, "--date", "2026-12-03")
    assert "not below the price" in str(e.value)
    assert acct.positions.empty


def test_buy_symbol_without_suffix_or_lowercase(world):
    acct, lvl, _ = world()
    acct("buy", "aaa", lvl, 5, "--date", "2026-12-03")
    assert acct.positions.symbol.iloc[0] == "AAA.NS"


def test_full_sell(world):
    acct, lvl, _ = world()
    px = round(lvl, 2)
    acct("buy", "AAA", px, 10, "--date", "2026-12-03")
    p = acct.positions.iloc[0]
    out = acct("sell", "AAA", px + 10, "--why", "supertrend", "--date", "2026-12-20")
    assert acct.positions.empty
    r = 10 / (px - p.stop)
    assert f"{r:+.2f}R" in out
    cash = 1e6 - 10 * px * (1 + rules.FEE) + 10 * (px + 10) * (1 - rules.FEE)
    assert acct.state["cash"] == pytest.approx(cash)
    j = acct.journal.iloc[-1]
    assert j.action == "sell" and j.qty == 10 and j.note.startswith("supertrend;")


def test_part_sell(world):
    acct, lvl, _ = world()
    acct("buy", "AAA", round(lvl, 2), 10, "--date", "2026-12-03")
    acct("sell", "AAA", round(lvl, 2) * 1.2, "--qty", 4, "--why", "trim")
    assert acct.positions.qty.iloc[0] == 6


def test_sell_not_held(world):
    acct, _, _ = world()
    with pytest.raises(SystemExit):
        acct("sell", "ZZZ", 1.0)


# ---- exits in the report -----------------------------------------------------------------------------------------
def held_world(world, rows, buy_day="2026-12-01"):
    acct, lvl, df = world(rows)
    acct("buy", "AAA", round(lvl, 2), 100, "--date", buy_day)
    return acct, lvl, df


def test_time_stop_listed_once_when_due(world, monkeypatch):
    monkeypatch.setattr(live, "supertrend_bullish", lambda w, *a: pd.Series(True, index=w.index))
    acct, lvl, df = held_world(world, [lambda l: {"o": l, "h": l * 1.005, "c": l}, ("flat", 40)])
    out, _ = acct.report("2026-12-24")              # tomorrow 25 Dec (synthetic data trades): 24 days
    assert "time stop" not in out
    out, _ = acct.report("2026-12-25")              # tomorrow Mon 28 Dec: 27 days
    assert "SELL at the open" in out and "time stop" in out
    out, _ = acct.report("2026-12-28")
    assert "time stop" not in out                   # checked once only


def test_time_stop_keep_when_above_quarter_R(world, monkeypatch):
    monkeypatch.setattr(live, "supertrend_bullish", lambda w, *a: pd.Series(True, index=w.index))
    acct, lvl, df = held_world(world, [lambda l: {"o": l, "h": l * 1.005, "c": l}] +
                               [lambda l: {"o": l * 1.1, "h": l * 1.11, "l": l * 1.09, "c": l * 1.1}] * 40)
    out, _ = acct.report("2026-12-25")
    assert "keep" in out and "time stop passed" in out


def test_supertrend_exit_on_friday_report(world, monkeypatch):
    monkeypatch.setattr(live, "supertrend_bullish", lambda w, *a: pd.Series(w.index < D("2026-12-11"), index=w.index))
    acct, lvl, df = held_world(world, [lambda l: {"o": l, "h": l * 1.06, "c": l * 1.05}] +
                               [lambda l: {"c": l * 1.1}] * 40)
    out, _ = acct.report("2026-12-10")             # Thursday: the week is not finished
    assert "Supertrend" not in out
    out, _ = acct.report("2026-12-11")             # Friday close: week finished, turned bearish
    assert "weekly Supertrend turned bearish, week ending 11 Dec" in out and "OVERDUE" not in out


def test_supertrend_exit_overdue_if_missed(world, monkeypatch):
    monkeypatch.setattr(live, "supertrend_bullish", lambda w, *a: pd.Series(w.index < D("2026-12-11"), index=w.index))
    acct, lvl, df = held_world(world, [lambda l: {"o": l, "h": l * 1.06, "c": l * 1.05}] +
                               [lambda l: {"c": l * 1.1}] * 40)
    out, _ = acct.report("2026-12-14")             # Monday: the sale was due at today's open
    assert "OVERDUE" in out
    out, _ = acct.report("2026-12-15")
    assert "OVERDUE" in out


def test_supertrend_turn_before_entry_ignored(world, monkeypatch):
    monkeypatch.setattr(live, "supertrend_bullish", lambda w, *a: pd.Series(w.index < D("2026-11-20"), index=w.index))
    acct, lvl, df = held_world(world, [lambda l: {"o": l, "h": l * 1.06, "c": l * 1.05}] + [lambda l: {"c": l * 1.1}] * 40)
    out, _ = acct.report("2026-12-11")
    assert "Supertrend turned" not in out


def test_month_end_trim_listed(world, monkeypatch):
    monkeypatch.setattr(live, "supertrend_bullish", lambda w, *a: pd.Series(True, index=w.index))
    acct, lvl, df = world([lambda l: {"o": l, "h": l * 1.005, "c": l}] + [lambda l: {"c": l * 3}] * 40)
    acct("buy", "AAA", round(lvl, 2), 1500, "--date", "2026-12-01")
    out, _ = acct.report("2026-12-31")
    assert "SELL" in out and "20% cap" in out
    out, _ = acct.report("2026-12-30")
    assert "20% cap" not in out                    # only at month end


def test_equity_values_positions_at_the_close(world):
    acct, lvl, df = world()
    acct("buy", "AAA", round(lvl, 2), 10, "--date", "2026-12-01")
    out, plan = acct.report("2026-12-04")
    close = df.loc[D("2026-12-04"), "Close"]
    assert plan["equity"] == pytest.approx(acct.state["cash"] + 10 * close)
    assert plan["positions"] == 1


# ---- drawdown state across days ----------------------------------------------------------------------------------
def test_report_twice_same_day_counts_once(world):
    acct, _, _ = world()
    st = acct.state; st.update(pause_left=5, pause_used=True, last_report="2026-11-27")
    json.dump(st, open(acct.dir / "state.json", "w"))
    acct.report(SETUP)
    a = acct.state["pause_left"]
    acct.report(SETUP)
    assert acct.state["pause_left"] == a


def test_pause_counts_skipped_report_days(world):
    """No report on 1-3 Dec: on the 4 Dec report the pause is 4 trading days shorter, not 1."""
    acct, _, _ = world()
    st = acct.state; st.update(pause_left=10, pause_used=True, last_report=SETUP)
    json.dump(st, open(acct.dir / "state.json", "w"))
    acct.report("2026-12-04")
    assert acct.state["pause_left"] == 10 - 4


def test_loss_halves_risk_then_new_high_restores(world):
    acct, lvl, df = world()
    acct("cash", 880_000)                          # equity 12% below the 10 lakh high
    _, plan = acct.report(SETUP)
    assert plan["mult"] == 0.5 and acct.state["halved"]
    acct("cash", 1_010_000)
    _, plan = acct.report("2026-12-01")
    assert plan["mult"] == 1.0 and acct.state["peak"] == 1_010_000


# ---- calendar ----------------------------------------------------------------------------------------------------
def test_last_data_day_uses_holiday_list_for_tomorrow(world):
    acct, _, df = world([("flat", 3)])             # data ends Thu 3 Dec
    out, plan = acct.report("2026-12-03")
    assert plan["tomorrow"] == "2026-12-04"


def test_missing_holiday_list_warns(world, monkeypatch):
    acct, _, df = world([("flat", 3)])
    monkeypatch.setattr(data, "next_trading_day", lambda d: D("2027-01-04"))
    out, _ = acct.report("2026-12-03")
    assert "No NSE holiday list for 2027" in out


def test_week_end_flag_before_a_friday_holiday(world, market):
    """Thursday before a Friday holiday counts as the week's last session."""
    acct, _, df = world([("flat", 30)])
    idx = market.daily[rules.MARKET_INDEX]
    keep = idx.index != D("2026-12-11")
    market.daily[rules.MARKET_INDEX] = idx[keep]
    market.daily["AAA.NS"] = market.daily["AAA.NS"][market.daily["AAA.NS"].index != D("2026-12-11")]
    out, plan = acct.report("2026-12-10")
    assert "[WEEK END]" in out and plan["tomorrow"] == "2026-12-14"


# ---- corporate actions -------------------------------------------------------------------------------------------
def test_split_while_held_adjusts_position(world, market):
    acct, lvl, df = world([lambda l: {"o": l, "h": l * 1.005, "c": l}, ("flat", 30)])
    acct("buy", "AAA", round(lvl, 2), 100, "--date", "2026-12-01")
    p0 = acct.positions.iloc[0]
    acct.report("2026-12-02")                                  # records nothing new (ref_close already set)
    halved = market.daily["AAA.NS"].copy()
    halved[["Open", "High", "Low", "Close"]] /= 2               # Yahoo back-adjusts a 1:1 bonus
    market.daily["AAA.NS"] = halved
    out, _ = acct.report("2026-12-10")
    p = acct.positions.iloc[0]
    assert "RE-PLACE STOP" in out and "x2" in out
    assert p.qty == 200 and p.entry == pytest.approx(p0.entry / 2) and p.stop == pytest.approx(p0.stop / 2)
    out, _ = acct.report("2026-12-11")
    assert "RE-PLACE STOP" not in out                         # adjusted once


def test_odd_history_change_flagged_for_check(world, market):
    acct, lvl, df = world([lambda l: {"o": l, "h": l * 1.005, "c": l}, ("flat", 30)])
    acct("buy", "AAA", round(lvl, 2), 100, "--date", "2026-12-01")
    d = market.daily["AAA.NS"].copy()
    d[["Open", "High", "Low", "Close"]] /= 1.7
    market.daily["AAA.NS"] = d
    out, _ = acct.report("2026-12-10")
    assert "CHECK" in out and "not a standard ratio" in out


def test_overnight_crash_flagged(world):
    acct, lvl, df = world([lambda l: {"o": l, "h": l * 1.005, "c": l}, ("flat", 3),
                           lambda l: {"o": l * 0.6, "h": l * 0.62, "l": l * 0.58, "c": l * 0.6}, ("flat", 20)])
    acct("buy", "AAA", round(lvl, 2), 100, "--date", "2026-12-01")
    acct.report("2026-12-01")
    out, _ = acct.report("2026-12-07")
    assert "DECIDE" in out and "below the previous close" in out


# ---- outputs -----------------------------------------------------------------------------------------------------
def test_plan_json_complete(world):
    acct, _, _ = world()
    _, plan = acct.report(SETUP)
    assert set(plan) >= {"day", "tomorrow", "market_on", "equity", "cash", "mult", "positions", "max_positions", "orders"}
    assert set(order(plan)) == {"symbol", "setup_month", "buy_stop", "stop", "qty", "valid_until", "trig_date",
                                "trig_price", "stop_above"}


def test_pdf_and_dashboard_written(market, tmp_path, monkeypatch):
    """The real PDF and dashboard (not stubbed) are produced without error."""
    from conftest import Live
    acct = Live(tmp_path / "real", monkeypatch, fast=False)
    df = setup_history(SETUP)
    df = extend(df, [("flat", 10)])
    market.add("AAA", df).index_like(df.index)
    acct("init", "--capital", 1000000, "--date", "2026-11-02")
    acct("buy", "AAA", round(float(rules.setups(df)["High"].iat[-1]) if False else df.loc[D("2026-12-01"), "Close"], 2), 10, "--date", "2026-12-01")
    acct.report(SETUP)
    acct.report("2026-12-04")
    assert (tmp_path / "real" / "reports" / "2026-12-04.pdf").stat().st_size > 1000
    html = (tmp_path / "real" / "dashboard.html").read_text()
    assert "S44984096" in html and "AAA" in html
