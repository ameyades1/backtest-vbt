"""Slow tests on the real release cache (marked slow + realdata; run with  pytest -m slow).

  - golden reports: a fresh 10 lakh account's report on fixed dates must give the frozen orders
    (refreeze with GOLDEN_UPDATE=1 after a deliberate change or a split/bonus re-adjusts the history);
  - end-to-end smoke: scheduled_report.sh against a temporary account, offline;
  - replay: live.py acted on day by day matches backtest.py trade for trade (see tests/replay.py).
"""
import json, os, subprocess, sys
from pathlib import Path

import pandas as pd
import pytest

HERE = Path(__file__).resolve().parent
REL = HERE.parent
PY = sys.executable
pytestmark = [pytest.mark.slow, pytest.mark.realdata]
GOLD = HERE / "golden_reports"
DATES = ["2025-03-28", "2025-10-31", "2026-06-30", "2026-11-30"]


def live(d, *args):
    r = subprocess.run([PY, str(REL / "live.py"), "--dir", str(d), *map(str, args)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr + r.stdout
    return r.stdout


def fresh_report(tmp, day):
    d = tmp / day
    live(d, "init", "--capital", 1000000, "--date", day)
    live(d, "report", "--date", day)
    p = json.load(open(d / "plan.json"))
    keep = ["symbol", "setup_month", "buy_stop", "stop", "qty", "valid_until"]
    return {"day": p["day"], "market_on": p["market_on"], "data_ok": p["data_ok"],
            "orders": sorted(({k: (round(o[k], 2) if isinstance(o[k], float) else o[k]) for k in keep}
                              for o in p["orders"]), key=lambda o: o["symbol"])}


@pytest.mark.parametrize("day", DATES)
def test_golden_report(tmp_path, day):
    got = fresh_report(tmp_path, day)
    f = GOLD / f"report_{day}.json"
    if os.environ.get("GOLDEN_UPDATE") or not f.exists():
        GOLD.mkdir(exist_ok=True)
        json.dump(got, open(f, "w"), indent=1)
        pytest.skip(f"golden written: {f.name}")
    assert got == json.load(open(f))


def test_scheduled_report_smoke(tmp_path):
    d = tmp_path / "acct"
    live(d, "init", "--capital", 1000000, "--date", "2026-11-02")
    env = dict(os.environ, LIVE_DIR=str(d), PY=PY, REFRESH="0", REPORT_ARGS="--date 2026-11-30")
    r = subprocess.run(["bash", str(REL / "scheduled_report.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    log = (d / "scheduled.log").read_text()
    assert "exit 0" in log and "Traceback" not in log, log
    plan = json.load(open(d / "plan.json"))
    assert plan["day"] == "2026-11-30" and plan["data_ok"] is True and plan["orders"]
    assert (d / "dashboard.html").exists() and (d / "reports" / "2026-11-30.pdf").exists()


def test_replay_matches_backtest(tmp_path):
    sys.path.insert(0, str(HERE))
    import replay as R
    stocks = R.load_all()
    start, end = "2025-11-28", "2026-05-29"
    sim, open_, eq, _ = R.replay(start, end, mode="exact", d=tmp_path / "r", stocks=stocks)
    bt, curve = R.run_backtest(start, end, 1_000_000, stocks)
    rows = [{"symbol": p.symbol, "entry_date": p.entry_date, "qty": p.qty, "entry": p.entry, "stop": p.stop,
             "exit_date": None, "exit": None, "reason": "open"} for _, p in open_.iterrows()]
    c = R.compare(pd.concat([sim, pd.DataFrame(rows)]) if rows else sim, bt, end)
    def size_only(x):          # only the quantity differs, by at most 3% (equity drift from an earlier divergence)
        if not x.startswith("qty ") or ";" in x:
            return False
        q1, q2 = map(int, x[4:].split("/"))
        return abs(q1 / q2 - 1) <= 0.03 or abs(q1 - q2) <= 1
    print(c[c["diff"] != "same"].to_string())
    one_sided = c["diff"].isin(["only live", "only backtest"])
    prev_cash = curve.cash.shift(1)
    def cash_limited(r):       # the backtest bought what its cash allowed that day: size follows cash, not risk
        if not str(r["diff"]).startswith("qty ") or ";" in r["diff"]:
            return False
        q_bt = int(r["diff"].split("/")[1])
        return prev_cash.get(pd.Timestamp(r["entry_date"]), 0) < (q_bt + 1) * r["entry"] * 1.0011
    other = c[~one_sided & (c["diff"] != "same") & ~c["diff"].map(size_only) & ~c.apply(cash_limited, axis=1)]
    # known causes of one-sided trades: the backtest ignores a new setup while an older signal trade of the stock
    # (even one it never held) is still running, membership date, and tiny 1-share positions near the cash limit
    assert other.empty, other.to_string()
    assert one_sided.sum() <= 3, c[one_sided].to_string()
    assert abs(eq.iloc[-1] / curve.equity[:end].iloc[-1] - 1) < 0.02
