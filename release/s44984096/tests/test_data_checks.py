"""data_checks.py, on its own and inside live.py report (banner, plan.json, re-derived buy-stops, journal_sync)."""
import json

import numpy as np
import pandas as pd
import pytest

import data_checks as dc
import journal_sync, live, rules
from conftest import bars_from_closes, trading_days, setup_history, extend

D = pd.Timestamp
DAYS = trading_days("2026-09-01", "2026-12-04")


def frame(c=None):
    return bars_from_closes(np.full(len(DAYS), 100.0) if c is None else c, DAYS)


def levels(probs):
    return [(l, s) for l, s, _ in probs]


def test_clean_frame_has_no_problems():
    assert dc.check_frame("A", frame(), DAYS[-1], held=True) == []


def test_missing_day_is_error_when_held_warn_when_order():
    f = frame().drop(DAYS[-1])
    assert levels(dc.check_frame("A", f, DAYS[-1], held=True)) == [("error", "A")]
    assert levels(dc.check_frame("A", f, DAYS[-1], held=False)) == [("warn", "A")]


@pytest.mark.parametrize("col,val,text", [("Close", np.nan, "missing prices"), ("Close", 0.0, "zero or negative"),
                                          ("Low", 120.0, "inconsistent candle"), ("High", 50.0, "inconsistent candle")])
def test_bad_prices_are_errors(col, val, text):
    f = frame()
    f.loc[DAYS[-3], col] = val
    probs = dc.check_frame("A", f, DAYS[-1], held=False)
    assert any(l == "error" and text in t for l, _, t in probs)


def test_duplicate_dates_error():
    f = pd.concat([frame(), frame().iloc[[-1]]])
    assert any("duplicate" in t for _, _, t in dc.check_frame("A", f, DAYS[-1], True))


def test_empty_frame():
    assert levels(dc.check_frame("A", pd.DataFrame(), DAYS[-1], True)) == [("error", "A")]


@pytest.mark.parametrize("gap,flag", [(0.6, True), (0.76, False), (1.3, True), (1.2, False)])
def test_big_overnight_move_warns(gap, flag):
    c = np.full(len(DAYS), 100.0)
    f = frame(c)
    f.loc[DAYS[-1], ["Open", "Low", "Close"]] = [100 * gap, 100 * gap * 0.99, 100 * gap]
    f.loc[DAYS[-1], "High"] = max(100.0, 100 * gap) * 1.01
    probs = dc.check_frame("A", f, DAYS[-1], held=True)
    assert any(l == "warn" and "opened" in t for l, _, t in probs) is flag


def test_index_checks():
    idx = frame().Close
    assert dc.check_index(idx, DAYS[-1], live_run=True, today="2026-12-05") == []
    assert levels(dc.check_index(idx, DAYS[-1], live_run=True, today="2026-12-12")) == [("error", "INDEX")]   # stale
    assert dc.check_index(idx, DAYS[-1], live_run=False, today="2027-06-01") == []                            # --date: ok
    assert levels(dc.check_index(idx.drop(DAYS[-1]), DAYS[-1], live_run=False)) == [("error", "INDEX")]


def test_history_rewrite_detected_from_snapshot(tmp_path):
    f = {"A": frame(), "B": frame()}
    assert dc.run(tmp_path, DAYS[-1], f["A"].Close, f, set(), live_run=False) == []
    g = {"A": frame(np.full(len(DAYS), 50.0)), "B": frame()}                  # A's whole history halved
    probs = dc.run(tmp_path, DAYS[-1], g["A"].Close, g, set(), live_run=False)
    assert [(l, s) for l, s, t in probs] == [("warn", "A")] and "x2.000" in probs[0][2]
    assert dc.run(tmp_path, DAYS[-1], g["A"].Close, g, set(), live_run=False) == []   # once only: snapshot updated


def test_small_revisions_ignored(tmp_path):
    f = {"A": frame()}
    dc.run(tmp_path, DAYS[-1], f["A"].Close, f, set(), live_run=False)
    g = {"A": frame(np.full(len(DAYS), 100.3))}                               # 0.3%: dividend-type noise
    assert dc.run(tmp_path, DAYS[-1], g["A"].Close, g, set(), live_run=False) == []


def test_banner_only_for_errors():
    assert dc.banner([("warn", "A", "x")]) is None
    b = dc.banner([("error", "A", "no candle"), ("warn", "B", "y")])
    assert b.startswith("DATA PROBLEM") and "A: no candle" in b and "B:" not in b


# ---- inside live.py report ---------------------------------------------------------------------------------------
@pytest.fixture
def held(market, account):
    df = setup_history("2026-11-30")
    lvl = float(rules.setups(df)["High"].iat[-1])
    df = extend(df, [{"o": lvl, "h": lvl * 1.005, "c": lvl}, ("flat", 10)])
    market.add("AAA", df).index_like(df.index)
    account("init", "--capital", 1000000, "--date", "2026-11-02")
    return account, market, lvl


def test_report_banner_when_held_stock_has_no_candle(held):
    acct, market, lvl = held
    acct("buy", "AAA", round(lvl, 2), 10, "--date", "2026-12-01")
    market.daily["AAA.NS"] = market.daily["AAA.NS"].drop(D("2026-12-04"))
    out, plan = acct.report("2026-12-04")
    assert "DATA PROBLEM: do not act on this list" in out
    assert plan["data_ok"] is False and plan["data_problems"][0][:2] == ["error", "AAA.NS"]


def test_report_clean_data_ok(held):
    acct, market, lvl = held
    acct.report("2026-11-30")
    out, plan = acct.report("2026-12-01")
    assert plan["data_ok"] is True and "DATA PROBLEM" not in out


def test_buy_stop_re_derived_after_a_bonus(held):
    """TECHM case: a 1:1 bonus mid-month halves the history; the stored buy-stop must follow."""
    acct, market, lvl = held
    acct.report("2026-11-30")
    d = market.daily["AAA.NS"].copy()
    d[["Open", "High", "Low", "Close"]] /= 2
    market.daily["AAA.NS"] = d
    out, plan = acct.report("2026-12-02")
    o = plan["orders"][0]
    assert o["buy_stop"] == pytest.approx(lvl / 2) and "buy-stop moved" in out
    od = pd.read_csv(acct.dir / "orders.csv")
    assert od.buy_stop.iat[0] == pytest.approx(lvl / 2)
    out, _ = acct.report("2026-12-03")
    assert "buy-stop moved" not in out


def test_journal_sync_refuses_a_bad_data_day(tmp_path):
    from test_journal_sync import make_workbook
    x = tmp_path / "j.xlsx"; make_workbook(x)
    live_dir = tmp_path / "live"; live_dir.mkdir()
    json.dump({"day": "2026-12-04", "data_ok": False, "data_problems": [["error", "AAA.NS", "no candle"]],
               "orders": []}, open(live_dir / "plan.json", "w"))
    b = x.read_bytes()
    assert journal_sync.run(live_dir, x) == []
    assert x.read_bytes() == b
