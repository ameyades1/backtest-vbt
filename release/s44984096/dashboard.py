"""S44984096 dashboard: one self-contained HTML page written by `live.py report` to <dir>/dashboard.html.

Reads only what the report has just computed, plus:
  <dir>/equity_log.csv   one row per report day (date, equity, cash, index close); written here
  <dir>/journal.csv      closed trades (sell rows carry R and net Rs)
  <dir>/events.csv       optional, hand-kept: date,event   (Budget, RBI policy, results of stocks you hold)
  out/equity.csv         the release backtest, for the "normal range" band
No network, no external files: open it in any browser.
"""
import html
import json
import re
from pathlib import Path
import numpy as np
import pandas as pd
import rules

HERE = Path(__file__).resolve().parent
BT = HERE / "out" / "equity.csv"
E = html.escape


def rs(x, sign=False):
    """Indian grouping: 12,34,567."""
    if x is None or x != x:
        return "–"
    neg, x = x < 0, abs(round(x))
    s = str(int(x))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = head + "," + tail
    return ("−" if neg else ("+" if sign and x else "")) + "₹" + s


def pct(x, sign=True, d=1):
    if x is None or x != x:
        return "–"
    if abs(x) < 0.05:
        x = 0.0
    return f"{x:+.{d}f}%".replace("-", "−") if sign else f"{x:.{d}f}%".replace("-", "−")


# ---- data ------------------------------------------------------------------------------------------------------
def log_equity(d, day, equity, cash, index_close):
    f = Path(d) / "equity_log.csv"
    row = pd.DataFrame([{"date": pd.Timestamp(day).normalize(), "equity": equity, "cash": cash,
                         "index": index_close}])
    old = pd.read_csv(f, parse_dates=["date"]) if f.exists() else row.iloc[:0]
    log = pd.concat([old[old.date != row.date.iat[0]], row]).sort_values("date")
    log.to_csv(f, index=False)
    return log


def closed_trades(d):
    jp = Path(d) / "journal.csv"
    if not jp.exists():
        return pd.DataFrame(columns=["date", "symbol", "R", "pnl"])
    j = pd.read_csv(jp)
    out = []
    for _, r in j[j.action == "sell"].iterrows():
        m = re.search(r"([+-]?\d+\.\d+)R; net Rs ([-\d,]+)", str(r.note))
        if m:
            out.append({"date": r.date, "symbol": str(r.symbol)[:-3], "R": float(m.group(1)),
                        "pnl": float(m.group(2).replace(",", ""))})
    return pd.DataFrame(out, columns=["date", "symbol", "R", "pnl"])


def streaks(wins):
    cur = mx = 0
    for w in wins:
        cur = 0 if w else cur + 1
        mx = max(mx, cur)
    return cur, mx


def bt_band(horizon):
    """Backtest equity ratio after h trading days, over every start date: 5/25/50/75/95th percentiles."""
    if not BT.exists():
        return None
    eq = pd.read_csv(BT, index_col=0, parse_dates=True)["equity"].to_numpy()
    hs = np.arange(0, horizon + 1)
    q = np.array([np.percentile(eq[h:] / eq[:len(eq) - h], [5, 25, 50, 75, 95]) if h else np.ones(5) for h in hs])
    return hs, q


def bt_stats():
    if not BT.exists():
        return {}
    eq = pd.read_csv(BT, index_col=0, parse_dates=True)["equity"]
    dd = eq / eq.cummax() - 1
    under = (dd < 0).astype(int)
    return {"maxdd": dd.min() * 100, "uw": int(under.groupby((under == 0).cumsum()).sum().max())}


