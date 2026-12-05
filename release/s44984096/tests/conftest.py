"""Shared pytest fixtures for the S44984096 release tests.

Synthetic markets: `Market` builds daily OHLCV for stocks and the NIFTY 500 index on NSE-like trading days, and the
`market` fixture installs it in place of the price cache and NIFTY 500 lists (data.load, members_on, ...), so
live.py, rules.py and backtest.py run offline and deterministically. `Live` runs live.py commands on a temp account.
"""
import io, json, sys
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import data, rules, live  # noqa: E402

INDEX = rules.MARKET_INDEX


def bars_from_closes(closes, days, spread=0.004, opens=None):
    """OHLCV from closes: open = previous close (or `opens`), high/low a small spread around open and close."""
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]] if opens is None else np.asarray(opens, float)
    hi = np.maximum(o, c) * (1 + spread)
    lo = np.minimum(o, c) * (1 - spread)
    return pd.DataFrame({"Open": o, "High": hi, "Low": lo, "Close": c, "Volume": 1e6}, index=pd.DatetimeIndex(days))


def setup_history(setup_month="2026-11-30", years=7, pull=5, depth=0.10, base=100.0, holidays=()):
    """Daily bars ending on the last trading day of `setup_month` whose monthly close gives a valid S44984096 setup:
    steady uptrend (2% a month), a `pull`-month pullback of `depth`, then a 6% rebound in the setup month."""
    end = pd.Timestamp(setup_month) + pd.offsets.MonthEnd(0)
    days = trading_days(end - pd.DateOffset(years=years), end, holidays)
    me = days.to_period("M")
    months = me.unique()
    mi = pd.Series(np.arange(len(months)), index=months)[me].to_numpy()
    M = len(months)
    lvl = np.zeros(M)
    for k in range(M):
        if k < M - pull - 1:
            lvl[k] = base * 1.02 ** k
        elif k < M - 1:
            lvl[k] = lvl[M - pull - 2] * (1 - depth * (k - (M - pull - 2)) / pull)
        else:
            lvl[k] = lvl[M - 2] * 1.06
    start = np.r_[lvl[0], lvl[:-1]]
    frac = days.day.to_numpy() / days.days_in_month.to_numpy()
    c = start[mi] + (lvl[mi] - start[mi]) * frac
    return bars_from_closes(c, days)


def trading_days(start, end, holidays=()):
    d = pd.bdate_range(start, end)
    return d[~d.isin(pd.DatetimeIndex(list(holidays)))]


def extend(df, rows, holidays=()):
    """Append daily bars after df. rows: list of dicts with any of o/h/l/c (missing: o=prev close, c=o,
    h=max(o,c)*1.002, l=min(o,c)*0.998), or ('flat', n) for n quiet days at the last close."""
    days = trading_days(df.index[-1] + pd.Timedelta(days=1), df.index[-1] + pd.Timedelta(days=4000), holidays)
    out, prev, i = [], df["Close"].iat[-1], 0
    expanded = []
    for r in rows:
        if isinstance(r, tuple) and r[0] == "flat":
            expanded += [{}] * r[1]
        else:
            expanded.append(r)
    for r in expanded:
        o = r.get("o", prev)
        c = r.get("c", o)
        h = r.get("h", max(o, c) * 1.002)
        lo = r.get("l", min(o, c) * 0.998)
        assert lo <= min(o, c) <= max(o, c) <= h, (days[i], r)
        out.append((days[i], o, h, lo, c))
        prev, i = c, i + 1
    add = pd.DataFrame([x[1:] for x in out], index=pd.DatetimeIndex([x[0] for x in out]),
                       columns=["Open", "High", "Low", "Close"]).assign(Volume=1e6)
    return pd.concat([df, add])


class Market:
    """Stocks and the index for one synthetic market."""

    def __init__(self):
        self.daily = {}
        self.members = None          # None: every stock is a NIFTY 500 member on every day
        self.timeline = None         # optional [(from_date, set_of_symbols)], oldest first
        self.be = set()

    def add(self, sym, df):
        self.daily[sym if sym.endswith(".NS") or sym.startswith("^") else f"{sym}.NS"] = df.copy()
        return self

    def index_like(self, days, start=10000.0, drift=0.0004):
        """Index on `days`: steady uptrend (market filter on)."""
        self.daily[INDEX] = bars_from_closes(start * (1 + drift) ** np.arange(len(days)), days)
        return self

    def members_on(self, day):
        if self.timeline:
            s = set()
            for d, m in self.timeline:
                if pd.Timestamp(d) <= pd.Timestamp(day):
                    s = m
            return {x if x.endswith(".NS") else f"{x}.NS" for x in s}
        return {s for s in self.daily if not s.startswith("^")}


@pytest.fixture
def market(monkeypatch):
    m = Market()

    def load(symbols):
        return {s: m.daily[s].copy() for s in symbols if s in m.daily}

    monkeypatch.setattr(data, "load", load)
    monkeypatch.setattr(data, "cached_symbols", lambda: set(m.daily))
    monkeypatch.setattr(data, "members_on", m.members_on)
    monkeypatch.setattr(data, "ever_members", lambda: sorted(s for s in m.daily if not s.startswith("^")))
    monkeypatch.setattr(data, "member_table", lambda days, syms: pd.DataFrame(
        {s: [s in m.members_on(d) for d in days] for s in syms}, index=days))
    monkeypatch.setattr(data, "refresh", lambda syms: None)
    monkeypatch.setattr(live, "be_series", lambda: m.be)
    return m


class Live:
    """Runs live.py commands on a temp account; returns stdout. `report` also returns the parsed plan.json."""

    def __init__(self, d, monkeypatch, fast=True):
        self.dir = Path(d)
        if fast:                      # the PDF and dashboard are tested separately
            monkeypatch.setattr(live, "sheet", lambda *a, **k: None)
            import dashboard
            monkeypatch.setattr(dashboard, "build", lambda *a, **k: self.dir / "dashboard.html")

    def __call__(self, *args):
        argv = ["live.py", "--dir", str(self.dir), *map(str, args)]
        buf = io.StringIO()
        old = sys.argv
        sys.argv = argv
        try:
            with redirect_stdout(buf):
                live.main()
        finally:
            sys.argv = old
        return buf.getvalue()

    def report(self, day):
        out = self("report", "--date", str(pd.Timestamp(day).date()))
        return out, json.load(open(self.dir / "plan.json"))

    @property
    def state(self):
        return json.load(open(self.dir / "state.json"))

    @property
    def positions(self):
        return pd.read_csv(self.dir / "positions.csv")

    @property
    def journal(self):
        return pd.read_csv(self.dir / "journal.csv")


@pytest.fixture
def account(tmp_path, monkeypatch):
    return Live(tmp_path / "acct", monkeypatch)
