"""Fill the trading journal workbook (Trading Journal.xlsx) from live.py's records. Run after live.py report.

    python journal_sync.py                 # workbook path from live/journal_sync.json
    python journal_sync.py --xlsx "/mnt/c/.../Trading Journal.xlsx"   # first run: remembers the path
    python journal_sync.py --dry-run       # print the changes, write nothing

Reads <dir>/plan.json (written by live.py report) and <dir>/journal.csv (live.py buy / sell). Writes only:
  Trades     new buy-stop orders (strategy, symbol, setup date, buy-stop, stop, risk mode); the stop of an unfilled
             order as the weeks pass; fills (entry date, price, qty, actual stop); exits (exit date, average price,
             qty, reason); a note in "Exit note" when an order expires or is not taken.
  Skipped    triggered buy-stops with no buy recorded (no free slot / drawdown pause / not enough cash / missed it),
             and setups whose stop is above the buy-stop.
  Daily Log  one row per report day: date, market filter, equity, cash, risk mode, open positions.
Cells you type yourself are never overwritten, and nothing is written twice. The workbook is edited at the XML level
(only the touched cells change; dropdowns, formatting and formulas stay), after a backup to <workbook dir>/backups/.
It refuses to run while Excel has the workbook open.
"""
import argparse, json, os, re, shutil, sys, tempfile, zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]
STRATEGY = "S44984096"
FIRST, LAST = 5, 304                      # data rows in every journal sheet
KEEP_BACKUPS = 10
SLIPPAGE, FEE = 0.001, 0.0047             # as rules.py: buy cost per share = price x 1.001 x 1.0047
AUTO = "Auto (journal_sync)"
EPOCH = date(1899, 12, 30)


# ---- a minimal xlsx cell editor ---------------------------------------------------------------------------------
def serial(d):
    """Date -> Excel serial number."""
    d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
    if isinstance(d, datetime):
        d = d.date()
    return (d - EPOCH).days


def from_serial(n):
    return EPOCH + timedelta(days=int(float(n)))


def col_num(c):
    n = 0
    for ch in c:
        n = n * 26 + ord(ch) - 64
    return n


def _unescape(s):
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&")


class Formula(str):
    """A cell's formula (returned by Workbook.get so callers can tell it from typed text)."""