# ---- charts (inline SVG) ---------------------------------------------------------------------------------------
def svg_chart(series, bands=(), hlines=(), ymin=None, ymax=None, xmax=None, fmt=lambda v: f"{v:.0f}", h=300):
    """series: [(xs, ys, css_class)], bands: [(xs, lo, hi, css_class)], hlines: [(y, label, css_class)]."""
    W, H, L, R, T, B = 1000, h, 70, 20, 16, 34
    xs_all = [x for s in series for x in s[0]] + [x for b in bands for x in b[0]] or [0, 1]
    ys_all = [y for s in series for y in s[1]] + [y for b in bands for y in list(b[1]) + list(b[2])] + \
             [y for y, _, _ in hlines] or [0, 1]
    x0, x1 = min(xs_all), xmax if xmax is not None else max(xs_all)
    y0 = ymin if ymin is not None else min(ys_all)
    y1 = ymax if ymax is not None else max(ys_all)
    if y1 - y0 < 1e-9:
        y0, y1 = y0 - 1, y1 + 1
    pad = (y1 - y0) * 0.06
    y0, y1 = y0 - pad, y1 + pad
    if x1 <= x0:
        x1 = x0 + 1
    X = lambda x: L + (x - x0) / (x1 - x0) * (W - L - R)
    Y = lambda y: T + (y1 - y) / (y1 - y0) * (H - T - B)
    out = [f'<svg viewBox="0 0 {W} {H}" role="img">']
    for t in np.linspace(y0 + pad, y1 - pad, 4):
        out.append(f'<line class="grid" x1="{L}" x2="{W - R}" y1="{Y(t):.1f}" y2="{Y(t):.1f}"/>'
                   f'<text class="ax" x="{L - 8}" y="{Y(t) + 5:.1f}" text-anchor="end">{E(fmt(t))}</text>')
    for xs, lo, hi, cls in bands:
        pts = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in zip(xs, hi)) + " " + \
              " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in zip(xs[::-1], lo[::-1]))
        out.append(f'<polygon class="{cls}" points="{pts}"/>')
    for y, lab, cls in hlines:
        out.append(f'<line class="{cls}" x1="{L}" x2="{W - R}" y1="{Y(y):.1f}" y2="{Y(y):.1f}"/>'
                   f'<text class="ax {cls}" x="{(L + 6) if cls == "base" else (W - R - 4)}" y="{Y(y) - 6:.1f}" '
                   f'text-anchor="{"start" if cls == "base" else "end"}">{E(lab)}</text>')
    for xs, ys, cls in series:
        if len(xs) == 1:
            out.append(f'<circle class="{cls}" cx="{X(xs[0]):.1f}" cy="{Y(ys[0]):.1f}" r="6"/>')
        elif len(xs):
            pts = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in zip(xs, ys))
            out.append(f'<polyline class="{cls}" points="{pts}"/>')
    out.append("</svg>")
    return "".join(out)


