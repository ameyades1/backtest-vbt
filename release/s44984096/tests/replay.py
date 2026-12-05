"""Replay live.py day by day on real prices, acting on every report like a disciplined trader, and compare the trades
with backtest.py over the same period. This is the end-to-end proof that the daily tool trades the backtest.

    python release/s44984096/tests/replay.py 2023-12-29 2026-11-30            # start at a month end
    python release/s44984096/tests/replay.py 2016-12-30 2026-11-30 --mode exact

Each trading day D, in the backtest's order:
  1. idle cash earns the liquid-fund rate (the account's cash is set, as `live.py cash` would);
  2. exits at D's open that the D-1 report listed (time stop, Supertrend), then the GTT stops: an open at or below
     the stop sells at the open, a low at or below it sells at the stop;
  3. buy-stops from the D-1 report (market filter on, free slot, cash): bought at max(buy-stop, open) with the
     report's quantity (--mode user, what you do) or re-sized on the actual entry (--mode exact, as the backtest);
     `live.py buy` sets the stop; a close at or below the stop sells at the close (as live.py buy tells you);
  4. `live.py report --date D`;
  5. month end: the 20% trims the report lists, sold at D's close (the backtest's assumption).
Slippage (0.1% a side) is charged on the cash so costs match the backtest's buy_price / sell_value.
"""
import argparse, io, json, sys, time
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import data, rules, live, backtest, dashboard  # noqa: E402

RATE = (1 + rules.LIQUID_RATE / 100) ** (1 / 252) - 1


def load_all():
    syms = [s for s in data.ever_members() if s in data.cached_symbols()] + [rules.MARKET_INDEX]
    return data.load(syms)


def install(stocks):
    """Serve prices from memory and skip the PDF/dashboard (functions restored by restore())."""
    saved = (data.load, live.be_series, live.sheet, dashboard.build)
    data.load = lambda syms: {s: stocks[s] for s in syms if s in stocks}
    live.be_series = lambda: set()
    live.sheet = lambda *a, **k: None
    dashboard.build = lambda d, **k: Path(d) / "dashboard.html"
    return saved


def restore(saved):
    data.load, live.be_series, live.sheet, dashboard.build = saved


