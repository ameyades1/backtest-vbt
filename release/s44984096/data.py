"""Data for S44984096: the price cache, the NIFTY 500 membership on any date, and NSE holidays.

Prices: Yahoo Finance NSE daily candles (SYMBOL.NS), split/bonus adjusted, not dividend adjusted; the release keeps
its own price cache data/ohlcv_release.parquet (research uses data/ohlcv.parquet and never writes this one). Index: NIFTY 500 (^CRSLDX). No BSE data.
"""
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "data" / "ohlcv_release.parquet"   # release-only copy: research writes data/ohlcv.parquet, never this
CONS = ROOT / "data" / "constituents"
FIELDS = ["Open", "High", "Low", "Close", "Volume"]


# ---- reading the cache ----------------------------------------------------------------------------------------
def load(symbols) -> dict[str, pd.DataFrame]:
    """{symbol: daily OHLCV} for the symbols in the cache (rows with any missing field dropped)."""
    df = pd.read_parquet(CACHE)
    df = df[df["Symbol"].isin(list(symbols))]
    wide = {f: df.pivot(columns="Symbol", values=f).sort_index() for f in FIELDS}
    out = {}
    for s in wide["Close"].columns:
        out[s] = pd.DataFrame({f: wide[f][s] for f in FIELDS}).dropna()
    return out


def cached_symbols() -> set:
    return set(pd.read_parquet(CACHE, columns=["Symbol"])["Symbol"].unique())


# ---- NIFTY 500 membership (point in time) ---------------------------------------------------------------------
# Rebuilt backwards from NSE's current list (data/constituents/NIFTY500.csv, downloaded AS_OF) using the index
# change notices (NIFTY500_changes.csv, built by the research code lib/membership.py). Update AS_OF whenever
# NIFTY500.csv is downloaded again.
AS_OF = pd.Timestamp("2026-11-15")


def _norm(name):
    import re
    n = name.lower().replace("&", " and ")
    n = re.sub(r"\(.*?\)", " ", n)
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"\b(the|ltd|limited|co|company|corporation|corp|india|of|and|inc|pvt|private)\b", " ", n)
    return re.sub(r"\s+", " ", n).strip()


_TIMELINE = None


def timeline():
    """[(date from which valid, set of NSE symbols)], oldest first."""
    global _TIMELINE
    if _TIMELINE is None:
        cur = set(pd.read_csv(CONS / "NIFTY500.csv")["Symbol"].str.strip())
        ch = pd.read_csv(CONS / "NIFTY500_changes.csv", parse_dates=["date"]).fillna("")
        ch = ch[ch.date <= AS_OF]
        key = lambda r: r.symbol if r.symbol else "?" + _norm(r.company)
        valid = []
        for d, g in sorted(ch.groupby("date"), key=lambda x: x[0], reverse=True):
            valid.append((d, frozenset(cur)))
            ins = {key(r) for r in g.itertuples() if r.action == "in"}
            outs = {key(r) for r in g.itertuples() if r.action == "out"}
            cur = (cur - ins) | outs
        valid.append((pd.Timestamp("1900-01-01"), frozenset(cur)))
        _TIMELINE = valid[::-1]
    return _TIMELINE


def members_on(day) -> set:
    """Yahoo symbols (X.NS) in NIFTY 500 on `day`."""
    s = None
    for d, m in timeline():
        if d > pd.Timestamp(day):
            break
        s = m
    return {f"{x}.NS" for x in s if not x.startswith("?")}


def ever_members() -> list:
    return sorted({f"{x}.NS" for _, m in timeline() for x in m if not x.startswith("?")})


def member_table(days, symbols) -> pd.DataFrame:
    """day x symbol: True if the stock was in NIFTY 500 that day."""
    tl = timeline()
    pos = pd.DatetimeIndex([d for d, _ in tl]).searchsorted(days, side="right") - 1
    return pd.DataFrame({s: [s[:-3] in tl[p][1] for p in pos] for s in symbols}, index=days)


# ---- NSE holidays (weekdays), for the next trading day in live.py ---------------------------------------------
HOLIDAYS = {
    2026: ["2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14",
           "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10",
           "2026-11-24", "2026-12-25"],
}
_HOL = pd.DatetimeIndex([d for v in HOLIDAYS.values() for d in v])


def next_trading_day(day) -> pd.Timestamp:
    """First NSE trading day after `day` (weekends and listed holidays skipped; `day` may itself be a weekend)."""
    d = pd.Timestamp(np.busday_offset((pd.Timestamp(day) + pd.Timedelta(days=1)).date(), 0, roll="forward"))
    while d in _HOL:
        d = pd.Timestamp(np.busday_offset(d.date(), 1, roll="forward"))
    return d