# ---- page ------------------------------------------------------------------------------------------------------
def build(d, *, day, tomorrow, week_end, month_end, warn, acts, pv, orders, st, equity, ddpct, mult,
          mk_on, idx_close, idx_sma, idx=None):
    d = Path(d)
    log = log_equity(d, day, equity, st["cash"], idx_close)
    trades = closed_trades(d)
    cap = st["capital"]
    peak = max(st["peak"], equity)
    ddpct = max(0.0, (1 - equity / peak) * 100)
    started = pd.Timestamp(st.get("started") or log.date.iat[0])
    live = log[log.date >= started]
    tdays = idx.index if idx is not None else pd.DatetimeIndex(live.date)
    tnum = lambda t: int(((tdays > started) & (tdays <= t)).sum())       # trading days since the start
    n_days = tnum(pd.Timestamp(day))
    idx_start = float(idx[:started].iat[-1]) if idx is not None and len(idx[:started]) else \
        (live["index"].iat[0] if len(live) else idx_close)

    # status tiles
    gap = (idx_close / idx_sma - 1) * 100
    filt = ("ok", "ON", "Buy-stops live") if mk_on else ("bad", "OFF", "Pause all buy-stops")
    mode = ("bad", "PAUSED", "No new trades") if mult == 0 else ("warn", "HALF RISK", f"{rules.RISK * 50:g}% per trade") \
        if mult == 0.5 else ("ok", "NORMAL", f"{rules.RISK * 100:g}% per trade")
    dd_cls = "bad" if ddpct >= rules.DD_PAUSE else "warn" if ddpct >= rules.DD_HALVE * 0.7 else "ok"
    to_halve = rules.DD_HALVE - ddpct
    dd_note = (f"{to_halve:.1f} points to half size" if ddpct < rules.DD_HALVE else
               f"{rules.DD_PAUSE - ddpct:.1f} points to pause" if ddpct < rules.DD_PAUSE else "Pause rule reached")
    fill = min(ddpct / 20 * 100, 100)

    # account strip
    invested = pv.value.sum() if len(pv) else 0.0
    entry_risk = float((pv.qty * (pv.entry - pv.stop).clip(lower=0)).sum()) if len(pv) else 0.0
    since_strat = (equity / cap - 1) * 100
    since_idx = (idx_close / idx_start - 1) * 100

    # actions
    rows = []
    for s, do, why in acts:
        cls = "bad" if "SELL" in do else "warn" if do in ("DECIDE", "CHECK", "RE-PLACE STOP") else "mut"
        rows.append(f'<tr class="{cls}"><td class="rk"></td><td class="sym">{E(s.replace(".NS", ""))}</td><td class="do">{E(do)}</td>'
                    f'<td>{E(why)}</td></tr>')
    # rank every buy-stop by the strategy's rule: tightest stop first, (buy-stop - stop) / buy-stop
    spct = lambda o: (o["buy_stop"] - o["stop"]) / o["buy_stop"] * 100 if o["stop"] < o["buy_stop"] else np.inf
    for rank, o in enumerate(sorted(orders, key=spct), 1):
        sp = spct(o)
        sp_txt = f"stop <b>{sp:.1f}%</b> below" if sp != np.inf else "stop above buy-stop"
        trig = str(o.get("note", "")).startswith("TRIGGERED")
        skip = "skip" in str(o.get("note", ""))
        live_o = mk_on and not trig and not skip and o["qty"] > 0
        cls = "ok" if live_o else "mut"
        do = "BUY-STOP" if live_o else ("TRIGGERED" if trig else "SKIP" if skip else "PAUSED")
        detail = (f"above <b>{o['buy_stop']:,.2f}</b> · stop {o['stop']:,.2f} ({sp_txt}) · <b>{int(o['qty'])}</b> shares"
                  f" · {rs(o['qty'] * o['buy_stop'])} · valid till {pd.Timestamp(o['valid_until']):%d %b}"
                  if not trig else f"buy-stop {o['buy_stop']:,.2f} · stop {o['stop']:,.2f} ({sp_txt}) · "
                  + E(str(o["note"]).replace("TRIGGERED ", "on ", 1)))
        if live_o and o.get("note"):
            detail += f' · <span class="warn">{E(o["note"])}</span>'
        rows.append(f'<tr class="{cls}"><td class="rk">#{rank}</td><td class="sym">{E(o["symbol"].replace(".NS", ""))}</td>'
                    f'<td class="do">{do}</td><td>{detail}</td></tr>')
    actions = ("<table class='act'>" + "".join(rows) + "</table><p class='flags'>#1, #2 … = order to buy in when "
               "several trigger the same day and slots or cash run short: tightest stop first (stop % below the "
               "buy-stop), as in the backtest.</p>") if rows else \
        "<p class='big ok'>Nothing to do. Keep the GTT stops in place.</p>"
    flags = []
    if week_end:
        flags.append("Week end: Supertrend checked on the completed week")
    if month_end:
        flags.append("Month end: new setups listed; 20% cap checked")

    # positions
    prow = []
    for _, p in (pv.sort_values("R", ascending=False).iterrows() if len(pv) else []):
        held = (tomorrow - pd.Timestamp(p.entry_date)).days
        ts_day = pd.Timestamp(p.entry_date) + pd.Timedelta(days=rules.TIME_STOP_DAYS)
        lvl = p.entry + rules.TIME_STOP_R * (p.entry - p.stop)
        if p.tstop_done:
            ts = "passed"
        else:
            ts = f"{ts_day:%d %b} · needs {lvl:,.0f}"
        ts_cls = "warn" if (not p.tstop_done and (ts_day - tomorrow).days <= 3 and p.close < lvl) else ""
        r_cls = "bad" if p.R <= -0.7 else "ok" if p.R >= 1 else ""
        pnl = p.qty * (p.close - p.entry)
        stt = p.get("st", "")
        prow.append(
            f"<tr><td class='sym'>{E(p.symbol.replace('.NS', ''))}</td><td class='n'>{int(p.qty)}</td>"
            f"<td class='n'>{p.entry:,.2f}</td><td class='n'>{p.stop:,.2f}</td><td class='n'>{p.close:,.2f}</td>"
            f"<td class='n {'ok' if pnl >= 0 else 'bad'}'>{rs(pnl, True)}<small>{pct((p.close / p.entry - 1) * 100)}</small></td>"
            f"<td class='n {r_cls}'>{p.R:+.2f}R</td><td class='n'>{held}d</td><td class='{ts_cls}'>{ts}</td>"
            f"<td class='{'ok' if stt == 'bull' else 'bad' if stt == 'bear' else ''}'>{E(stt or '–')}</td>"
            f"<td class='n'>{p.value / equity * 100:.0f}%</td></tr>")
    positions = ("<div class='scroll'><table class='pos'><thead><tr><th>Stock</th><th>Qty</th><th>Entry</th><th>Stop</th>"
                 "<th>Close</th><th>P&amp;L</th><th>R</th><th>Held</th><th>Time stop</th><th>Supertrend</th>"
                 "<th>Size</th></tr></thead><tbody>" + "".join(prow) + "</tbody></table></div>") if prow else \
        "<p class='big mut'>No open positions.</p>"

    # charts
    band = bt_band(max(n_days + 20, 60))
    xs = [0] + [tnum(t) for t in live.date]
    ys = [100.0] + (live.equity / cap * 100).tolist()
    ixs = [100.0] + (live["index"] / idx_start * 100).tolist()
    bands, med = [], []
    if band:
        hs, q = band
        bands = [(list(hs), q[:, 0] * 100, q[:, 4] * 100, "band1"), (list(hs), q[:, 1] * 100, q[:, 3] * 100, "band2")]
        med = [(list(hs), (q[:, 2] * 100).tolist(), "median")]
    eq_svg = svg_chart(med + [(xs, ixs, "idx"), (xs, ys, "live")], bands=bands,
                       hlines=[(100, "start", "base")], fmt=lambda v: f"{v:.0f}")
    eqs = pd.Series(ys)
    dds = ((eqs / eqs.cummax() - 1) * 100).tolist()
    dd_svg = svg_chart([(xs, dds, "ddline")], hlines=[(-rules.DD_HALVE, "halve size −10%", "warnline"),
                                                      (-rules.DD_PAUSE, "pause −15%", "badline")],
                       ymin=min(min(dds or [0]), -rules.DD_PAUSE - 2), ymax=0, h=200,
                       fmt=lambda v: f"{v:.0f}%")

    # live vs backtest
    bs = bt_stats()
    cur_ls, max_ls = streaks(trades.R > 0) if len(trades) else (0, 0)
    win = (trades.R > 0).mean() * 100 if len(trades) else np.nan
    avg_r = trades.R.mean() if len(trades) else np.nan
    cmp_rows = [("Closed trades", f"{len(trades)}", "about 20 a year"),
                ("Win rate", pct(win, False, 0), "22% (1 in 4–5)"),
                ("Average R per trade", f"{avg_r:+.2f}R" if avg_r == avg_r else "–", "positive over 100+ trades"),
                ("Losing streak now / worst", f"{cur_ls} / {max_ls}", "worst 29 in a row"),
                ("Drawdown now / worst", f"{pct(-ddpct, False)} / {pct(min(dds or [0]), False)}",
                 pct(bs.get('maxdd', np.nan), True)),
                ("Days since start", f"{n_days} trading days", f"longest under water {bs.get('uw', '–')} days")]
    cmp_html = "".join(f"<tr><td>{a}</td><td class='n big2'>{b}</td><td class='mut'>{c}</td></tr>" for a, b, c in cmp_rows)
    last = trades.tail(8).iloc[::-1]
    tr_html = "".join(f"<tr><td>{E(str(r.date))}</td><td class='sym'>{E(r.symbol)}</td>"
                      f"<td class='n {'ok' if r.R > 0 else 'bad'}'>{r.R:+.2f}R</td>"
                      f"<td class='n {'ok' if r.pnl > 0 else 'bad'}'>{rs(r.pnl, True)}</td></tr>"
                      for r in last.itertuples()) or "<tr><td class='mut'>No closed trades yet.</td></tr>"

    # events
    ev_html = ""
    evf = d / "events.csv"
    if evf.exists():
        ev = pd.read_csv(evf, parse_dates=["date"])
        ev = ev[(ev.date >= pd.Timestamp(day)) & (ev.date <= pd.Timestamp(day) + pd.Timedelta(days=30))].sort_values("date")
        ev_html = "".join(f"<li><b>{r.date:%a %d %b}</b> · {E(str(r.event))}"
                          f"{' <span class=warn>within a week</span>' if (r.date - pd.Timestamp(day)).days <= 7 else ''}</li>"
                          for r in ev.itertuples()) or "<li class='mut'>Nothing in the next 30 days.</li>"
        ev_html = f"<section><h2>Events, next 30 days</h2><ul class='ev'>{ev_html}</ul></section>"

    warn_html = "".join(f"<div class='banner warn'>{E(w)}</div>" for w in warn)
    data_day = f"{pd.Timestamp(day):%Y-%m-%d}"
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>S44984096 dashboard</title>
<style>
:root{{--bg:#f7f7f5;--card:#fff;--fg:#16181d;--mut:#6b7280;--line:#e5e7eb;--ok:#15803d;--warn:#b45309;--bad:#b91c1c;
--okbg:#dcfce7;--warnbg:#fef3c7;--badbg:#fee2e2;--live:#1d4ed8;--idx:#9ca3af;--band1:#dbeafe;--band2:#bfdbfe}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0d1117;--card:#161b22;--fg:#e6edf3;--mut:#8b949e;--line:#30363d;
--ok:#4ade80;--warn:#fbbf24;--bad:#f87171;--okbg:#0f2e1b;--warnbg:#33260a;--badbg:#3a1414;--live:#60a5fa;--idx:#6b7280;
--band1:#13233d;--band2:#1c3559}}}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--fg);
font:19px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
main{{max-width:1280px;margin:0 auto;padding:20px 16px 48px}}
header{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:16px}}
h1{{font-size:30px;margin:0}} h2{{font-size:22px;margin:0 0 12px}} .mut{{color:var(--mut)}}
.ok{{color:var(--ok)}} .warn{{color:var(--warn)}} .bad{{color:var(--bad)}}
.tiles{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:14px}}
.tile,section{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px}}
section{{margin-bottom:14px}}
.tile .lab{{font-size:15px;letter-spacing:.06em;text-transform:uppercase;color:var(--mut)}}
.tile .val{{font-size:46px;font-weight:700;line-height:1.1;margin:6px 0}} .tile .sub{{font-size:17px;color:var(--mut)}}
.tile.ok{{border-left:8px solid var(--ok)}} .tile.warn{{border-left:8px solid var(--warn)}} .tile.bad{{border-left:8px solid var(--bad)}}
.meter{{height:14px;background:var(--line);border-radius:7px;position:relative;margin:10px 0 4px}}
.meter i{{position:absolute;left:0;top:0;bottom:0;border-radius:7px;background:currentColor}}
.meter b{{position:absolute;top:-4px;bottom:-4px;width:3px;background:var(--fg)}}
.strip{{display:flex;flex-wrap:wrap;gap:10px 34px;align-items:baseline}}
.strip div span{{display:block;font-size:15px;color:var(--mut);text-transform:uppercase;letter-spacing:.05em}}
.strip div b{{font-size:30px}}
table{{border-collapse:collapse;width:100%}} td,th{{padding:10px 10px;border-top:1px solid var(--line);text-align:left;vertical-align:top}}
th{{font-size:15px;color:var(--mut);font-weight:600;text-transform:uppercase;letter-spacing:.04em;border-top:0}}
td.n,th:nth-child(n+2){{text-align:right;font-variant-numeric:tabular-nums}} .pos th:nth-child(9),.pos th:nth-child(10){{text-align:left}}
.sym{{font-weight:700}} td.rk{{color:var(--mut);font-weight:700;width:3.2em;white-space:nowrap}} .act td{{font-size:20px}} .act .do{{font-weight:700;white-space:nowrap}}
.act tr.ok td.do{{color:var(--ok)}} .act tr.bad td.do{{color:var(--bad)}} .act tr.warn td.do{{color:var(--warn)}}
.act tr.mut td{{color:var(--mut)}} small{{display:block;font-size:14px;color:var(--mut)}}
.big{{font-size:24px;margin:4px 0}} .big2{{font-size:22px;font-weight:600}} .scroll{{overflow-x:auto}}
.banner{{padding:12px 16px;border-radius:10px;margin-bottom:12px;font-weight:600}}
.banner.warn{{background:var(--warnbg)}} .banner.bad{{background:var(--badbg);color:var(--bad)}}
.flags{{font-size:16px;color:var(--mut);margin-top:8px}}
svg{{width:100%;height:auto;display:block}} .grid{{stroke:var(--line)}} .ax{{fill:var(--mut);font-size:15px}}
.band1{{fill:var(--band1)}} .band2{{fill:var(--band2)}}
.median{{fill:none;stroke:var(--mut);stroke-width:1.5;stroke-dasharray:6 5}}
.live{{fill:none;stroke:var(--live);stroke-width:4}} circle.live{{fill:var(--live)}}
.idx{{fill:none;stroke:var(--idx);stroke-width:2.5}} circle.idx{{fill:var(--idx)}}
.base{{stroke:var(--mut);stroke-dasharray:2 4}} .ddline{{fill:none;stroke:var(--bad);stroke-width:3}} circle.ddline{{fill:var(--bad)}}
.warnline{{stroke:var(--warn);stroke-dasharray:8 6;fill:var(--warn)}} .badline{{stroke:var(--bad);stroke-dasharray:8 6;fill:var(--bad)}}
.legend{{display:flex;flex-wrap:wrap;gap:6px 22px;font-size:16px;color:var(--mut);margin-top:8px}}
.legend i{{display:inline-block;width:22px;height:5px;vertical-align:middle;margin-right:6px;border-radius:3px}}
.two{{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px}}
.pos td,.pos th{{white-space:nowrap}} .chart{{overflow-x:auto}} ul.ev{{margin:0;padding-left:20px}}
footer{{font-size:15px;color:var(--mut);margin-top:18px}}
@media (max-width:820px){{.tiles,.two{{grid-template-columns:minmax(0,1fr)}} .tile .val{{font-size:40px}} body{{font-size:18px}}
 .chart svg{{min-width:680px}} .act tr{{display:block;padding:10px 0;border-top:1px solid var(--line)}}
 .act td{{display:inline-block;border:0;padding:2px 10px 2px 0}} .act td:last-child{{display:block;font-size:18px}}
 section,.tile{{padding:14px}}}}
