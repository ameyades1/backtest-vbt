"""data.py: point-in-time NIFTY 500 membership, NSE holidays, the cache, and every Yahoo repair step (split gaps,
missing latest close, bad rows, pre-listing junk), with Yahoo replaced by a fake module."""
import sys, types

import numpy as np
import pandas as pd
import pytest

import data

D = pd.Timestamp


# ---- membership --------------------------------------------------------------------------------------------------
@pytest.fixture
def cons(tmp_path, monkeypatch):
    """NIFTY 500 list as of 15 Nov 2026 = {A, B, NEWCO}; changes: NEWCO in / OLDCO out on 1 Jun 2026,
    B in / GONE out on 1 Jan 2020; a change after AS_OF is ignored; an unlisted 'out' is keyed by company name."""
    d = tmp_path / "constituents"; d.mkdir()
    pd.DataFrame({"Symbol": ["A", "B", "NEWCO"], "Series": ["EQ", "EQ", "BE"]}).to_csv(d / "NIFTY500.csv", index=False)
    pd.DataFrame([
        {"date": "2026-06-01", "action": "in", "symbol": "NEWCO", "company": "New Co Ltd"},
        {"date": "2026-06-01", "action": "out", "symbol": "OLDCO", "company": "Old Co Ltd"},
        {"date": "2020-01-01", "action": "in", "symbol": "B", "company": "B Ltd"},
        {"date": "2020-01-01", "action": "out", "symbol": "GONE", "company": "Gone Ltd"},
        {"date": "2020-01-01", "action": "out", "symbol": "", "company": "Unknown Industries Limited"},
        {"date": "2026-12-01", "action": "out", "symbol": "A", "company": "A Ltd"},          # after AS_OF: ignored
    ]).to_csv(d / "NIFTY500_changes.csv", index=False)
    monkeypatch.setattr(data, "CONS", d)
    monkeypatch.setattr(data, "_TIMELINE", None)
    yield d
    data._TIMELINE = None


def test_members_now(cons):
    assert data.members_on("2026-11-30") == {"A.NS", "B.NS", "NEWCO.NS"}


def test_members_before_a_change(cons):
    assert data.members_on("2026-05-29") == {"A.NS", "B.NS", "OLDCO.NS"}
    assert data.members_on("2026-06-01") == {"A.NS", "B.NS", "NEWCO.NS"}        # effective on the change date


def test_members_before_the_oldest_change(cons):
    assert data.members_on("2019-06-30") == {"A.NS", "GONE.NS", "OLDCO.NS"}     # unknown symbol not returned


def test_ever_members_includes_removed_stocks(cons):
    assert data.ever_members() == ["A.NS", "B.NS", "GONE.NS", "NEWCO.NS", "OLDCO.NS"]


def test_member_table(cons):
    days = pd.DatetimeIndex([D("2019-12-31"), D("2020-01-01"), D("2026-05-29"), D("2026-06-01")])
    t = data.member_table(days, ["B.NS", "OLDCO.NS", "NEWCO.NS"])
    assert list(t["B.NS"]) == [False, True, True, True]
    assert list(t["OLDCO.NS"]) == [True, True, True, False]
    assert list(t["NEWCO.NS"]) == [False, False, False, True]


def test_change_after_as_of_ignored(cons):
    assert "A.NS" in data.members_on("2027-01-01")


def test_norm_company_names():
    assert data._norm("Larsen & Toubro Ltd.") == data._norm("Larsen and Toubro Limited")
    assert data._norm("The Tata Power Co. Ltd (TPCL)") == "tata power"


def test_real_constituent_files_are_consistent():
    """The checked-in lists: about 500 names now, membership changes over time, every change has a date/action."""
    data._TIMELINE = None
    tl = data.timeline()
    now = data.members_on(pd.Timestamp.today())
    assert 480 <= len(now) <= 520
    assert len(tl) > 10
    ch = pd.read_csv(data.CONS / "NIFTY500_changes.csv")
    assert set(ch.action) <= {"in", "out"} and ch.date.notna().all()