class Workbook:
    """Reads and writes single cells in an .xlsx without rewriting anything else in the file."""

    def __init__(self, path):
        self.path = Path(path)
        with zipfile.ZipFile(self.path) as z:
            self.infos = z.infolist()
            self.parts = {i.filename: z.read(i.filename) for i in self.infos}
        wb = self.parts["xl/workbook.xml"].decode()
        rels = self.parts["xl/_rels/workbook.xml.rels"].decode()
        tgt = dict(re.findall(r'<Relationship [^>]*?Id="([^"]+)"[^>]*?Target="([^"]+)"', rels))
        tgt.update({k: v for v, k in re.findall(r'<Relationship [^>]*?Target="([^"]+)"[^>]*?Id="([^"]+)"', rels)})
        self.sheet_part = {}
        for name, rid in re.findall(r'<sheet [^>]*?name="([^"]+)"[^>]*?r:id="([^"]+)"', wb):
            t = tgt[rid].lstrip("/")
            self.sheet_part[_unescape(name)] = t if t.startswith("xl/") else "xl/" + t
        self.xml = {}
        ss = self.parts.get("xl/sharedStrings.xml", b"").decode()
        self.shared = [_unescape(re.sub(r"<[^>]+>", "", re.sub(r"<rPh .*?</rPh>", "", si, flags=re.S)))
                       for si in re.findall(r"<si>(.*?)</si>", ss, re.S)]
        self.changed = set()

    def _sheet(self, name):
        if name not in self.xml:
            self.xml[name] = self.parts[self.sheet_part[name]].decode()
        return self.xml[name]

    @staticmethod
    def _row_re(r):
        return re.compile(r'<row r="%d"(?=[\s>/])[^>]*?(?:/>|>.*?</row>)' % r, re.S)

    @staticmethod
    def _cell_re(ref):
        return re.compile(r'<c r="%s"(?=[\s>/])[^>]*?(?:/>|>.*?</c>)' % ref, re.S)

    def _cell_xml(self, sheet, ref):
        r = int(re.sub(r"[A-Z]", "", ref))
        m = self._row_re(r).search(self._sheet(sheet))
        if not m:
            return None
        c = self._cell_re(ref).search(m.group(0))
        return c.group(0) if c else None

    def get(self, sheet, ref):
        """Cell value: None if empty, float for numbers, str for text, Formula for formulas."""
        x = self._cell_xml(sheet, ref)
        if x is None or x.endswith("/>"):
            return None
        f = re.search(r"<f[^>]*>(.*?)</f>|<f [^>]*/>", x, re.S)
        if f:
            return Formula(_unescape(f.group(1) or ""))
        t = re.search(r'\st="([^"]+)"', x.split(">", 1)[0])
        t = t.group(1) if t else "n"
        if t == "inlineStr":
            return _unescape(re.sub(r"<[^>]+>", "", re.search(r"<is>(.*?)</is>", x, re.S).group(1)))
        v = re.search(r"<v>(.*?)</v>", x, re.S)
        if not v or v.group(1) == "":
            return None
        if t == "s":
            return self.shared[int(v.group(1))]
        if t in ("str", "e"):
            return _unescape(v.group(1))
        if t == "b":
            return v.group(1) == "1"
        return float(v.group(1))

    def set(self, sheet, ref, value):
        """Write a number, text (inline string) or date (serial number) into a cell, keeping its style."""
        s = self._sheet(sheet)
        r = int(re.sub(r"[A-Z]", "", ref))
        col = re.sub(r"\d", "", ref)
        old = self._cell_xml(sheet, ref)
        style = ""
        if old is not None:
            m = re.search(r'\ss="(\d+)"', old.split(">", 1)[0])
            style = f' s="{m.group(1)}"' if m else ""
        if isinstance(value, (date, datetime)):
            value = serial(value)
        if value is None:
            new = f'<c r="{ref}"{style}/>'
        elif isinstance(value, bool):
            new = f'<c r="{ref}"{style} t="b"><v>{int(value)}</v></c>'
        elif isinstance(value, (int, float)):
            new = f'<c r="{ref}"{style}><v>{repr(float(value)) if isinstance(value, float) else value}</v></c>'
        else:
            new = f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'
        m = self._row_re(r).search(s)
        if not m:                                                     # add the row in order
            row = f'<row r="{r}">{new}</row>'
            s = s.replace("<sheetData/>", "<sheetData></sheetData>")
            later = [x for x in re.finditer(r'<row r="(\d+)"', s) if int(x.group(1)) > r]
            i = later[0].start() if later else s.index("</sheetData>")
            s = s[:i] + row + s[i:]
        else:
            row = m.group(0)
            if row.endswith("/>"):
                row = row[:-2] + "></row>"
            if old is not None:
                row2 = row.replace(old, new, 1)
            else:
                later = [x for x in re.finditer(r'<c r="([A-Z]+)%d"' % r, row) if col_num(x.group(1)) > col_num(col)]
                i = later[0].start() if later else row.rindex("</row>")
                row2 = row[:i] + new + row[i:]
            s = s[:m.start()] + row2 + s[m.end():]
        self.xml[sheet] = s
        self.changed.add(sheet)

    def save(self, path=None):
        path = Path(path or self.path)
        parts = dict(self.parts)
        for name in self.changed:
            parts[self.sheet_part[name]] = self.xml[name].encode()
        if self.changed:                                              # recalculate formulas when Excel opens it
            wb = parts["xl/workbook.xml"].decode()
            if "fullCalcOnLoad" not in wb:
                wb = re.sub(r"<calcPr([^>]*?)/>", r'<calcPr\1 fullCalcOnLoad="1"/>', wb) if "<calcPr" in wb else \
                    wb.replace("</workbook>", '<calcPr fullCalcOnLoad="1"/></workbook>')
                parts["xl/workbook.xml"] = wb.encode()
        fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=path.parent)
        os.close(fd)
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for i in self.infos:
                z.writestr(i, parts[i.filename])
        os.replace(tmp, path)


# ---- reading the journal sheets ---------------------------------------------------------------------------------
def text(v):
    return "" if v is None or isinstance(v, Formula) else (f"{v:g}" if isinstance(v, float) else str(v)).strip()


def blank(v):
    return v is None or isinstance(v, Formula) or (isinstance(v, str) and not v.strip())


def as_date(v):
    return from_serial(v) if isinstance(v, float) else None


def free_row(wb, sheet, key_cols):
    """First data row whose key columns are all empty."""
    for r in range(FIRST, LAST + 1):
        if all(blank(wb.get(sheet, f"{c}{r}")) for c in key_cols):
            return r
    raise SystemExit(f"{sheet}: no empty row left between {FIRST} and {LAST}; add rows to the template")


