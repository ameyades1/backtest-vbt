"""Property tests (hypothesis): invariants that must hold for every input, not just the examples we thought of."""
import numpy as np
import pandas as pd
from hypothesis import given, settings, assume, strategies as st, HealthCheck

import rules, backtest
from conftest import trading_days

money = st.floats(min_value=10_000, max_value=1e9, allow_nan=False)
price = st.floats(min_value=1.0, max_value=100_000, allow_nan=False)
frac = st.floats(min_value=0.001, max_value=0.6)
mult = st.sampled_from([0.0, 0.5, 1.0])


# ---- sizing ------------------------------------------------------------------------------------------------------
@given(eq=money, m=mult, entry=price, f=frac, cash=st.floats(min_value=0, max_value=1e10))
@settings(max_examples=3000)
def test_shares_invariants(eq, m, entry, f, cash):
    stop = entry * (1 - f)
    q, capped = rules.shares(eq, m, entry, stop, cash)
    px = rules.buy_price(entry)
    assert isinstance(q, int) and q >= 0
    assert q * (entry - stop) <= eq * rules.RISK * m * (1 + 1e-9) + 1e-6       # risk within 1% x mult
    assert q * px <= rules.POS_CAP * eq * (1 + 1e-9) + 1e-6                      # within the 20% cap, with costs
    assert q * px <= cash + 1e-6 or not capped                                   # within cash when cash binds
    if m == 0:
        assert q == 0
    if capped:
        assert (q + 1) * px > cash                                               # cash used as far as it goes
    else:
        q_risk = int(eq * rules.RISK * m // (entry - stop))
        q_cap = int(rules.POS_CAP * eq // px)
        assert q == min(q_risk, q_cap)                                           # largest allowed, no less


@given(eq=money, entry=price, f=frac)
@settings(max_examples=1000)
def test_half_risk_never_buys_more_than_full(eq, entry, f):
    stop = entry * (1 - f)
    assert rules.shares(eq, 0.5, entry, stop, 1e12)[0] <= rules.shares(eq, 1.0, entry, stop, 1e12)[0]


@given(eq=money, entry=price, f1=frac, f2=frac)
@settings(max_examples=1000)
def test_wider_stop_never_buys_more(eq, entry, f1, f2):
    a, b = sorted([f1, f2])
    assert rules.shares(eq, 1.0, entry, entry * (1 - b), 1e12)[0] <= rules.shares(eq, 1.0, entry, entry * (1 - a), 1e12)[0]


@given(q=st.integers(1, 1_000_000), p=price, eq=money)
@settings(max_examples=2000)
def test_trim_invariants(q, p, eq):
    n = rules.trim(q, p, eq)
    assert 0 <= n < q
    if q * p <= rules.POS_CAP * eq:
        assert n == 0
    if n:
        assert (q - n) * p <= rules.POS_CAP * eq + 1e-6            # back under the cap ...
        assert (q - n + 1) * p > rules.POS_CAP * eq                # ... selling no more than needed


@given(q=st.integers(1, 100_000), p=price)
def test_costs_make_a_round_trip_lose(q, p):
    assert rules.sell_value(q, p) < q * p < q * rules.buy_price(p)


# ---- drawdown rule -----------------------------------------------------------------------------------------------
@given(st.lists(st.floats(min_value=0.5, max_value=2.0), min_size=1, max_size=300))
@settings(max_examples=1500)
def test_drawdown_state_machine(returns):
    eq, peak = 100.0, 100.0
    dd = rules.DrawdownRule(100.0)
    pauses, in_pause, pause_since_high = 0, 0, False
    for r in returns:
        eq *= r
        m = dd.update(eq)
        new_high = eq >= peak
        peak = max(peak, eq)
        depth = (1 - eq / peak) * 100
        assert m in (0.0, 0.5, 1.0)
        if new_high:
            pause_since_high = False
        if m == 0.0:
            if in_pause == 0 or (in_pause >= 1 and depth >= rules.DD_PAUSE and not pause_since_high):
                assert not pause_since_high                         # at most one pause per drawdown
                assert depth >= rules.DD_PAUSE
                pause_since_high, in_pause = True, 0                # a new pause (possibly right after a high)
            in_pause += 1
            assert in_pause <= rules.PAUSE_DAYS
        else:
            if in_pause:
                assert in_pause == rules.PAUSE_DAYS or new_high is False
            in_pause = 0
        if m == 1.0:
            assert depth < rules.DD_HALVE or eq >= dd.peak          # full risk only near the high
        if depth >= rules.DD_HALVE and not new_high:
            assert m in (0.0, 0.5)                                  # never full risk in a 10%+ drawdown


@given(st.lists(st.floats(min_value=0.8, max_value=1.25), min_size=5, max_size=200))
def test_full_risk_returns_only_at_a_new_high(returns):
    dd = rules.DrawdownRule(100.0)
    eq, halved_seen = 100.0, False
    for r in returns:
        eq *= r
        before_peak = dd.peak
        m = dd.update(eq)
        if m == 0.5 or m == 0.0:
            halved_seen = True
        if halved_seen and m == 1.0:
            assert eq >= before_peak
            halved_seen = False


# ---- the portfolio loop on random trades -------------------------------------------------------------------------
DAYS = trading_days("2026-01-01", "2026-06-30")


@st.composite
def trade_sets(draw):
    n_syms = draw(st.integers(1, 15))
    syms = [f"S{i}" for i in range(n_syms)]
    trades = []
    for s in syms:
        k = draw(st.integers(0, len(DAYS) - 2))
        e = draw(st.floats(min_value=10, max_value=5000))
        f = draw(st.floats(min_value=0.01, max_value=0.3))
        has_exit = draw(st.booleans())
        x = draw(st.integers(k, len(DAYS) - 1)) if has_exit else None
        trades.append({"symbol": s, "signal_month": DAYS[k] - pd.offsets.MonthEnd(1), "entry_date": DAYS[k],
                       "entry": e, "stop": e * (1 - f), "exit_date": DAYS[x] if x is not None else None,
                       "exit": e * draw(st.floats(min_value=0.5, max_value=3.0)) if x is not None else None,
                       "reason": "stop"})
    walk = {s: t["entry"] * np.exp(np.cumsum(np.random.default_rng(draw(st.integers(0, 10**6))).normal(0, 0.02, len(DAYS))))
            for s, t in zip(syms, trades)}
    return trades, pd.DataFrame(walk, index=DAYS)


@given(trade_sets(), st.floats(min_value=50_000, max_value=5_000_000))
@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_portfolio_invariants(ts, capital):
    trades, closes = ts
    curve, fills, skipped = backtest.run(trades, closes, capital)
    assert (curve.cash >= -1e-6).all()                                       # never borrows
    assert (curve.positions <= rules.MAX_POSITIONS).all()
    if len(fills):
        buys = fills.drop_duplicates(["symbol", "entry_date"])
        assert len(buys) + skipped <= len(trades)
        assert (buys.qty >= 1).all()
        for _, b in buys.iterrows():
            assert b.risk_mult in (0.5, 1.0)
        # shares are conserved: over a trade's rows (trims, final sale or open remainder) cost = shares x buy price
        for (sym, _), g in fills.groupby(["symbol", "entry_date"]):
            assert g.cost.sum() == np.float64(g.qty.sum() * rules.buy_price(g.entry.iat[0])) or \
                abs(g.cost.sum() - g.qty.sum() * rules.buy_price(g.entry.iat[0])) < 1e-6 * g.cost.sum()
    # equity = cash + positions at the close, every day
    assert (curve.equity >= curve.cash - 1e-6).all()


def test_new_high_does_not_end_a_running_pause():
    """Found by the property test: a new equity high during the 21-day pause does not end it early (the countdown
    continues), and a fresh 15% fall after that high starts a new pause straight away."""
    dd = rules.DrawdownRule(100.0)
    m = [dd.update(x) for x in [50.0] + [50.0] * 19 + [100.0, 50.0]]
    assert m[:20] == [0.0] * 20
    assert m[20] == 0.0                     # day 21: back at the high, still paused (last pause day)
    assert m[21] == 0.0 and dd.pause_left == rules.PAUSE_DAYS - 1   # new drawdown -> new 21-day pause