</style></head><body><main>
<header><h1>S44984096</h1><div class="mut">After the close of <b>{pd.Timestamp(day):%a %d %b %Y}</b> → for <b>{pd.Timestamp(tomorrow):%a %d %b}</b></div></header>
<div id="stale"></div>{warn_html}
<div class="tiles">
 <div class="tile {filt[0]}"><div class="lab">Market filter</div><div class="val {filt[0]}">{filt[1]}</div>
  <div class="sub">{filt[2]}<br>NIFTY 500 {idx_close:,.0f} vs 200-day {idx_sma:,.0f} ({pct(gap)})</div></div>
 <div class="tile {mode[0]}"><div class="lab">Risk mode</div><div class="val {mode[0]}">{mode[1]}</div>
  <div class="sub">{mode[2]} · {rs(equity * rules.RISK * mult)} a trade<br>Free slots {rules.MAX_POSITIONS - len(pv)} of {rules.MAX_POSITIONS}</div></div>
 <div class="tile {dd_cls}"><div class="lab">Drawdown from high</div><div class="val {dd_cls}">{pct(-ddpct, False)}</div>
  <div class="meter {dd_cls}"><i style="width:{fill:.0f}%"></i><b style="left:50%"></b><b style="left:75%"></b></div>
  <div class="sub">{dd_note} · high {rs(peak)}</div></div>