def trades_rows(wb):
    out = []
    for r in range(FIRST, LAST + 1):
        sym = text(wb.get("Trades", f"C{r}")).upper()
        if sym:
            out.append(dict(row=r, symbol=sym, strategy=text(wb.get("Trades", f"B{r}")),
                            setup=as_date(wb.get("Trades", f"D{r}")), entry_date=wb.get("Trades", f"J{r}"),
                            qty=wb.get("Trades", f"L{r}"), exit_date=wb.get("Trades", f"Q{r}"),
                            exit_price=wb.get("Trades", f"R{r}"), exit_qty=wb.get("Trades", f"S{r}"),
                            stop=wb.get("Trades", f"F{r}"), note=text(wb.get("Trades", f"AC{r}"))))
    return out


def skipped_keys(wb):
    keys = set()
    for r in range(FIRST, LAST + 1):
        sym = text(wb.get("Skipped", f"C{r}")).upper()
        if sym:
            keys.add((sym, as_date(wb.get("Skipped", f"D{r}"))))
    return keys


def mode_name(mult):
    return "Paused" if mult == 0 else "Half" if mult < 1 else "Full"


def exit_reason(why):
    w = (why or "").lower()
    for keys, reason in ((("trim", "cap"), "Trim (position cap)"), (("time",), "Time stop"),
                         (("supertrend", "trend"), "Trend exit"), (("split", "bonus", "demerger", "corporate"),
                                                                    "Corporate action"),
                         (("stop",), "Stop"), (("manual", "deviation"), "Manual (deviation)")):
        if any(k in w for k in keys):
            return reason
    return None