# ---- downloading and cleaning (Yahoo) -------------------------------------------------------------------------
def download(symbols: list[str], start: str = "1990-01-01", chunk: int = 50) -> pd.DataFrame:
    """Return long df: index=Date, columns=[Symbol, Open, High, Low, Close, Volume].
    Prices are split/bonus adjusted but NOT dividend adjusted (auto_adjust=False, Yahoo 'Close'),
    i.e. the prices actually traded, as shown on NSE charts."""
    import yfinance as yf
    frames = []
    for i in range(0, len(symbols), chunk):
        batch = symbols[i : i + chunk]
        print(f"Downloading {i + 1}-{i + len(batch)} of {len(symbols)} ...")
        raw = yf.download(batch, start=start, auto_adjust=False, group_by="ticker",
                          progress=False, threads=True, actions=True)
        for sym in batch:
            if sym not in raw.columns.get_level_values(0):
                continue
            df = raw[sym][FIELDS].dropna(how="all")
            if df.empty:
                continue
            if "Stock Splits" in raw[sym]:
                sp = raw[sym]["Stock Splits"].fillna(0)
                df = fix_split_gaps(df, sp[sp > 0], sym)
            df = df.assign(Symbol=sym)
            frames.append(df)
    out = pd.concat(frames)
    out.index.name = "Date"
    return fill_last_close(out)




RATIOS = [1.25, 4 / 3, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 15, 20, 25, 50, 100]


def fix_split_gaps(df: pd.DataFrame, splits: pd.Series, sym: str = "", tol: float = 0.06) -> pd.DataFrame:
    """Yahoo back-adjusts a recent split only to 1 January of the split year, leaving older rows unadjusted, so the
    first trading day of that year shows a fake crash of about 1/k (TRENT 1 Jan 2026 -33%, CGCL 1 Jan 2024 -75%,
    MOTILALOFS 1 Jan 2024 -75%, CONCOR 1 Jan 2025 -21%). For each split year, if the first trading day's open is
    below the previous close by a standard split ratio (within `tol`; the recorded ratio can be wrong when a bonus
    came with the split, e.g. CGCL 2 recorded, 4 actual), divide prices before that day by the ratio and multiply
    volume by it."""
    df = df.copy()
    for y in sorted({d.year for d in splits.index}):
        i = df.index.searchsorted(pd.Timestamp(y, 1, 1))
        if i == 0 or i >= len(df):
            continue
        prev, cur = df["Close"].iat[i - 1], df["Open"].iat[i]
        if not (prev > 0 and cur > 0) or prev / cur < 1.15:
            continue
        r = prev / cur
        k = min(RATIOS + list(splits[splits.index.year == y]), key=lambda x: abs(r / x - 1))
        if abs(r / k - 1) > tol:
            continue
        pre = df.index < df.index[i]
        df.loc[pre, ["Open", "High", "Low", "Close"]] /= k
        df.loc[pre, "Volume"] *= k
        print(f"  {sym}: split gap on {df.index[i].date()} (×{k:g}) back-adjusted")
    return df




def fill_last_close(out: pd.DataFrame, days: int = 7) -> pd.DataFrame:
    """Yahoo often publishes the latest daily candle with Open/High/Low/Volume but Close = NaN for a day or more
    (seen 23 Nov 2026), and such rows were dropped later, so the cache silently lagged a day. For rows in the last
    `days` days with a missing Close, take the close of that day's last hourly bar (same price NSE shows as the
    close to within the closing-auction difference) and widen High/Low to include it."""
    miss = out["Close"].isna() & out[["Open", "High", "Low"]].notna().all(axis=1) \
        & (out.index >= out.index.max() - pd.Timedelta(days=days))
    syms = sorted(out.loc[miss, "Symbol"].unique())
    if not syms:
        return out
    import yfinance as yf
    print(f"Filling the latest close for {len(syms)} symbols from hourly bars ...")
    h = yf.download(syms, period="1mo", interval="1h", auto_adjust=False, group_by="ticker", progress=False,
                    threads=True)
    for sym in syms:
        try:
            c = h[sym]["Close"].dropna()
        except KeyError:
            continue
        idx = c.index.tz_localize(None) if c.index.tz is None else c.index.tz_convert("Asia/Kolkata").tz_localize(None)
        last = pd.Series(c.to_numpy(), index=idx.normalize()).groupby(level=0).last()
        rows = miss & (out["Symbol"] == sym)
        for d in out.index[rows]:
            if d in last.index:
                m = rows & (out.index == d)
                out.loc[m, "Close"] = last[d]
                out.loc[m, "Adj Close" if "Adj Close" in out else "Close"] = last[d]
                out.loc[m, "High"] = out.loc[m, "High"].clip(lower=last[d])
                out.loc[m, "Low"] = out.loc[m, "Low"].clip(upper=last[d])
    return out