# ---- NSE calendar ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("day,want", [
    ("2026-12-04", "2026-12-07"),     # Friday -> Monday
    ("2026-12-05", "2026-12-07"),     # Saturday -> Monday
    ("2026-11-23", "2026-11-25"),     # 24 Nov holiday
    ("2026-12-24", "2026-12-28"),     # Christmas Friday + weekend
    ("2026-11-09", "2026-11-11"),     # Diwali 10 Nov
    ("2026-12-31", "2027-01-01"),     # year end (no 2027 list: weekdays only)
])
def test_next_trading_day(day, want):
    assert data.next_trading_day(day) == D(want)


def test_holiday_list_2026_sane():
    h = pd.DatetimeIndex(data.HOLIDAYS[2026])
    assert (h.year == 2026).all() and (h.dayofweek < 5).all() and h.is_unique
    assert D("2026-01-26") in h and D("2026-10-02") in h        # Republic Day, Gandhi Jayanti


def test_holiday_list_matches_price_data_where_available():
    """No 2026 holiday has an index candle in the release cache (if present), and every weekday without one
    in Jan-Nov 2026 is a listed holiday."""
    try:
        idx = data.load(["^CRSLDX"])["^CRSLDX"]
    except Exception:
        pytest.skip("price cache not available")
    h = pd.DatetimeIndex(data.HOLIDAYS[2026])
    assert not idx.index.isin(h).any()
    wk = pd.bdate_range("2026-01-02", "2026-11-30")
    missing = wk[~wk.isin(idx.index)]
    assert set(missing) <= set(h), sorted(set(missing) - set(h))


# ---- the cache ---------------------------------------------------------------------------------------------------
def long_frame(sym, days, close):
    c = np.asarray(close, float)
    df = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1000.0,
                       "Symbol": sym}, index=pd.DatetimeIndex(days, name="Date"))
    return df


def test_save_replaces_only_given_symbols_and_load_reads_back(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "CACHE", tmp_path / "c.parquet")
    days = pd.bdate_range("2026-01-01", periods=5)
    pd.concat([long_frame("A.NS", days, [1, 2, 3, 4, 5]), long_frame("B.NS", days, [10] * 5)]).to_parquet(data.CACHE)
    data.save(long_frame("A.NS", days[:3], [7, 8, 9]))
    out = data.load(["A.NS", "B.NS", "X.NS"])
    assert set(out) == {"A.NS", "B.NS"}
    assert list(out["A.NS"].Close) == [7, 8, 9]                 # A replaced entirely
    assert list(out["B.NS"].Close) == [10] * 5                  # B kept
    assert data.cached_symbols() == {"A.NS", "B.NS"}


def test_load_drops_rows_with_any_missing_field(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "CACHE", tmp_path / "c.parquet")
    days = pd.bdate_range("2026-01-01", periods=4)
    df = long_frame("A.NS", days, [1, 2, 3, 4])
    df.loc[days[2], "Close"] = np.nan
    df.to_parquet(data.CACHE)
    a = data.load(["A.NS"])["A.NS"]
    assert list(a.index) == [days[0], days[1], days[3]]
    assert list(a.columns) == data.FIELDS


def test_release_cache_is_its_own_file():
    assert data.CACHE.name == "ohlcv_release.parquet"


# ---- Yahoo repairs -----------------------------------------------------------------------------------------------
def test_fix_split_gap_back_adjusts_older_rows():
    """Yahoo adjusted a 1:2 split only back to 1 Jan: older rows are double. They get divided by 2."""
    days = pd.bdate_range("2025-12-24", "2026-01-09")
    c = np.where(days < D("2026-01-01"), 200.0, 100.0)
    df = long_frame("T.NS", days, c).drop(columns="Symbol")
    out = data.fix_split_gaps(df, pd.Series([2.0], index=[D("2026-03-10")]), "T.NS")
    assert np.allclose(out.Close, 100.0)
    assert np.allclose(out.loc[out.index < D("2026-01-01"), "Volume"], 2000.0)


def test_fix_split_gap_uses_standard_ratio_when_recorded_one_is_wrong():
    days = pd.bdate_range("2023-12-20", "2024-01-10")
    c = np.where(days < D("2024-01-01"), 400.0, 100.0)         # recorded split 2, actual 4 (split + bonus)
    df = long_frame("C.NS", days, c).drop(columns="Symbol")
    out = data.fix_split_gaps(df, pd.Series([2.0], index=[D("2024-02-01")]))
    assert np.allclose(out.Close, 100.0)