# ---- the sync (pure: workbook + records in, changes out) -------------------------------------------------------
def sync(wb, plan, events, done):
    """Apply plan.json and new journal.csv events to the workbook. `done`: keys of events already written (updated
    in place). Returns a list of human-readable changes."""
    log = []
    day = date.fromisoformat(plan["day"])
    mode = mode_name(plan["mult"])
    rows = trades_rows(wb)

    def find_order(sym, setup):
        return next((t for t in rows if t["symbol"] == sym and t["setup"] == setup), None)

    def add_skip(o, reason, rule, why, note):
        key = (o["symbol"], date.fromisoformat(o["setup_month"]))
        if key in skips:
            return
        r = free_row(wb, "Skipped", ["A", "C"])
        for c, v in (("A", day), ("B", STRATEGY), ("C", o["symbol"]), ("D", key[1]), ("E", o["buy_stop"]),
                     ("F", o["stop"]), ("G", reason), ("H", rule), ("I", why), ("K", note)):
            if v is not None:
                wb.set("Skipped", f"{c}{r}", v)
        skips.add(key)
        log.append(f"Skipped row {r}: {o['symbol']} ({reason})")

    skips = skipped_keys(wb)

    # 1. buy-stop orders from the report
    for o in plan["orders"]:
        sym, setup = o["symbol"].upper(), date.fromisoformat(o["setup_month"])
        t = find_order(sym, setup)
        if o.get("trig_date"):
            trig = date.fromisoformat(o["trig_date"])
            if trig >= day:                     # triggered today: you may still record the buy tonight
                continue
            if any(e["action"] == "buy" and e["symbol"].removesuffix(".NS").upper() == sym
                   and date.fromisoformat(e["date"]) >= trig for e in events):
                continue                        # bought (recorded late): the fill is written in step 3
            price = o.get("trig_price") or o["buy_stop"]
            if plan["positions"] >= plan.get("max_positions", 10):
                reason, rule, why = "No free slot", "Rule", f"{AUTO}: all {plan.get('max_positions', 10)} slots in use"
            elif plan["mult"] == 0:
                reason, rule, why = "Drawdown pause", "Rule", f"{AUTO}: 21-day pause after a 15% drawdown"
            elif plan["cash"] < price * (1 + SLIPPAGE) * (1 + FEE):
                reason, rule, why = "Not enough cash", "Rule", f"{AUTO}: cash Rs {plan['cash']:,.0f} buys no share"
            else:
                reason, rule, why = "Missed it", None, f"{AUTO}: triggered with no buy recorded. Write why, and set " \
                                                       f"Rule or My choice"
            add_skip(o, reason, rule, why, f"Triggered {trig:%d %b %Y} at {price:,.2f}")
            if t and blank(t["entry_date"]) and not t["note"]:
                t["note"] = f"Not taken: {reason} (see Skipped)"
                wb.set("Trades", f"AC{t['row']}", t["note"])
                log.append(f"Trades row {t['row']}: {sym} marked not taken")
            continue
        if o.get("stop_above"):
            add_skip(o, "Stop above buy-stop", "Rule", f"{AUTO}: the stop is at or above the buy-stop", "")
            continue
        if t is None:
            r = free_row(wb, "Trades", ["B", "C"])
            for c, v in (("B", STRATEGY), ("C", sym), ("D", setup), ("E", o["buy_stop"]), ("F", o["stop"]),
                         ("I", mode)):
                wb.set("Trades", f"{c}{r}", v)
            rows.append(dict(row=r, symbol=sym, strategy=STRATEGY, setup=setup, entry_date=None, qty=None,
                             exit_date=None, exit_price=None, exit_qty=None, stop=o["stop"], note=""))
            log.append(f"Trades row {r}: new order {sym} buy-stop {o['buy_stop']:,.2f} stop {o['stop']:,.2f}")
        elif blank(t["entry_date"]):
            if not isinstance(t["stop"], float) or abs(t["stop"] - o["stop"]) > 0.005:
                wb.set("Trades", f"F{t['row']}", o["stop"])
                log.append(f"Trades row {t['row']}: {sym} stop {text(t['stop']) or '-'} -> {o['stop']:,.2f}")
            if text(wb.get("Trades", f"I{t['row']}")) != mode:
                wb.set("Trades", f"I{t['row']}", mode)
                log.append(f"Trades row {t['row']}: {sym} risk mode -> {mode}")

    # 2. orders that expired without triggering
    for t in rows:
        if t["setup"] and blank(t["entry_date"]) and not t["note"]:
            valid_until = _month_end(_month_end(t["setup"]) + timedelta(days=1))
            if day > valid_until:
                t["note"] = f"Order expired {valid_until:%d %b %Y}, not triggered"
                wb.set("Trades", f"AC{t['row']}", t["note"])
                log.append(f"Trades row {t['row']}: {t['symbol']} order expired")

    # 3. fills and exits from journal.csv, oldest first, each once
    for e in events:
        key = "|".join(str(e.get(k, "")) for k in ("date", "action", "symbol", "price", "qty"))
        if key in done or e["action"] not in ("buy", "sell"):
            continue
        sym, d, price, qty = e["symbol"].removesuffix(".NS").upper(), date.fromisoformat(e["date"]), \
            float(e["price"]), int(float(e["qty"]))
        if e["action"] == "buy":
            open_orders = [t for t in rows if t["symbol"] == sym and blank(t["entry_date"])
                           and (t["setup"] is None or t["setup"] < d) and not t["note"].startswith("Order expired")]
            t = max(open_orders, key=lambda t: t["setup"] or date.min) if open_orders else None
            if t is None:
                r = free_row(wb, "Trades", ["B", "C"])
                wb.set("Trades", f"B{r}", STRATEGY); wb.set("Trades", f"C{r}", sym); wb.set("Trades", f"I{r}", mode)
                t = dict(row=r, symbol=sym, setup=None, stop=None, note="")
                log.append(f"Trades row {r}: {sym} bought with no order row: new trade row")
                rows.append(t)
            r = t["row"]
            wb.set("Trades", f"J{r}", d); wb.set("Trades", f"K{r}", price); wb.set("Trades", f"L{r}", qty)
            m = re.search(r"stop ([\d.]+)", e.get("note", "") or "")
            if m:
                wb.set("Trades", f"F{r}", float(m.group(1)))
            if t.get("note", "").startswith("Not taken"):
                wb.set("Trades", f"AC{r}", None)
            t.update(entry_date=float(serial(d)), qty=float(qty), exit_date=None, exit_price=None, exit_qty=None)
            log.append(f"Trades row {r}: bought {qty} {sym} at {price:,.2f} on {d:%d %b}")
        else:
            held = [t for t in rows if t["symbol"] == sym and not blank(t["entry_date"]) and blank(t["exit_date"])]
            if not held:
                log.append(f"WARNING: sell of {sym} on {d} but no open trade in the sheet; not written")
                done.add(key)
                continue
            t = held[0]; r = t["row"]
            prev_q = t["exit_qty"] if isinstance(t["exit_qty"], float) else 0.0
            prev_p = t["exit_price"] if isinstance(t["exit_price"], float) else 0.0
            q = prev_q + qty
            avg = (prev_p * prev_q + price * qty) / q
            wb.set("Trades", f"R{r}", round(avg, 4)); wb.set("Trades", f"S{r}", q)
            why = (e.get("note", "") or "").split(";")[0].strip()
            reason = exit_reason(why)
            if reason:
                wb.set("Trades", f"T{r}", reason)
            full = isinstance(t["qty"], float) and q >= t["qty"]
            if full:
                wb.set("Trades", f"Q{r}", d)
            t.update(exit_qty=q, exit_price=avg, exit_date=float(serial(d)) if full else None)
            log.append(f"Trades row {r}: sold {qty} {sym} at {price:,.2f} on {d:%d %b}"
                       + ("" if full else f" (part: {q:g} of {t['qty']:g})"))
        done.add(key)

    # 4. daily log: one row per report day, never before the last row you have
    dates = [as_date(wb.get("Daily Log", f"A{r}")) for r in range(FIRST, LAST + 1)]
    last = max([x for x in dates if x], default=None)
    if last is None or day > last:
        r = free_row(wb, "Daily Log", ["A", "C"])
        for c, v in (("A", day), ("B", "Above" if plan["market_on"] else "Below"), ("C", round(plan["equity"], 2)),
                     ("D", round(plan["cash"], 2)), ("G", mode), ("H", plan["positions"])):
            wb.set("Daily Log", f"{c}{r}", v)
        log.append(f"Daily Log row {r}: {day:%d %b %Y} equity {plan['equity']:,.0f}")
    return log