class Trader:
    def __init__(self, d, stocks, capital, start, mode="user"):
        self.d, self.stocks, self.mode = Path(d), stocks, mode
        self.fills, self.log = [], []
        self.run("init", "--capital", capital, "--date", str(start.date()), "--force")

    def run(self, *args):
        old = sys.argv
        sys.argv = ["live.py", "--dir", str(self.d), *map(str, args)]
        try:
            with redirect_stdout(io.StringIO()) as buf:
                live.main()
        finally:
            sys.argv = old
        return buf.getvalue()

    # account file helpers
    def state(self):
        return json.load(open(self.d / "state.json"))

    def adj_cash(self, delta):
        st = self.state()
        st["cash"] += delta
        json.dump(st, open(self.d / "state.json", "w"), indent=1, default=str)

    def positions(self):
        f = self.d / "positions.csv"
        return pd.read_csv(f, parse_dates=["entry_date"]) if f.exists() and f.stat().st_size > 2 else pd.DataFrame()

    def bar(self, sym, day):
        df = self.stocks[sym]
        return df.loc[day] if day in df.index else None

    # trading
    def sell(self, sym, price, day, why, qty=None):
        p = self.positions().set_index("symbol").loc[sym]
        q = int(qty or p.qty)
        self.run("sell", sym, price, "--qty", q, "--why", why, "--date", str(day.date()))
        self.adj_cash(-q * price * rules.SLIPPAGE * (1 - rules.FEE))
        self.fills.append({"symbol": sym, "entry_date": p.entry_date, "qty": q, "entry": p.entry, "stop": p.stop,
                           "exit_date": day, "exit": price, "reason": why})

    def buy(self, o, day, prev_eq, mult, cash):
        b = self.bar(o["symbol"] + ".NS", day)
        entry = max(o["buy_stop"], b.Open)
        stop = live.stop_for(self.stocks[o["symbol"] + ".NS"][:day], day)[0]
        if stop >= entry:
            return cash
        q = o["qty"] if self.mode == "user" else rules.shares(prev_eq, mult, entry, stop, np.inf)[0]
        px = rules.buy_price(entry)
        if q * px > cash:
            q = int(cash // px)
        if q < 1:
            self.log.append((day, o["symbol"], "skipped: no cash"))
            return cash
        self.run("buy", o["symbol"], entry, q, "--date", str(day.date()))
        self.adj_cash(-q * entry * rules.SLIPPAGE * (1 + rules.FEE))
        if b.Close <= stop:                                         # closed below the stop on the entry day
            self.sell(o["symbol"] + ".NS", b.Close, day, "stop-entry-day")
        return self.state()["cash"]

    def day(self, day, plan, month_end):
        sym_ns = lambda s: s if s.endswith(".NS") else s + ".NS"
        self.adj_cash(self.state()["cash"] * RATE)
        # exits at the open
        if plan:
            for s, do, why in plan.get("actions", []):
                held = self.positions()
                if do == "SELL at the open" and len(held) and sym_ns(s) in set(held.symbol):
                    b = self.bar(sym_ns(s), day)
                    if b is not None:
                        self.sell(sym_ns(s), b.Open, day, "time-stop" if "time stop" in why else "supertrend")
        for _, p in self.positions().iterrows():                    # GTT stops
            b = self.bar(p.symbol, day)
            if b is None or p.entry_date >= day:
                continue
            if b.Open <= p.stop:
                self.sell(p.symbol, b.Open, day, "stop-gap")
            elif b.Low <= p.stop:
                self.sell(p.symbol, p.stop, day, "stop")
        # buy-stops
        if plan and plan["market_on"]:
            cash = self.state()["cash"]
            todo = []
            for o in plan["orders"]:
                b = self.bar(o["symbol"] + ".NS", day)
                if o["qty"] > 0 and not o["trig_date"] and b is not None and b.High > o["buy_stop"]:
                    entry = max(o["buy_stop"], b.Open)
                    todo.append(((entry - o["stop"]) / entry if self.mode == "exact" else 0, o))
            if self.mode == "exact":
                todo.sort(key=lambda x: x[0])
            for _, o in todo:
                held = self.positions()
                if len(held) >= rules.MAX_POSITIONS or plan["mult"] <= 0:
                    self.log.append((day, o["symbol"], "skipped: slots/pause"))
                    continue
                if len(held) and o["symbol"] + ".NS" in set(held.symbol):
                    continue
                cash = self.buy(o, day, plan["equity"], plan["mult"], cash)
        self.run("report", "--date", str(day.date()))
        new = json.load(open(self.d / "plan.json"))
        if month_end:
            for s, do, why in new.get("actions", []):
                if do.startswith("SELL ") and "shares" in do and "20% cap" in why:
                    n = int(do.split()[1])
                    self.sell(sym_ns(s), self.bar(sym_ns(s), day).Close, day, "trim 20%", qty=n)
        return new


def replay(start, end, capital=1_000_000, mode="user", d=None, stocks=None, progress=False):
    """Run the trader from month end `start` to `end`. Returns (sim_fills, open_positions, equity_series, trader)."""
    stocks = stocks or load_all()
    saved = install(stocks)
    try:
        idx = stocks[rules.MARKET_INDEX]
        days = idx.index[(idx.index >= pd.Timestamp(start)) & (idx.index <= pd.Timestamp(end))]
        d = Path(d or HERE / "replay_out" / f"acct_{mode}")
        d.mkdir(parents=True, exist_ok=True)
        for f in d.glob("*"):
            if f.is_file():
                f.unlink()
        t = Trader(d, stocks, capital, days[0], mode)
        t.run("report", "--date", str(days[0].date()))
        plan = json.load(open(d / "plan.json"))
        eq = {days[0]: plan["equity"]}
        t0 = time.time()
        for i, day in enumerate(days[1:], 1):
            month_end = i + 1 == len(days) or days[i + 1].month != day.month
            plan = t.day(day, plan, month_end)
            eq[day] = plan["equity"]
            if progress and day.month != days[i - 1].month:
                print(f"  {day:%Y-%m}  equity {plan['equity']:,.0f}  positions {plan['positions']}  "
                      f"{time.time() - t0:.0f}s", flush=True)
        return pd.DataFrame(t.fills), t.positions(), pd.Series(eq), t
    finally:
        restore(saved)


def run_backtest(start, end, capital, stocks):
    """backtest.py over the same window: START moved to the first session after `start`, prices cut at `end`."""
    saved = install({s: df[:end] for s, df in stocks.items()})
    old = rules.START
    try:
        idx = stocks[rules.MARKET_INDEX]
        rules.START = str(idx.index[idx.index > pd.Timestamp(start)][0].date())
        trades, closes = backtest.all_trades()
        curve, fills, skipped = backtest.run(trades, closes, capital)
        return fills, curve
    finally:
        rules.START = old
        restore(saved)


def per_trade(fills):
    """One row per trade (part sales and trims folded in): qty bought, entry, stop, final exit."""
    if fills.empty:
        return pd.DataFrame(columns=["qty", "entry", "stop", "exit_date", "exit", "reason"])
    f = fills.copy()
    f["entry_date"] = pd.to_datetime(f.entry_date)
    f["exit_date"] = pd.to_datetime(f.exit_date)
    g = f.sort_values("exit_date", na_position="last").groupby(["symbol", "entry_date"])
    main = g.apply(lambda x: x[x.reason != "trim 20%"].iloc[-1] if (x.reason != "trim 20%").any() else x.iloc[-1],
                   include_groups=False)
    out = pd.DataFrame({"qty": g.qty.sum(), "entry": g.entry.first(), "stop": g.stop.first(),
                        "exit_date": main.exit_date, "exit": main.exit, "reason": main.reason})
    return out


def compare(sim, bt, end):
    """Matched trades and differences between the replay (live.py) and the backtest."""
    a, b = per_trade(sim), per_trade(bt)
    b.loc[b.exit_date > pd.Timestamp(end), ["exit_date", "exit", "reason"]] = [pd.NaT, np.nan, "open"]
    keys = a.index.union(b.index)
    rows = []
    for k in keys:
        x, y = (a.loc[k] if k in a.index else None), (b.loc[k] if k in b.index else None)
        r = {"symbol": k[0], "entry_date": k[1]}
        if x is None or y is None:
            r["diff"] = "only backtest" if x is None else "only live"
            src = y if x is None else x
            r.update(qty=src.qty, entry=src.entry, stop=src.stop, exit_date=src.exit_date, reason=src.reason)
        else:
            d = []
            if not np.isclose(x.entry, y.entry, rtol=1e-6):
                d.append(f"entry {x.entry:.2f}/{y.entry:.2f}")
            if not np.isclose(x.stop, y.stop, rtol=1e-6):
                d.append(f"stop {x.stop:.2f}/{y.stop:.2f}")
            if x.qty != y.qty:
                d.append(f"qty {x.qty}/{y.qty}")
            xe, ye = x.exit_date, y.exit_date
            if not ((pd.isna(xe) and pd.isna(ye)) or xe == ye):
                d.append(f"exit {xe}/{ye}")
            elif not pd.isna(xe) and not np.isclose(x.exit, y.exit, rtol=1e-6):
                d.append(f"exit price {x.exit:.2f}/{y.exit:.2f}")
            r["diff"] = "; ".join(d) or "same"
            r.update(qty=x.qty, entry=x.entry, stop=x.stop, exit_date=xe, reason=x.reason, bt_reason=y.reason)
        rows.append(r)
    return pd.DataFrame(rows)


def stats(eq):
    eq = eq.dropna()
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    return {"CAGR %": ((eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1) * 100 if yrs > 0 else np.nan,
            "Max DD %": (eq / eq.cummax() - 1).min() * 100, "Final": eq.iloc[-1]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("start", help="a month-end trading day: the account starts with that day's report")
    ap.add_argument("end")
    ap.add_argument("--capital", type=float, default=1_000_000)
    ap.add_argument("--mode", choices=["user", "exact"], default="user")
    a = ap.parse_args()
    stocks = load_all()
    t0 = time.time()
    sim, open_, eq, trader = replay(a.start, a.end, a.capital, a.mode, stocks=stocks, progress=True)
    bt, curve = run_backtest(a.start, a.end, a.capital, stocks)
    open_rows = pd.DataFrame([{"symbol": p.symbol, "entry_date": p.entry_date, "qty": p.qty, "entry": p.entry,
                               "stop": p.stop, "exit_date": None, "exit": None, "reason": "open"}
                              for _, p in open_.iterrows()]) if len(open_) else pd.DataFrame()
    cmp_ = compare(pd.concat([sim, open_rows]) if len(open_rows) else sim, bt, a.end)
    out = HERE / "replay_out"
    out.mkdir(exist_ok=True)
    cmp_.to_csv(out / f"compare_{a.mode}.csv", index=False)
    s_live = stats(eq)
    s_bt = stats(curve.equity[:a.end])
    print(f"\nreplay {a.start} -> {a.end}, mode {a.mode}, {time.time() - t0:.0f}s")
    print(f"  live.py : CAGR {s_live['CAGR %']:.2f}%  max DD {s_live['Max DD %']:.2f}%  final {s_live['Final']:,.0f}")
    print(f"  backtest: CAGR {s_bt['CAGR %']:.2f}%  max DD {s_bt['Max DD %']:.2f}%  final {s_bt['Final']:,.0f}")
    print(cmp_["diff"].map(lambda x: x if x in ("same", "only live", "only backtest") else "differs").value_counts().to_string())
    print(f"  details: {out / f'compare_{a.mode}.csv'}")


if __name__ == "__main__":
    main()