def test_fix_split_gap_leaves_a_real_crash_alone():
    days = pd.bdate_range("2025-12-24", "2026-01-09")
    c = np.where(days < D("2026-01-01"), 200.0, 120.0)         # 40% fall (ratio 1.67): no standard ratio within 6%
    df = long_frame("X.NS", days, c).drop(columns="Symbol")
    out = data.fix_split_gaps(df, pd.Series([2.0], index=[D("2026-03-10")]))
    assert np.allclose(out.Close, c)


def test_fix_split_gap_known_limitation_crash_near_a_ratio():
    """KNOWN LIMITATION: in a year with a recorded split, a REAL fall of ~33-37% on the first trading day of the
    year is within 6% of the 1.5 ratio and gets 'repaired' (older prices divided by 1.5). Needs both a split that
    year and such a gap on 1 Jan; check by hand if it ever happens. If this test fails, the repair rule changed."""
    days = pd.bdate_range("2025-12-24", "2026-01-09")
    c = np.where(days < D("2026-01-01"), 200.0, 130.0)
    df = long_frame("X.NS", days, c).drop(columns="Symbol")
    out = data.fix_split_gaps(df, pd.Series([2.0], index=[D("2026-03-10")]))
    assert np.allclose(out.loc[out.index < D("2026-01-01"), "Close"], 200 / 1.5)


def test_fix_split_gap_no_gap_no_change():
    days = pd.bdate_range("2025-12-24", "2026-01-09")
    df = long_frame("X.NS", days, np.full(len(days), 100.0)).drop(columns="Symbol")
    pd.testing.assert_frame_equal(data.fix_split_gaps(df, pd.Series([2.0], index=[D("2026-03-10")])), df)


def test_clean_drops_bad_rows_and_fixes_high_low():
    days = pd.bdate_range("2026-01-01", periods=6)
    df = long_frame("A.NS", days, [100, 100, 200, 100, 100, 0])  # one-day spike that reverses, a zero price
    df.loc[days[1], "High"] = 90.0                                # high below the close
    out = data.clean(df)
    assert days[2] not in out.index and days[5] not in out.index
    assert out.loc[days[1], "High"] == 100.0
    assert (out.High >= out[["Open", "Close"]].max(axis=1)).all() and (out.Low <= out[["Open", "Close"]].min(axis=1)).all()


def test_clean_keeps_a_real_move_that_holds():
    days = pd.bdate_range("2026-01-01", periods=5)
    out = data.clean(long_frame("A.NS", days, [100, 100, 150, 150, 152]))
    assert len(out) == 5


def test_drop_prelisting_flat_run():
    days = pd.bdate_range("2004-01-01", periods=400)
    c = np.r_[np.full(100, 50.0), 50 + np.cumsum(np.random.default_rng(1).normal(0, 1, 300))]
    out, dropped = data.drop_prelisting(long_frame("TCS.NS", days, c))
    assert out.index[0] == days[100] and dropped["TCS.NS"][0] == 100


def test_drop_prelisting_thin_volume_start():
    days = pd.bdate_range("2010-01-01", periods=600)
    c = 100 + np.cumsum(np.random.default_rng(2).normal(0, 1, 600))
    df = long_frame("N.NS", days, c)
    df.iloc[:30, df.columns.get_loc("Volume")] = 1.0             # thin pre-listing quotes
    out, dropped = data.drop_prelisting(df)
    assert out.index[0] == days[30]


def test_drop_prelisting_leaves_index_and_normal_stocks():
    days = pd.bdate_range("2010-01-01", periods=600)
    c = 100 + np.cumsum(np.random.default_rng(3).normal(0, 1, 600))
    for sym in ("^CRSLDX", "OK.NS"):
        out, dropped = data.drop_prelisting(long_frame(sym, days, c))
        assert len(out) == 600 and sym not in dropped


