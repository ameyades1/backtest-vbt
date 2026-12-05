"""indicators.py against independent, deliberately plain reference implementations (loops, textbook formulas),
on synthetic series with known answers and on random walks; plus candle building (weekly/monthly)."""
import numpy as np
import pandas as pd
import pytest

import indicators as I
from conftest import bars_from_closes, trading_days


# ---- reference implementations (written from the textbook definitions, not from indicators.py) --------------
def ref_ema(x, span):
    a, out, prev = 2 / (span + 1), [], None
    for i, v in enumerate(x):
        prev = v if prev is None else a * v + (1 - a) * prev
        out.append(prev if i >= span - 1 else np.nan)
    return np.array(out)


def ref_rma(x, n):
    """Wilder smoothing seeded with the first value (what pandas ewm(alpha=1/n, adjust=False) does)."""
    out, prev, seen = [], None, 0
    for v in x:
        if np.isnan(v):
            out.append(np.nan); continue
        prev = v if prev is None else prev + (v - prev) / n
        seen += 1
        out.append(prev if seen >= n else np.nan)
    return np.array(out)


def ref_rsi(c, n=14):
    d = np.r_[np.nan, np.diff(c)]
    up, dn = ref_rma(np.where(np.isnan(d), np.nan, np.maximum(d, 0)), n), ref_rma(np.where(np.isnan(d), np.nan, np.maximum(-d, 0)), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return 100 - 100 / (1 + up / dn)


def tv_rsi(c, n=14):
    """TradingView's ta.rsi: Wilder RMA seeded with the simple average of the first n changes."""
    d = np.diff(c)
    up, dn = np.maximum(d, 0), np.maximum(-d, 0)
    out = [np.nan] * len(c)
    au, ad = up[:n].mean(), dn[:n].mean()
    out[n] = 100 - 100 / (1 + au / ad) if ad else 100.0
    for i in range(n, len(d)):
        au, ad = (au * (n - 1) + up[i]) / n, (ad * (n - 1) + dn[i]) / n
        out[i + 1] = 100 - 100 / (1 + au / ad) if ad else 100.0
    return np.array(out)


def ref_stoch_rsi(c, n_rsi=14, n_st=14, k=3, d=3):
    r = ref_rsi(c, n_rsi)
    raw = np.full(len(c), np.nan)
    for i in range(len(c)):
        w = r[max(0, i - n_st + 1): i + 1]
        if i >= n_st - 1 and not np.isnan(w).any():
            lo, hi = w.min(), w.max()
            raw[i] = (r[i] - lo) / (hi - lo) * 100 if hi > lo else np.nan
    K = np.array([raw[i - k + 1: i + 1].mean() if i >= k - 1 else np.nan for i in range(len(c))])
    D = np.array([K[i - d + 1: i + 1].mean() if i >= d - 1 else np.nan for i in range(len(c))])
    return K, D


def ref_atr(h, l, c, n):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    return ref_rma(np.array(tr), n)


def pine_supertrend(h, l, c, n, m):
    """TradingView Pine v4 supertrend (trend 1 = bullish), the version Chartink and Zerodha copy."""
    a = ref_atr(h, l, c, n)
    src = (h + l) / 2
    up, dn = src - m * a, src + m * a
    trend = np.ones(len(c), int)
    for i in range(1, len(c)):
        if np.isnan(a[i]) or np.isnan(a[i - 1]):
            continue
        if c[i - 1] > up[i - 1]:
            up[i] = max(up[i], up[i - 1])
        if c[i - 1] < dn[i - 1]:
            dn[i] = min(dn[i], dn[i - 1])
        t = trend[i - 1]
        trend[i] = 1 if (t == -1 and c[i] > dn[i - 1]) else -1 if (t == 1 and c[i] < up[i - 1]) else t
    return trend == 1, a


def walk(n, seed, start=100.0, vol=0.02, drift=0.0005):
    r = np.random.default_rng(seed)
    return start * np.exp(np.cumsum(r.normal(drift, vol, n)))


# ---- EMA / SMA ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("span", [3, 21, 61])
def test_ema_matches_reference(seed, span):
    x = walk(400, seed)
    got = I.ema(pd.Series(x), span).to_numpy()
    np.testing.assert_allclose(got, ref_ema(x, span), rtol=1e-12, equal_nan=True)


def test_ema_empty_until_span_bars():
    e = I.ema(pd.Series(np.arange(1.0, 70.0)), 61)
    assert e.iloc[:60].isna().all() and not np.isnan(e.iloc[60])


def test_ema_of_constant_is_constant():
    assert np.allclose(I.ema(pd.Series([50.0] * 100), 21).dropna(), 50.0)


def test_sma_values_and_warmup():
    s = I.sma(pd.Series([1.0, 2, 3, 4, 5]), 3)
    assert s.iloc[:2].isna().all()
    assert list(s.iloc[2:]) == [2.0, 3.0, 4.0]


# ---- RSI ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(8))
def test_rsi_matches_reference(seed):
    x = walk(300, seed)
    np.testing.assert_allclose(I.rsi(pd.Series(x)).to_numpy(), ref_rsi(x), rtol=1e-10, atol=1e-10, equal_nan=True)


@pytest.mark.parametrize("seed", range(8))
def test_rsi_converges_to_tradingview(seed):
    """KNOWN DIFFERENCE. Our Wilder averages start from the first change; TradingView/Chartink start from the
    average of the first 14. The gap shrinks with history: up to ~25 points at bar 14, a few points at bar 50,
    < 0.1 at bar 100 and < 0.003 from bar 150. On MONTHLY bars a stock with 5-8 years of history (setups need 61
    months for the EMA) can differ from Chartink by up to a few RSI points: borderline setups may disagree."""
    x = walk(300, seed)
    d = np.abs(I.rsi(pd.Series(x)).to_numpy() - tv_rsi(x))
    assert np.nanmax(d[150:]) < 0.003
    assert np.nanmax(d[100:]) < 0.1
    assert np.nanmax(d[14:30]) > 1          # the early gap is real: if this fails, the seeding changed


def test_rsi_bounds_and_extremes():
    up = I.rsi(pd.Series(np.arange(1.0, 50.0)))
    assert np.allclose(up.dropna(), 100.0)                     # only gains
    dn = I.rsi(pd.Series(np.arange(50.0, 1.0, -1)))
    assert np.allclose(dn.dropna(), 0.0)                       # only losses
    r = I.rsi(pd.Series(walk(500, 3)))
    assert ((r.dropna() >= 0) & (r.dropna() <= 100)).all()


def test_rsi_known_value():
    """Alternating +1/-1 changes: average gain = average loss after warm-up -> RSI near 50."""
    x = 100 + np.cumsum(np.tile([1.0, -1.0], 100))
    assert abs(I.rsi(pd.Series(x)).iloc[-1] - 50) < 2


def test_rsi_flat_prices_is_nan_not_crash():
    r = I.rsi(pd.Series([100.0] * 40))
    assert r.dropna().empty


def test_rsi_warmup_is_n_bars():
    r = I.rsi(pd.Series(walk(40, 1)), 14)
    assert r.iloc[:14].isna().all() and not np.isnan(r.iloc[14])


# ---- Stochastic RSI ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(8))
def test_stoch_rsi_matches_reference(seed):
    x = walk(300, seed)
    K, D = I.stoch_rsi(pd.Series(x))
    rK, rD = ref_stoch_rsi(x)
    np.testing.assert_allclose(K.to_numpy(), rK, rtol=1e-9, atol=1e-9, equal_nan=True)
    np.testing.assert_allclose(D.to_numpy(), rD, rtol=1e-9, atol=1e-9, equal_nan=True)


def test_stoch_rsi_range_and_d_is_average_of_k():
    K, D = I.stoch_rsi(pd.Series(walk(400, 11)))
    k, d = K.dropna(), D.dropna()
    assert ((k >= 0) & (k <= 100)).all() and ((d >= 0) & (d <= 100)).all()
    np.testing.assert_allclose(D.iloc[-1], K.iloc[-3:].mean())


def test_stoch_rsi_warmup():
    """%K needs 14 (RSI) + 13 (stochastic window) + 2 (smoothing) bars; %D 2 more."""
    K, D = I.stoch_rsi(pd.Series(walk(60, 2)))
    assert K.first_valid_index() == 14 + 13 + 2
    assert D.first_valid_index() == 14 + 13 + 4


def test_stoch_rsi_persistent_june_2020():
    """The chart value the release tests pin (PERSISTENT monthly, June 2020: %K 34.7, %D 30.0), recomputed here
    from the same monthly closes with the reference implementation, if the price cache is available."""
    import data
    try:
        d = data.load(["PERSISTENT.NS"])["PERSISTENT.NS"][:"2020-06-30"]
    except Exception:
        pytest.skip("price cache not available")
    c = I.to_monthly(d)["Close"].to_numpy()
    K, D = ref_stoch_rsi(c)
    assert round(K[-1], 1) == 34.7 and round(D[-1], 1) == 30.0


# ---- ATR and Supertrend ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(5))
def test_atr_matches_reference(seed):
    c = walk(200, seed)
    b = bars_from_closes(c, trading_days("2020-01-01", "2030-01-01")[:200], spread=0.01)
    got = I.atr(b, 10).to_numpy()
    want = ref_atr(b.High.to_numpy(), b.Low.to_numpy(), b.Close.to_numpy(), 10)
    # pandas uses true range from bar 1 (bar 0 has no previous close: high-low), same as the reference
    np.testing.assert_allclose(got[10:], want[10:], rtol=1e-9)


@pytest.mark.parametrize("seed", range(12))
def test_supertrend_matches_pine_after_first_flip(seed):
    """Same flips as TradingView's supertrend once both have flipped at least once (they start from different
    initial trends: Pine bullish, ours 'not bullish' until the first upward break)."""
    c = walk(300, seed, vol=0.04)
    b = bars_from_closes(c, trading_days("2015-01-01", "2030-01-01")[:300], spread=0.02)
    ours = I.supertrend_bullish(b, 10, 3.0).to_numpy()
    pine, a = pine_supertrend(b.High.to_numpy(), b.Low.to_numpy(), b.Close.to_numpy(), 10, 3.0)
    changes = np.flatnonzero(ours[1:] != ours[:-1])
    if not len(changes):
        pytest.skip("no flip in this walk")
    start = changes[0] + 1
    np.testing.assert_array_equal(ours[start:], pine[start:])


def test_supertrend_false_until_atr_exists():
    b = bars_from_closes(walk(30, 1), trading_days("2020-01-01", "2021-01-01")[:30])
    s = I.supertrend_bullish(b, 10, 3.0)
    assert not s.iloc[:9].any()


def test_supertrend_turns_bearish_on_a_crash_and_bullish_on_a_rally():
    c = np.r_[np.linspace(100, 200, 60), np.linspace(200, 120, 15), np.linspace(120, 220, 40)]
    b = bars_from_closes(c, trading_days("2015-01-01", "2030-01-01")[:len(c)], spread=0.01)
    s = I.supertrend_bullish(b, 10, 3.0).to_numpy()
    assert s[59] and not s[74] and s[-1]


# ---- weekly and monthly candles ----------------------------------------------------------------------------------
def test_weekly_candles_friday_labels_and_values():
    days = trading_days("2026-11-02", "2026-11-13")            # two full weeks, Mon-Fri
    b = bars_from_closes(np.arange(1.0, 11.0), days)
    w = I.to_weekly(b)
    assert list(w.index) == [pd.Timestamp("2026-11-06"), pd.Timestamp("2026-11-13")]
    assert w.Open.iat[0] == b.Open.iat[0] and w.Close.iat[0] == b.Close.iat[4]
    assert w.High.iat[1] == b.High.iloc[5:10].max() and w.Low.iat[1] == b.Low.iloc[5:10].min()
    assert w.Volume.iat[0] == b.Volume.iloc[:5].sum()


def test_weekly_candle_with_friday_holiday_is_labelled_friday():
    days = trading_days("2026-11-23", "2026-11-27", holidays=["2026-11-27"])
    w = I.to_weekly(bars_from_closes([1.0, 2, 3, 4], days))
    assert list(w.index) == [pd.Timestamp("2026-11-27")] and w.Close.iat[0] == 4


def test_week_without_trading_is_dropped():
    days = trading_days("2026-11-02", "2026-11-20")
    days = days[~((days >= "2026-11-09") & (days <= "2026-11-13"))]
    w = I.to_weekly(bars_from_closes(np.arange(1.0, len(days) + 1), days))
    assert pd.Timestamp("2026-11-13") not in w.index and len(w) == 2


def test_monthly_candles_month_end_labels():
    days = trading_days("2026-09-01", "2026-11-30")
    b = bars_from_closes(np.arange(1.0, len(days) + 1), days)
    m = I.to_monthly(b)
    assert list(m.index) == [pd.Timestamp("2026-09-30"), pd.Timestamp("2026-10-31"), pd.Timestamp("2026-11-30")]
    oct_ = b.loc["2026-10"]
    assert (m.Open.iat[1], m.Close.iat[1]) == (oct_.Open.iat[0], oct_.Close.iat[-1])
    assert m.High.iat[1] == oct_.High.max() and m.Low.iat[1] == oct_.Low.min()


def test_indicators_use_only_past_bars():
    """No look-ahead: changing the last bar never changes any earlier indicator value."""
    c = walk(300, 5)
    days = trading_days("2015-01-01", "2030-01-01")[:300]
    b1 = bars_from_closes(c, days)
    c2 = c.copy(); c2[-1] *= 1.5
    b2 = bars_from_closes(c2, days)
    for f in (lambda b: I.rsi(b.Close), lambda b: I.stoch_rsi(b.Close)[0], lambda b: I.stoch_rsi(b.Close)[1],
              lambda b: I.ema(b.Close, 61), lambda b: I.atr(b, 10), lambda b: I.supertrend_bullish(b).astype(float)):
        x1, x2 = f(b1).to_numpy()[:-1], f(b2).to_numpy()[:-1]
        np.testing.assert_array_equal(np.nan_to_num(x1, nan=-1), np.nan_to_num(x2, nan=-1))
