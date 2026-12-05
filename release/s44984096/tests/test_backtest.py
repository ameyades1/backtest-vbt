"""backtest.py: the portfolio loop (slots, order of entries, cash, drawdown rule, exits, month-end trims, idle-cash
interest, open positions at the end) with hand-checked rupee amounts, plus all_trades() membership filtering."""
import numpy as np
import pandas as pd
import pytest

import backtest, rules
from conftest import trading_days, setup_history, extend

D = pd.Timestamp
RATE = (1 + rules.LIQUID_RATE / 100) ** (1 / 252) - 1


def closes_for(syms, days, price=100.0):
    return pd.DataFrame({s: price for s in syms}, index=pd.DatetimeIndex(days))


def tr(sym, entry_date, entry=100.0, stop=90.0, exit_date=None, exit=None, reason="stop"):
    return {"symbol": sym, "signal_month": D(entry_date) - pd.offsets.MonthEnd(1), "entry_date": D(entry_date),
            "entry": entry, "stop": stop, "exit_date": D(exit_date) if exit_date else None, "exit": exit, "reason": reason}


DAYS = trading_days("2026-01-01", "2026-03-31")


def test_one_trade_rupee_exact():
    c = closes_for(["A"], DAYS)
    c.loc[D("2026-01-20"):, "A"] = 110.0
    t = tr("A", "2026-01-05", 100, 90, "2026-02-10", 120, "supertrend")
    curve, fills, skipped = backtest.run([t], c, capital=100_000)
    cash = 100_000.0
    for d in DAYS:
        cash *= 1 + RATE
        if d == D("2026-01-05"):
            q = int(100_000 * 0.01 // 10)                       # 100 shares on a Rs 10 stop
            q = min(q, int(0.2 * prev // rules.buy_price(100)))
            cost = q * rules.buy_price(100)
            cash -= cost
        if d == D("2026-02-10"):
            cash += rules.sell_value(q, 120)
        prev = curve.loc[d, "equity"]
    assert q == 100
    f = fills.iloc[0]
    assert f.qty == 100 and f.cost == pytest.approx(100 * rules.buy_price(100))
    assert f.proceeds == pytest.approx(rules.sell_value(100, 120))
    assert curve.cash.iloc[-1] == pytest.approx(cash, rel=1e-12)
    held = curve.loc[D("2026-01-20"), "equity"] - curve.loc[D("2026-01-20"), "cash"]
    assert held == pytest.approx(100 * 110)                     # valued at the close
    assert skipped == 0


def test_idle_cash_earns_the_liquid_rate():
    curve, fills, _ = backtest.run([], closes_for(["A"], DAYS), capital=100_000)
    assert curve.cash.iloc[-1] == pytest.approx(100_000 * (1 + RATE) ** len(DAYS))
    assert (curve.positions == 0).all()


def test_ten_slots_tightest_stop_first():
    syms = [f"S{i:02d}" for i in range(12)]
    ts = [tr(s, "2026-01-05", 100, 100 - (10 + i)) for i, s in enumerate(syms)]  # S00 tightest (10%), S11 widest
    curve, fills, skipped = backtest.run(ts, closes_for(syms, DAYS), capital=10_000_000)
    taken = set(fills.symbol)
    assert taken == set(syms[:10]) and skipped == 2


def test_order_is_by_stop_percent_not_rupees():
    """Cash for about one full position only: the 5% stop (DEAR) is bought in full first, the 10% stop
    (CHEAP, cheaper in rupees of risk per share) gets what is left."""
    ts = [tr("CHEAP", "2026-01-05", 10, 9),          # 10% stop
          tr("DEAR", "2026-01-05", 1000, 950)]       # 5% stop
    c = closes_for(["CHEAP"], DAYS, 10.0).join(closes_for(["DEAR"], DAYS, 1000.0))
    _, fills, _ = backtest.run(ts, c, capital=100_000)
    dear, cheap = (fills[fills.symbol == s].iloc[0] for s in ("DEAR", "CHEAP"))
    assert not dear.capped and dear.qty == 19               # risk allows 20; the 20% cap with costs allows 19
    assert cheap.qty == 1000                                # both fit here
    # cash scarce: six stocks that each want the full 20% (tight stops), prices in reverse order of stop %.
    # Only five fit in full; the one cut to the leftover cash must be the widest stop (6%), whatever its price.
    names = ["P1", "P2", "P3", "P4", "P5", "P6"]
    prices = [5000, 2000, 1000, 500, 100, 10]               # the widest stop is the cheapest share
    ts2 = [tr(n, "2026-01-05", p, p * (1 - (i + 1) / 100)) for i, (n, p) in enumerate(zip(names, prices))]
    c2 = pd.concat([closes_for([n], DAYS, p) for n, p in zip(names, prices)], axis=1)
    _, f2, _ = backtest.run(ts2, c2, capital=1_000_000)
    buys = f2.drop_duplicates(["symbol", "entry_date"]).set_index("symbol")
    assert list(buys.index[buys.capped]) == ["P6"]
    assert not buys.loc[names[:5], "capped"].any()


def test_cash_limits_the_last_buy():
    syms = [f"S{i}" for i in range(6)]
    ts = [tr(s, "2026-01-05", 100, 99) for s in syms]      # each wants the 20% cap: 6 x 20% > 100%
    _, fills, skipped = backtest.run(ts, closes_for(syms, DAYS), capital=100_000)
    buys = fills.drop_duplicates(["symbol", "entry_date"])
    assert buys.capped.sum() == 1 and buys.capped.iloc[-1]     # only the last one is cut to the cash left
    assert buys.cost.sum() <= 100_000 * (1 + RATE) ** 3 + 1e-6  # 1, 2 and 5 Jan: three days of interest
    assert (backtest.run(ts, closes_for(syms, DAYS), capital=100_000)[0].cash >= 0).all()


def test_exits_before_entries_free_a_slot():
    syms = [f"S{i}" for i in range(10)]
    ts = [tr(s, "2026-01-05", 100, 90) for s in syms]         # 10% stops: 1% risk = 1,000 shares = 10% of equity
    ts[0] = tr("S0", "2026-01-05", 100, 90, "2026-01-12", 99)
    ts.append(tr("NEW", "2026-01-12", 100, 90))
    _, fills, skipped = backtest.run(ts, closes_for(syms + ["NEW"], DAYS), capital=10_000_000)
    assert "NEW" in set(fills.symbol) and skipped == 0


def test_same_symbol_not_bought_twice():
    ts = [tr("A", "2026-01-05"), tr("A", "2026-01-05", 101, 95)]
    _, fills, _ = backtest.run(ts, closes_for(["A"], DAYS), capital=100_000)
    assert len(fills) == 1


def test_entry_day_stop_bought_and_sold_same_day():
    t = tr("A", "2026-01-05", 100, 95, "2026-01-05", 94, "stop-entry-day")
    curve, fills, _ = backtest.run([t], closes_for(["A"], DAYS), capital=100_000)
    f = fills.iloc[0]
    assert f.exit_date == D("2026-01-05") and f.proceeds == pytest.approx(rules.sell_value(f.qty, 94))
    assert curve.loc[D("2026-01-05"), "positions"] == 0


def test_drawdown_rule_blocks_and_halves():
    """A 16% loss on day 1 pauses buying for 21 days, then half risk."""
    c = closes_for(["A", "B", "C"], DAYS)
    c.loc[D("2026-01-06"):, "A"] = 20.0                     # A collapses: the account falls about 16%
    ts = [tr("A", "2026-01-05", 100, 99.99)]                  # 20% cap position
    ts += [tr("B", "2026-01-08", 100, 90), tr("C", "2026-02-27", 100, 90)]
    curve, fills, skipped = backtest.run(ts, c, capital=100_000)
    eq = curve.equity
    assert eq.loc[D("2026-01-06")] / 100_000 - 1 < -0.15
    assert "B" not in set(fills.symbol) and skipped >= 1    # inside the pause
    cfill = fills[fills.symbol == "C"].iloc[0]
    assert cfill.risk_mult == 0.5                           # after the pause: half risk


def test_month_end_trim_to_20_percent():
    c = closes_for(["A"], DAYS)
    c.loc[D("2026-01-20"):, "A"] = 300.0                    # triples: about 40%+ of the account
    t = tr("A", "2026-01-05", 100, 99.99)
    curve, fills, _ = backtest.run([t], c, capital=100_000)
    trims = fills[fills.reason == "trim 20%"]
    assert len(trims) >= 1
    first = trims.iloc[0]
    assert first.exit_date == D("2026-01-30") and first.exit == 300.0
    eq = curve.loc[D("2026-01-30"), "equity"]
    after_qty = fills[(fills.reason != "trim 20%")].iloc[0].qty
    assert after_qty * 300 <= 0.2 * eq + 300                  # at most one share over the cap
    total_cost = fills[fills.symbol == "A"].cost.sum()
    assert total_cost == pytest.approx(fills.iloc[0].cost / fills.iloc[0].qty * (first.qty + after_qty))


def test_open_positions_valued_at_last_close():
    c = closes_for(["A"], DAYS)
    c.loc[D("2026-03-31"), "A"] = 105.0
    _, fills, _ = backtest.run([tr("A", "2026-01-05")], c, capital=100_000)
    f = fills.iloc[-1]
    assert pd.isna(f.exit_date) and f.proceeds == pytest.approx(rules.sell_value(f.qty, 105.0))


def test_missing_close_carried_forward_for_valuation():
    c = closes_for(["A"], DAYS)
    c.loc[D("2026-01-15"), "A"] = np.nan                     # no candle that day (suspension)
    curve, _, _ = backtest.run([tr("A", "2026-01-05")], c, capital=100_000)
    q = 100
    held = curve.loc[D("2026-01-15"), "equity"] - curve.loc[D("2026-01-15"), "cash"]
    assert held == pytest.approx(q * 100)


def test_days_before_start_ignored(monkeypatch):
    monkeypatch.setattr(rules, "START", "2026-02-01")
    curve, fills, _ = backtest.run([tr("A", "2026-01-05")], closes_for(["A"], DAYS), capital=100_000)
    assert curve.index[0] == D("2026-02-02") and len(fills) == 0


def test_summary_metrics():
    idx = pd.DatetimeIndex([D("2020-01-01"), D("2021-01-01"), D("2022-01-01")])
    curve = pd.DataFrame({"equity": [100.0, 80.0, 121.0]}, index=idx)
    fills = pd.DataFrame({"symbol": ["A", "B"], "entry_date": [idx[0], idx[1]], "cost": [10.0, 10.0],
                          "proceeds": [15.0, 5.0], "exit_date": [idx[1], None]})
    s = backtest.summary(curve, fills, 100.0)
    years = (idx[-1] - idx[0]).days / 365.25
    assert s["CAGR %"] == pytest.approx((1.21 ** (1 / years) - 1) * 100)
    assert s["Max DD %"] == pytest.approx(-20.0)
    assert (s["Trades"], s["Open"], s["Win % (closed)"]) == (2, 1, 100.0)


def test_all_trades_keeps_only_member_entries(market):
    df = setup_history("2026-11-30")
    lvl = rules.setups(df)["High"].iat[-1]
    df = extend(df, [{"o": lvl * 0.995, "h": lvl * 1.01, "c": lvl * 1.005}, ("flat", 40)])
    market.add("IN", df).add("OUT", df)
    market.index_like(df.index)
    market.timeline = [("2000-01-01", {"IN"})]
    trades, closes = backtest.all_trades()
    assert {t["symbol"] for t in trades} == {"IN.NS"}
    assert set(closes.columns) == {"IN.NS", "OUT.NS"}


def test_trade_skipped_when_not_one_share_fits():
    """A Rs 50,000 share on a 1 lakh account: the 20% cap allows 0 shares, so the signal is skipped."""
    c = closes_for(["A", "B"], DAYS)
    c["A"] = 50_000.0
    curve, fills, skipped = backtest.run([tr("A", "2026-01-05", 50_000, 45_000), tr("B", "2026-01-06")], c, capital=100_000)
    assert skipped == 1 and list(fills.symbol) == ["B"]