def clean(df: pd.DataFrame, max_jump: float = 0.4) -> pd.DataFrame:
    """Drop obviously bad rows: non-positive prices, inconsistent OHLC, and
    single-day spikes > max_jump that reverse next day."""
    df = df[(df[["Open", "High", "Low", "Close"]] > 0).all(axis=1)].copy()
    df["High"] = df[["Open", "High", "Low", "Close"]].max(axis=1)
    df["Low"] = df[["Open", "High", "Low", "Close"]].min(axis=1)

    df = df.sort_values(["Symbol", "Date"])
    r = df.groupby("Symbol")["Close"].pct_change()
    nxt = r.groupby(df["Symbol"]).shift(-1)
    bad = (r.abs() > max_jump) & (nxt.abs() > max_jump) & (r * nxt < 0)
    return df[~bad.fillna(False)]




def drop_prelisting(df: pd.DataFrame, min_run: int = 20) -> tuple[pd.DataFrame, dict]:
    """Yahoo pads some symbols with junk before real trading starts (e.g. TCS from 2002, listed
    Aug 2004): long runs of an identical close. Per symbol, drop all rows up to the end of the last
    run of >= min_run identical closes, then leading rows whose volume is < 10% of the median volume
    of the following year (thin pre-listing quotes), until 10 normal days in a row. Returns (df, {symbol: (rows dropped, new first date)})."""
    keep, dropped = [], {}
    for sym, g in df.groupby("Symbol", sort=False):
        g = g.sort_index()
        run_id = (g["Close"].diff() != 0).cumsum()
        size = run_id.map(run_id.value_counts())
        long_ = np.flatnonzero((size >= min_run).to_numpy())
        if len(long_):
            cut = long_[-1] + 1
            dropped[sym] = (cut, g.index[cut].date() if cut < len(g) else None)
            g = g.iloc[cut:]
        if not sym.startswith("^") and len(g) > 250:               # thin pre-listing rows
            v = g["Volume"].to_numpy()
            ahead = pd.Series(v[::-1]).rolling(250, min_periods=50).median().to_numpy()[::-1]
            good = pd.Series(v[:510] >= 0.1 * ahead[:510]).astype(int)
            ok = np.flatnonzero(good[::-1].rolling(10).sum()[::-1].to_numpy()[:500] == 10)
            cut2 = ok[0] if len(ok) else 0                               # first of 10 normal days
            if cut2:
                n0 = dropped.get(sym, (0, None))[0]
                dropped[sym] = (n0 + cut2, g.index[cut2].date())
                g = g.iloc[cut2:]
        keep.append(g)
    return pd.concat(keep), dropped




def non_sessions(df: pd.DataFrame, min_share: float = 0.3) -> pd.DatetimeIndex:
    """Dates that were not NSE sessions although some stocks have a candle: fewer than `min_share` of the stocks
    that traded the previous session have a candle with volume that day, and the NIFTY 500 has no candle. Catches Yahoo's filler candles on market
    holidays (zero volume, copies of the previous close: 27 Nov 2008, election days 2009/2014, 15 Jan 2026) and
    stray weekend rows (2-19 stocks on some Saturdays of 2010/2012). Real special sessions (Muhurat, Budget
    Saturday) and real sessions missing from the index (1 Jan every year) have full volume and are kept."""
    st = df[~df["Symbol"].str.startswith("^")]
    index_days = df.index[df["Symbol"] == "^CRSLDX"]
    traded = st[st["Volume"] > 0].groupby(level=0)["Symbol"].nunique()
    rows = st.groupby(level=0)["Symbol"].nunique()
    real = traded.reindex(rows.index, fill_value=0)
    prev = real.where(real >= real.rolling(5, min_periods=1).median() * 0.5).ffill().shift(1)
    bad = rows.index[(real < min_share * prev.reindex(rows.index)).fillna(False).to_numpy()]
    return pd.DatetimeIndex(bad).difference(index_days)        # the index traded: a session (volume data can lag)


def drop_non_sessions(df: pd.DataFrame) -> pd.DataFrame:
    bad = non_sessions(df)
    if len(bad):
        print(f"  dropping stock candles on {len(bad)} non-session dates: {', '.join(str(d.date()) for d in bad[-5:])}")
    keep = ~(df.index.isin(bad) & ~df["Symbol"].str.startswith("^"))
    return df[keep]


def save(df: pd.DataFrame) -> None:
    """Merge into the cache: symbols in df replace their old rows, others are kept. Non-session candles are NOT
    dropped here (that would change the frozen backtest: 15.24% -> 14.75% CAGR); see non_sessions()."""
    old = pd.read_parquet(CACHE)
    pd.concat([old[~old["Symbol"].isin(df["Symbol"].unique())], df]).to_parquet(CACHE)


def refresh(symbols) -> None:
    """Download full history for `symbols`, fix it the same way as the research download, and save."""
    save(drop_prelisting(clean(download(sorted(symbols))))[0])