class FakeYF(types.ModuleType):
    """Stand-in for yfinance: daily history per ticker (MultiIndex columns like yf.download group_by='ticker')
    and hourly bars for fill_last_close."""

    def __init__(self, daily, hourly=None):
        super().__init__("yfinance")
        self.daily, self.hourly, self.calls = daily, hourly or {}, []

    def download(self, tickers, **kw):
        self.calls.append((tuple(tickers) if not isinstance(tickers, str) else (tickers,), kw.get("interval", "1d")))
        src = self.hourly if kw.get("interval") == "1h" else self.daily
        frames = {t: src[t] for t in tickers if t in src}
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, axis=1)


def test_download_shapes_and_split_fix(monkeypatch):
    days = pd.bdate_range("2025-12-24", "2026-01-09")
    c = np.where(days < D("2026-01-01"), 200.0, 100.0)
    a = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Adj Close": c, "Volume": 10.0,
                      "Dividends": 0.0, "Stock Splits": np.where(days == D("2026-01-05"), 2.0, 0.0)}, index=days)
    yf = FakeYF({"A.NS": a})
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    out = data.download(["A.NS", "MISSING.NS"])
    assert set(out.Symbol) == {"A.NS"} and out.index.name == "Date"
    assert np.allclose(out.Close, 100.0)


def test_fill_last_close_from_hourly_bars(monkeypatch):
    days = pd.bdate_range("2026-11-16", "2026-11-23")
    df = long_frame("A.NS", days, np.full(len(days), 100.0))
    df.loc[days[-1], "Close"] = np.nan                            # Yahoo: latest candle without a close
    hours = pd.date_range("2026-11-23 09:15", periods=7, freq="h", tz="Asia/Kolkata")
    h = pd.DataFrame({"Close": [100, 101, 102, 103, 104, 105, 106.0]}, index=hours)
    yf = FakeYF({}, {"A.NS": h})
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    out = data.fill_last_close(df)
    assert out.loc[days[-1], "Close"] == 106.0 and out.loc[days[-1], "High"] >= 106.0
    assert out.loc[days[-2], "Close"] == 100.0


def test_fill_last_close_nothing_missing_makes_no_call(monkeypatch):
    days = pd.bdate_range("2026-11-16", "2026-11-23")
    yf = FakeYF({})
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    df = long_frame("A.NS", days, np.full(len(days), 100.0))
    assert data.fill_last_close(df) is df and yf.calls == []


def test_refresh_pipeline_saves_cleaned_data(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "CACHE", tmp_path / "c.parquet")
    days = pd.bdate_range("2025-01-01", periods=300)
    long_frame("OLD.NS", days[:5], [1.0] * 5).to_parquet(data.CACHE)
    c = 100 + np.cumsum(np.random.default_rng(4).normal(0, 1, 300))
    a = pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Adj Close": c, "Volume": 1000.0,
                      "Dividends": 0.0, "Stock Splits": 0.0}, index=days)
    monkeypatch.setitem(sys.modules, "yfinance", FakeYF({"A.NS": a}))
    data.refresh({"A.NS"})
    got = data.load(["A.NS", "OLD.NS"])
    assert len(got["A.NS"]) == 300 and len(got["OLD.NS"]) == 5


def test_non_sessions_flags_filler_and_weekend_rows():
    import data
    days = pd.bdate_range("2026-01-05", periods=10)
    rows = []
    for d in days:
        for s in [f"S{i}" for i in range(20)]:
            vol = 0 if d == days[5] else 100            # filler day: every stock copies with zero volume
            rows.append((d, s, 100.0, vol))
        if d != days[5] and d != days[7]:
            rows.append((d, "^CRSLDX", 1000.0, 1))
    rows.append((pd.Timestamp("2026-01-10"), "S1", 100.0, 100))   # stray Saturday row
    for s in [f"S{i}" for i in range(20)]:
        pass
    df = pd.DataFrame(rows, columns=["Date", "Symbol", "Close", "Volume"]).set_index("Date")
    bad = data.non_sessions(df)
    assert days[5] in bad and pd.Timestamp("2026-01-10") in bad
    assert days[7] not in bad                            # full volume, index missing (like 1 Jan): a real session
    out = data.drop_non_sessions(df)
    assert not out.index.isin([days[5]]).any() and len(out) == len(df) - 21