</div>
<section><h2>Tomorrow's actions</h2>{actions}<div class="flags">{' · '.join(flags)}</div></section>
<section><div class="strip">
 <div><span>Equity</span><b>{rs(equity)}</b></div>
 <div><span>Since start</span><b class="{'ok' if since_strat >= 0 else 'bad'}">{pct(since_strat)}</b></div>
 <div><span>NIFTY 500 same period</span><b>{pct(since_idx)}</b></div>
 <div><span>Invested</span><b>{invested / equity * 100:.0f}%</b></div>
 <div><span>Cash</span><b>{rs(st['cash'])}</b></div>
 <div><span>Open risk to stops</span><b class="{'warn' if entry_risk / equity * 100 > 6 else ''}">{entry_risk / equity * 100:.1f}%</b></div>
</div></section>
<section><h2>Positions</h2>{positions}</section>
<section><h2>Equity vs the backtest's normal range</h2><div class="chart">{eq_svg}</div>
<div class="legend"><span><i style="background:var(--live)"></i>Your account (start = 100)</span>
<span><i style="background:var(--idx)"></i>NIFTY 500</span><span><i style="background:var(--band2)"></i>Backtest: middle half of outcomes</span>
<span><i style="background:var(--band1)"></i>90% of outcomes</span><span>x-axis: trading days since start</span></div></section>
<section><h2>Drawdown</h2><div class="chart">{dd_svg}</div></section>
<div class="two">
<section><h2>Live vs backtest</h2><table>{cmp_html}</table></section>
<section><h2>Recent closed trades</h2><table>{tr_html}</table></section>
</div>
{ev_html}
<footer>Built by live.py report · started {started:%d %b %Y} with {rs(cap)} · backtest band from out/equity.csv (2006–2026).
Research, not advice.</footer>
</main>
<script>
(function(){{var d=new Date("{data_day}T18:00:00+05:30"),n=new Date(),h=(n-d)/36e5,wd=n.getDay();
var lim=(wd==1)?84:(wd==0)?60:36; if(h>lim){{document.getElementById("stale").innerHTML=
'<div class="banner bad">Data is from {pd.Timestamp(day):%a %d %b}: run  python live.py report --refresh</div>';}}}})();
</script></body></html>"""
    f = d / "dashboard.html"
    f.write_text(page, encoding="utf-8")
    return f