def _month_end(d):
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


# ---- files ------------------------------------------------------------------------------------------------------
def read_events(path):
    import csv
    if not Path(path).exists():
        return []
    with open(path, newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("action") in ("buy", "sell")]


def lock_file(xlsx):
    return Path(xlsx).with_name("~$" + Path(xlsx).name)


def backup(xlsx, keep=KEEP_BACKUPS, now=None):
    xlsx = Path(xlsx)
    bdir = xlsx.parent / "backups"
    bdir.mkdir(exist_ok=True)
    f = bdir / f"{xlsx.stem} {(now or datetime.now()):%Y%m%d-%H%M%S}{xlsx.suffix}"
    shutil.copy2(xlsx, f)
    old = sorted(bdir.glob(f"{xlsx.stem} [0-9]*{xlsx.suffix}"))
    for x in old[:-keep]:
        x.unlink()
    return f


def run(live_dir, xlsx, dry_run=False):
    live_dir = Path(live_dir)
    if lock_file(xlsx).exists():
        raise SystemExit(f"Excel has the workbook open ({lock_file(xlsx).name} exists): close it and run again")
    plan_f = live_dir / "plan.json"
    if not plan_f.exists():
        raise SystemExit(f"no {plan_f}: run live.py report first")
    plan = json.load(open(plan_f))
    if plan.get("data_ok") is False:
        print(f"journal_sync: the {plan['day']} report has a DATA PROBLEM ({'; '.join(p[2] for p in plan['data_problems'] if p[0] == 'error')}): "
              f"journal not updated; fix the data, rerun live.py report, then journal_sync.py")
        return []
    state_f = live_dir / "journal_sync_state.json"
    state = json.load(open(state_f)) if state_f.exists() else {"done": []}
    done = set(state["done"])
    wb = Workbook(xlsx)
    log = sync(wb, plan, read_events(live_dir / "journal.csv"), done)
    if not log:
        print("journal_sync: workbook already up to date")
        return log
    print("\n".join(("[dry run] " if dry_run else "") + x for x in log))
    if dry_run:
        return log
    b = backup(xlsx)
    wb.save()
    state["done"] = sorted(done)
    json.dump(state, open(state_f, "w"), indent=1)
    print(f"journal_sync: {len(log)} change(s) written to {Path(xlsx).name} (backup {b.name})")
    return log


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=str(ROOT / "live"))
    ap.add_argument("--xlsx", help="journal workbook; remembered in <dir>/journal_sync.json")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    cfg_f = Path(a.dir) / "journal_sync.json"
    cfg = json.load(open(cfg_f)) if cfg_f.exists() else {}
    if a.xlsx:
        cfg["workbook"] = a.xlsx
        json.dump(cfg, open(cfg_f, "w"), indent=1)
    if not cfg.get("workbook"):
        raise SystemExit("give the workbook once with --xlsx PATH")
    if not Path(cfg["workbook"]).exists():
        raise SystemExit(f"workbook not found: {cfg['workbook']}")
    run(a.dir, cfg["workbook"], a.dry_run)


if __name__ == "__main__":
    main()
