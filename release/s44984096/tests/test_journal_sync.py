"""Unit tests for journal_sync.py.  Run:  .venv/bin/python -m unittest release/s44984096/tests/test_journal_sync.py -v

A fixture workbook with the journal's layout (sheets, header rows, data rows 5-304, formulas, dropdowns, styles) is
built with openpyxl in a temp folder; results are read back with openpyxl, as Excel would see them.
Set JOURNAL_XLSX=/path/to/Trading Journal.xlsx to also dry-run against a copy of the real workbook.
"""
import json, os, shutil, sys, tempfile, unittest, zipfile
from datetime import date, datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import journal_sync as js  # noqa: E402

GREY = PatternFill("solid", fgColor="DDDDDD")


def make_workbook(path, lt_row=True):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    st = wb.create_sheet("Strategies")
    st["A4"], st["E4"] = "ID", "Risk per trade"
    st["A5"], st["E5"] = "S44984096", 0.01
    tr = wb.create_sheet("Trades")
    heads = ["#", "Strategy", "Symbol", "Setup date", "Entry (planned)", "Stop (planned)", "Qty (planned)",
             "Equity at entry", "Risk mode", "Entry date", "Entry price (actual)", "Qty (actual)", "Slippage %",
             "Risk Rs", "Risk % of equity", "Stop placed (GTT) date", "Exit date", "Exit price (actual)", "Exit qty",
             "Exit reason", "Charges Rs (both sides)", "Net P&L Rs", "R multiple", "Days held", "Status",
             "Rules followed?", "If no: which rule and why", "Entry note", "Exit note", "Corrects row #"]
    for i, h in enumerate(heads, 1):
        tr.cell(4, i, h)
    for r in range(5, 305):
        tr[f"A{r}"] = f'=IF(C{r}="","",ROW()-4)'
        tr[f"G{r}"] = f'=IF(OR(E{r}="",F{r}=""),"",ROUNDDOWN(10000/(E{r}-F{r}),0))'
        tr[f"G{r}"].fill = GREY
        tr[f"Y{r}"] = f'=IF(C{r}="","",IF(Q{r}<>"","Closed",IF(J{r}<>"","Open","")))'
        for c in "DJQ":
            tr[f"{c}{r}"].number_format = "dd-mmm-yyyy"
        tr[f"E{r}"].number_format = "#,##0.00"
    dv = DataValidation(type="list", formula1='"Full,Half,Paused"', allow_blank=True)
    dv.add("I5:I304"); tr.add_data_validation(dv)
    sk = wb.create_sheet("Skipped")
    for i, h in enumerate(["Date", "Strategy", "Symbol", "Setup date", "Entry (planned)", "Stop", "Reason",
                           "Rule or my choice?", "Why", "What it did later", "Note"], 1):
        sk.cell(4, i, h)
    for r in range(5, 305):
        sk[f"A{r}"].number_format = "dd-mmm-yyyy"; sk[f"D{r}"].number_format = "dd-mmm-yyyy"
    dl = wb.create_sheet("Daily Log")
    for i, h in enumerate(["Date", "NIFTY 500 vs 200-day", "Equity Rs", "Cash Rs", "Equity high Rs", "Drawdown %",
                           "Risk mode", "Open positions"], 1):
        dl.cell(4, i, h)
    for r in range(5, 305):
        dl[f"A{r}"].number_format = "dd-mmm-yyyy"
        dl[f"E{r}"] = f'=IF(C{r}="","",MAX($C$5:C{r}))'
    if lt_row:                       # the row the user typed by hand
        tr["B5"], tr["C5"], tr["D5"], tr["E5"], tr["F5"], tr["I5"] = "S44984096", "LT", datetime(2026, 11, 30), \
            4259, 4098, "Full"
        dl["A5"], dl["B5"], dl["C5"], dl["D5"], dl["G5"] = datetime(2026, 12, 5), "Above", 1000000, 1000000, "Full"
    wb.save(path)


def order(sym, bs, stop, qty=10, trig=None, price=None, setup="2026-11-30", stop_above=False):
    return {"symbol": sym, "setup_month": setup, "buy_stop": bs, "stop": stop, "qty": qty, "valid_until": "2026-12-31",
            "trig_date": trig, "trig_price": price, "stop_above": stop_above}


def plan(day="2026-12-07", orders=(), equity=1e6, cash=1e6, mult=1.0, positions=0, market_on=True):
    return {"day": day, "tomorrow": day, "market_on": market_on, "equity": equity, "cash": cash, "mult": mult,
            "positions": positions, "max_positions": 10, "orders": list(orders)}


def buy(d, sym, price, qty, stop):
    return {"date": d, "action": "buy", "symbol": f"{sym}.NS", "price": str(price), "qty": str(qty),
            "note": f"stop {stop:.2f}; 25-day check x"}


def sell(d, sym, price, qty, why=""):
    return {"date": d, "action": "sell", "symbol": f"{sym}.NS", "price": str(price), "qty": str(qty),
            "note": f"{why}; +1.00R; net Rs 100"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.x = self.tmp / "Trading Journal.xlsx"
        make_workbook(self.x)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def sync(self, p, events=(), done=None):
        wb = js.Workbook(self.x)
        done = set() if done is None else done
        log = js.sync(wb, p, list(events), done)
        wb.save()
        return log, done

    def ws(self, name):
        return openpyxl.load_workbook(self.x)[name]

    def find(self, sheet, sym):
        ws = self.ws(sheet)
        return [r for r in range(5, 305) if ws[f"C{r}"].value == sym]


# ---- the cell editor ---------------------------------------------------------------------------------------------
class TestWorkbook(Base):
    def test_read_values_types(self):
        wb = js.Workbook(self.x)
        self.assertEqual(wb.get("Trades", "C5"), "LT")
        self.assertEqual(wb.get("Trades", "E5"), 4259.0)
        self.assertEqual(js.from_serial(wb.get("Trades", "D5")), date(2026, 11, 30))
        self.assertIsInstance(wb.get("Trades", "G5"), js.Formula)
        self.assertIsNone(wb.get("Trades", "K5"))
        self.assertIsNone(wb.get("Trades", "C99"))
        self.assertIsNone(wb.get("Trades", "ZZ999"))

    def test_shared_strings_read(self):
        """Excel stores typed text as shared strings (openpyxl writes inline ones): inject a shared-strings part with
        plain, rich-text and phonetic entries and cells that point at them."""
        z = zipfile.ZipFile(self.x)
        parts = {i: z.read(i.filename) for i in z.infolist()}
        ss = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="3" uniqueCount="3">'
              '<si><t>Full</t></si><si><r><t>M&amp;</t></r><r><rPr><b/></rPr><t>M</t></r></si>'
              '<si><t>Above</t><rPh sb="0" eb="1"><t>x</t></rPh></si></sst>').encode()
        sheet = js.Workbook(self.x).sheet_part["Trades"]
        out = zipfile.ZipFile(self.x, "w")
        for i, b in parts.items():
            if i.filename == sheet:
                b = b.decode().replace('<c r="I5" t="inlineStr"><is><t>Full</t></is></c>', '<c r="I5" t="s"><v>0</v></c>')
                b = b.replace('<c r="C5" t="inlineStr"><is><t>LT</t></is></c>', '<c r="C5" t="s"><v>1</v></c>').encode()
            out.writestr(i, b)
        out.writestr("xl/sharedStrings.xml", ss)
        out.close()
        wb = js.Workbook(self.x)
        self.assertEqual(wb.shared, ["Full", "M&M", "Above"])
        self.assertEqual((wb.get("Trades", "I5"), wb.get("Trades", "C5")), ("Full", "M&M"))
        wb.set("Trades", "I5", "Half")                       # overwrite a shared-string cell with inline text
        self.assertEqual(wb.get("Trades", "I5"), "Half")

    def test_write_types_and_style_kept(self):
        wb = js.Workbook(self.x)
        wb.set("Trades", "C6", "M&M <x>")
        wb.set("Trades", "E6", 3570.5)
        wb.set("Trades", "L6", 46)
        wb.set("Trades", "D6", date(2026, 11, 30))
        wb.save()
        ws = self.ws("Trades")
        self.assertEqual(ws["C6"].value, "M&M <x>")
        self.assertEqual(ws["E6"].value, 3570.5)
        self.assertEqual(ws["E6"].number_format, "#,##0.00")
        self.assertEqual(ws["L6"].value, 46)
        self.assertEqual(ws["D6"].value, datetime(2026, 11, 30))
        self.assertEqual(ws["D6"].number_format, "dd-mmm-yyyy")

    def test_cells_inserted_in_column_order(self):
        wb = js.Workbook(self.x)
        wb.set("Trades", "AD7", "z"); wb.set("Trades", "B7", "a"); wb.set("Trades", "K7", 1.5)
        row = js.Workbook._row_re(7).search(wb._sheet("Trades")).group(0)
        cols = [js.col_num(c) for c in __import__("re").findall(r'<c r="([A-Z]+)7"', row)]
        self.assertEqual(cols, sorted(cols))
        wb.save()
        ws = self.ws("Trades")
        self.assertEqual((ws["B7"].value, ws["K7"].value, ws["AD7"].value), ("a", 1.5, "z"))

    def test_overwrite_and_clear(self):
        wb = js.Workbook(self.x)
        wb.set("Trades", "E5", 4300); wb.set("Trades", "I5", None)
        wb.save()
        ws = self.ws("Trades")
        self.assertEqual(ws["E5"].value, 4300)
        self.assertIsNone(ws["I5"].value)

    def test_new_row_created_in_order(self):
        wb = js.Workbook(self.x)
        wb.set("Trades", "C400", "NEW")
        wb.set("Trades", "C2", "TOP")
        wb.save()
        s = zipfile.ZipFile(self.x).read(js.Workbook(self.x).sheet_part["Trades"]).decode()
        nums = [int(n) for n in __import__("re").findall(r'<row r="(\d+)"', s)]
        self.assertEqual(nums, sorted(nums))
        ws = self.ws("Trades")
        self.assertEqual((ws["C400"].value, ws["C2"].value), ("NEW", "TOP"))

    def test_self_closing_row(self):
        wb = js.Workbook(self.x)
        s = wb._sheet("Trades")
        m = js.Workbook._row_re(9).search(s)
        wb.xml["Trades"] = s[:m.start()] + '<row r="9"/>' + s[m.end():]
        wb.set("Trades", "C9", "SBIN")
        self.assertEqual(wb.get("Trades", "C9"), "SBIN")
        wb.save()
        self.assertEqual(self.ws("Trades")["C9"].value, "SBIN")

    def test_cell_regex_does_not_overrun_neighbours(self):
        wb = js.Workbook(self.x)
        wb.set("Trades", "K5", 4260.0)     # K5 is an empty self-closing cell between other cells
        wb.save()
        ws = self.ws("Trades")
        self.assertEqual((ws["J5"].value, ws["K5"].value, ws["L5"].value), (None, 4260.0, None))
        self.assertTrue(str(ws["G5"].value).startswith("=IF("))

    def test_formulas_validation_other_parts_untouched(self):
        before = {n: zipfile.ZipFile(self.x).read(n) for n in zipfile.ZipFile(self.x).namelist()}
        wb = js.Workbook(self.x)
        wb.set("Trades", "C6", "SBIN")
        wb.save()
        z = zipfile.ZipFile(self.x)
        part = wb.sheet_part["Trades"]
        for n, b in before.items():
            if n not in (part, "xl/workbook.xml"):
                self.assertEqual(z.read(n), b, n)
        ws = self.ws("Trades")
        self.assertEqual(ws["G300"].value, '=IF(OR(E300="",F300=""),"",ROUNDDOWN(10000/(E300-F300),0))')
        self.assertEqual(len(ws.data_validations.dataValidation), 1)
        self.assertEqual(ws["G5"].fill.fgColor.rgb, "00DDDDDD")
        self.assertIn(b'fullCalcOnLoad="1"', z.read("xl/workbook.xml"))

    def test_no_change_no_rewrite_of_workbook_xml(self):
        b = zipfile.ZipFile(self.x).read("xl/workbook.xml")
        js.Workbook(self.x).save()
        self.assertEqual(zipfile.ZipFile(self.x).read("xl/workbook.xml"), b)

    def test_bool_and_error_cells(self):
        wb = js.Workbook(self.x)
        wb.set("Trades", "Z5", True)
        self.assertIs(wb.get("Trades", "Z5"), True)
        s = wb._sheet("Trades")
        wb.xml["Trades"] = s.replace('<c r="Z5" t="b"><v>1</v></c>', '<c r="Z5" t="e"><v>#N/A</v></c>')
        self.assertEqual(wb.get("Trades", "Z5"), "#N/A")
        wb.set("Trades", "Z5", False)
        wb.save()
        self.assertIs(self.ws("Trades")["Z5"].value, False)

    def test_empty_sheet_and_missing_calcpr(self):
        z = zipfile.ZipFile(self.x)
        parts = {i: z.read(i.filename) for i in z.infolist()}
        part = js.Workbook(self.x).sheet_part["Skipped"]
        out = zipfile.ZipFile(self.x, "w")
        for i, b in parts.items():
            if i.filename == part:
                b = __import__("re").sub(rb"<sheetData>.*</sheetData>", b"<sheetData/>", b, flags=__import__("re").S)
            if i.filename == "xl/workbook.xml":
                b = __import__("re").sub(rb"<calcPr[^>]*/>", b"", b)
            out.writestr(i, b)
        out.close()
        wb = js.Workbook(self.x)
        wb.set("Skipped", "C5", "BEL")
        wb.save()
        self.assertEqual(self.ws("Skipped")["C5"].value, "BEL")
        self.assertIn(b'fullCalcOnLoad="1"', zipfile.ZipFile(self.x).read("xl/workbook.xml"))

    def test_serial_round_trip(self):
        self.assertEqual(js.serial(date(2026, 11, 30)), 46356)
        self.assertEqual(js.serial("2026-12-05"), 46361)
        self.assertEqual(js.serial(datetime(2026, 12, 5, 13, 0)), 46361)
        self.assertEqual(js.from_serial(46356.0), date(2026, 11, 30))


# ---- orders ------------------------------------------------------------------------------------------------------
class TestOrders(Base):
    def test_new_orders_added_existing_not_duplicated(self):
        log, _ = self.sync(plan(orders=[order("LT", 4259, 4098), order("M&M", 3570, 3350.3), order("IOC", 151.84, 140.51)]))
        ws = self.ws("Trades")
        self.assertEqual(self.find("Trades", "LT"), [5])
        r = self.find("Trades", "M&M")[0]
        self.assertEqual(r, 6)
        self.assertEqual((ws[f"B{r}"].value, ws[f"D{r}"].value, ws[f"E{r}"].value, ws[f"F{r}"].value, ws[f"I{r}"].value),
                         ("S44984096", datetime(2026, 11, 30), 3570, 3350.3, "Full"))
        self.assertEqual(self.find("Trades", "IOC"), [7])
        self.assertTrue(str(ws["G6"].value).startswith("="))          # formula kept in the new row

    def test_idempotent(self):
        p = plan(orders=[order("LT", 4259, 4098), order("M&M", 3570, 3350.3)])
        self.sync(p)
        before = self.x.read_bytes()
        log, _ = self.sync(p)
        self.assertEqual(log, [])
        self.assertEqual(len(self.find("Trades", "M&M")), 1)

    def test_stop_follows_weekly_low_until_filled(self):
        self.sync(plan(orders=[order("LT", 4259, 4098)]))
        log, _ = self.sync(plan(day="2026-12-14", orders=[order("LT", 4259, 4150.5)]))
        self.assertEqual(self.ws("Trades")["F5"].value, 4150.5)
        self.assertTrue(any("stop" in x for x in log))

    def test_filled_order_stop_not_changed(self):
        self.sync(plan(orders=[order("LT", 4259, 4098)]), [buy("2026-12-08", "LT", 4265, 46, 4120)])
        self.sync(plan(day="2026-12-14", orders=[order("LT", 4259, 4200)]))
        self.assertEqual(self.ws("Trades")["F5"].value, 4120)

    def test_risk_mode_half_and_paused(self):
        self.sync(plan(orders=[order("SBIN", 1181.6, 1106.8)], mult=0.5))
        r = self.find("Trades", "SBIN")[0]
        self.assertEqual(self.ws("Trades")[f"I{r}"].value, "Half")
        self.sync(plan(day="2026-12-08", orders=[order("SBIN", 1181.6, 1106.8)], mult=0.0))
        self.assertEqual(self.ws("Trades")[f"I{r}"].value, "Paused")
        self.assertEqual(self.ws("Trades")["I5"].value, "Full")     # LT not in this plan: untouched

    def test_same_symbol_new_month_is_new_row(self):
        self.sync(plan(orders=[order("LT", 4259, 4098)]))
        self.sync(plan(day="2027-01-04", orders=[order("LT", 4400, 4200, setup="2026-12-31")]))
        self.assertEqual(len(self.find("Trades", "LT")), 2)

    def test_order_expires(self):
        self.sync(plan(orders=[order("M&M", 3570, 3350.3)]))
        log, _ = self.sync(plan(day="2026-12-31"))
        r = self.find("Trades", "M&M")[0]
        self.assertIsNone(self.ws("Trades")[f"AC{r}"].value)
        log, _ = self.sync(plan(day="2027-01-01"))
        self.assertEqual(self.ws("Trades")[f"AC{r}"].value, "Order expired 31 Dec 2026, not triggered")
        log, _ = self.sync(plan(day="2027-01-02"))
        self.assertFalse(any("expired" in x for x in log))

    def test_user_note_never_overwritten(self):
        wb = js.Workbook(self.x); wb.set("Trades", "AC5", "my note"); wb.save()
        self.sync(plan(day="2027-01-05"))
        self.assertEqual(self.ws("Trades")["AC5"].value, "my note")

    def test_trades_sheet_full(self):
        wb = js.Workbook(self.x)
        for r in range(5, 305):
            wb.set("Trades", f"C{r}", f"X{r}")
        wb.save()
        with self.assertRaises(SystemExit):
            self.sync(plan(orders=[order("NEW", 10, 9)]))


# ---- skipped -----------------------------------------------------------------------------------------------------
class TestSkipped(Base):
    def row(self, sym):
        ws = self.ws("Skipped")
        r = self.find("Skipped", sym)
        self.assertEqual(len(r), 1, sym)
        return {c: ws[f"{c}{r[0]}"].value for c in "ABCDEFGHIK"}

    def test_triggered_today_waits(self):
        log, _ = self.sync(plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-07", price=423.65)]))
        self.assertEqual(self.find("Skipped", "BEL"), [])

    def test_missed_it_leaves_rule_for_you(self):
        self.sync(plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-03", price=423.65)]))
        r = self.row("BEL")
        self.assertEqual((r["G"], r["H"], r["B"]), ("Missed it", None, "S44984096"))
        self.assertIn("Write why", r["I"])
        self.assertEqual(r["K"], "Triggered 03 Dec 2026 at 423.65")
        self.assertEqual((r["A"], r["D"], r["E"], r["F"]), (datetime(2026, 12, 7), datetime(2026, 11, 30), 423.65, 395.8))

    def test_no_free_slot(self):
        self.sync(plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-03", price=423.65)], positions=10))
        self.assertEqual((self.row("BEL")["G"], self.row("BEL")["H"]), ("No free slot", "Rule"))

    def test_drawdown_pause(self):
        self.sync(plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-03", price=423.65)], mult=0.0))
        self.assertEqual(self.row("BEL")["G"], "Drawdown pause")

    def test_not_enough_cash(self):
        self.sync(plan(orders=[order("MARUTI", 14333, 13340, trig="2026-12-03", price=14333)], cash=14000))
        self.assertEqual((self.row("MARUTI")["G"], self.row("MARUTI")["H"]), ("Not enough cash", "Rule"))

    def test_slot_rule_beats_cash_rule(self):
        self.sync(plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-03", price=423.65)], positions=10, cash=0))
        self.assertEqual(self.row("BEL")["G"], "No free slot")

    def test_gap_price_in_note(self):
        self.sync(plan(orders=[order("SBILIFE", 1887, 1795, trig="2026-12-01", price=1891)]))
        self.assertEqual(self.row("SBILIFE")["K"], "Triggered 01 Dec 2026 at 1,891.00")

    def test_existing_skipped_row_not_duplicated(self):
        wb = js.Workbook(self.x)
        for c, v in (("A", date(2026, 12, 5)), ("C", "BEL"), ("D", date(2026, 11, 30)), ("G", "Missed it"), ("H", "Rule")):
            wb.set("Skipped", f"{c}5", v)
        wb.save()
        self.sync(plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-03", price=423.65)]))
        self.assertEqual(self.find("Skipped", "BEL"), [5])
        self.assertEqual(self.ws("Skipped")["H5"].value, "Rule")

    def test_skip_marks_trades_row(self):
        self.sync(plan(orders=[order("M&M", 3570, 3350.3)]))
        self.sync(plan(day="2026-12-09", orders=[order("M&M", 3570, 3350.3, trig="2026-12-08", price=3575)]))
        r = self.find("Trades", "M&M")[0]
        self.assertEqual(self.ws("Trades")[f"AC{r}"].value, "Not taken: Missed it (see Skipped)")

    def test_late_buy_is_not_skipped(self):
        self.sync(plan(orders=[order("M&M", 3570, 3350.3)]))
        log, _ = self.sync(plan(day="2026-12-10", orders=[order("M&M", 3570, 3350.3, trig="2026-12-08", price=3575)]),
                           [buy("2026-12-08", "M&M", 3576, 45, 3350.3)])
        self.assertEqual(self.find("Skipped", "M&M"), [])
        r = self.find("Trades", "M&M")[0]
        self.assertEqual(self.ws("Trades")[f"K{r}"].value, 3576)

    def test_stop_above_buy_stop(self):
        self.sync(plan(orders=[order("XYZ", 100, 101, stop_above=True)]))
        self.assertEqual((self.row("XYZ")["G"], self.row("XYZ")["H"]), ("Stop above buy-stop", "Rule"))
        self.assertEqual(self.find("Trades", "XYZ"), [])

    def test_skipped_idempotent(self):
        p = plan(orders=[order("BEL", 423.65, 395.8, trig="2026-12-03", price=423.65)])
        self.sync(p)
        log, _ = self.sync(p)
        self.assertEqual(log, [])


# ---- fills and exits ---------------------------------------------------------------------------------------------
class TestFills(Base):
    def test_buy_fills_order_row(self):
        log, done = self.sync(plan(orders=[order("LT", 4259, 4098)]), [buy("2026-12-08", "LT", 4265.5, 46, 4120.0)])
        ws = self.ws("Trades")
        self.assertEqual((ws["J5"].value, ws["K5"].value, ws["L5"].value, ws["F5"].value),
                         (datetime(2026, 12, 8), 4265.5, 46, 4120.0))
        self.assertEqual(len(done), 1)

    def test_event_written_once(self):
        ev = [buy("2026-12-08", "LT", 4265.5, 46, 4120.0)]
        _, done = self.sync(plan(), ev)
        wb = js.Workbook(self.x); wb.set("Trades", "K5", 9999); wb.save()   # a correction you made by hand
        log, _ = self.sync(plan(), ev, done)
        self.assertEqual(self.ws("Trades")["K5"].value, 9999)
        self.assertFalse(any("bought" in x for x in log))

    def test_buy_without_order_row(self):
        self.sync(plan(), [buy("2026-12-08", "TCS", 3000, 10, 2900)])
        r = self.find("Trades", "TCS")
        self.assertEqual(len(r), 1)
        ws = self.ws("Trades")
        self.assertEqual((ws[f"B{r[0]}"].value, ws[f"K{r[0]}"].value, ws[f"F{r[0]}"].value), ("S44984096", 3000, 2900))

    def test_buy_clears_not_taken_note(self):
        self.sync(plan(orders=[order("M&M", 3570, 3350.3)]))
        self.sync(plan(day="2026-12-09", orders=[order("M&M", 3570, 3350.3, trig="2026-12-08", price=3575)]))
        self.sync(plan(day="2026-12-10"), [buy("2026-12-10", "M&M", 3600, 40, 3350.3)])
        r = self.find("Trades", "M&M")[0]
        self.assertIsNone(self.ws("Trades")[f"AC{r}"].value)
        self.assertEqual(self.ws("Trades")[f"K{r}"].value, 3600)

    def test_buy_not_matched_to_expired_order(self):
        self.sync(plan(orders=[order("M&M", 3570, 3350.3)]))
        self.sync(plan(day="2027-01-02"))
        self.sync(plan(day="2027-01-05"), [buy("2027-01-05", "M&M", 3600, 40, 3400)])
        rows = self.find("Trades", "M&M")
        self.assertEqual(len(rows), 2)
        self.assertIsNone(self.ws("Trades")[f"K{rows[0]}"].value)

    def test_buy_matches_latest_open_order(self):
        self.sync(plan(orders=[order("LT", 4259, 4098)]))
        self.sync(plan(day="2026-12-31", orders=[order("LT", 4400, 4200, setup="2026-12-31")]))
        self.sync(plan(day="2027-01-05"), [buy("2027-01-05", "LT", 4405, 40, 4200)])
        rows = self.find("Trades", "LT")
        ws = self.ws("Trades")
        self.assertEqual((ws[f"K{rows[0]}"].value, ws[f"K{rows[1]}"].value), (None, 4405))

    def test_full_sell(self):
        ev = [buy("2026-12-08", "LT", 4265.5, 46, 4120.0), sell("2027-01-04", "LT", 4100, 46, "stop hit")]
        self.sync(plan(), ev)
        ws = self.ws("Trades")
        self.assertEqual((ws["Q5"].value, ws["R5"].value, ws["S5"].value, ws["T5"].value),
                         (datetime(2027, 1, 4), 4100, 46, "Stop"))

    def test_partial_then_full_sell_averages(self):
        ev = [buy("2026-12-08", "LT", 4265.5, 46, 4120.0), sell("2027-01-29", "LT", 5000, 6, "trim to 20% cap")]
        _, done = self.sync(plan(), ev)
        ws = self.ws("Trades")
        self.assertIsNone(ws["Q5"].value)
        self.assertEqual((ws["R5"].value, ws["S5"].value, ws["T5"].value), (5000, 6, "Trim (position cap)"))
        ev.append(sell("2027-03-01", "LT", 5400, 40, "supertrend turned bearish"))
        self.sync(plan(), ev, done)
        ws = self.ws("Trades")
        self.assertEqual(ws["Q5"].value, datetime(2027, 3, 1))
        self.assertAlmostEqual(ws["R5"].value, (6 * 5000 + 40 * 5400) / 46, places=3)
        self.assertEqual((ws["S5"].value, ws["T5"].value), (46, "Trend exit"))

    def test_sell_without_open_trade_warns(self):
        log, done = self.sync(plan(), [sell("2027-01-04", "INFY", 1500, 10, "stop")])
        self.assertTrue(any(x.startswith("WARNING") for x in log))
        self.assertEqual(self.find("Trades", "INFY"), [])
        self.assertEqual(len(done), 1)

    def test_rebuy_after_close_is_new_row(self):
        ev = [buy("2026-12-08", "LT", 4265.5, 46, 4120.0), sell("2027-01-04", "LT", 4100, 46, "stop"),
              buy("2027-02-03", "LT", 4300, 40, 4150)]
        self.sync(plan(), ev)
        rows = self.find("Trades", "LT")
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.ws("Trades")[f"K{rows[1]}"].value, 4300)

    def test_exit_reason_mapping(self):
        f = js.exit_reason
        self.assertEqual(f("time stop"), "Time stop")
        self.assertEqual(f("Supertrend exit"), "Trend exit")
        self.assertEqual(f("stop"), "Stop")
        self.assertEqual(f("trim"), "Trim (position cap)")
        self.assertEqual(f("bonus adjust"), "Corporate action")
        self.assertEqual(f("manual"), "Manual (deviation)")
        self.assertIsNone(f(""))
        self.assertIsNone(f(None))


# ---- daily log ---------------------------------------------------------------------------------------------------
class TestDailyLog(Base):
    def test_appends_new_day(self):
        self.sync(plan(day="2026-12-07", equity=1012345.678, cash=800000, positions=1, mult=0.5, market_on=False))
        ws = self.ws("Daily Log")
        self.assertEqual([ws[f"{c}6"].value for c in "ABCDGH"],
                         [datetime(2026, 12, 7), "Below", 1012345.68, 800000, "Half", 1])
        self.assertTrue(str(ws["E6"].value).startswith("="))

    def test_not_before_or_on_last_day(self):
        log, _ = self.sync(plan(day="2026-12-04"))
        self.assertFalse(any("Daily Log" in x for x in log))
        log, _ = self.sync(plan(day="2026-12-05"))
        self.assertFalse(any("Daily Log" in x for x in log))

    def test_once_per_day(self):
        self.sync(plan(day="2026-12-07"))
        log, _ = self.sync(plan(day="2026-12-07"))
        self.assertEqual(log, [])

    def test_empty_log(self):
        make_workbook(self.x, lt_row=False)
        self.sync(plan(day="2026-12-07"))
        self.assertEqual(self.ws("Daily Log")["A5"].value, datetime(2026, 12, 7))


# ---- files, CLI, safety ------------------------------------------------------------------------------------------
class TestRun(Base):
    def setUp(self):
        super().setUp()
        self.live = self.tmp / "live"; self.live.mkdir()
        json.dump(plan(orders=[order("M&M", 3570, 3350.3)]), open(self.live / "plan.json", "w"))
        (self.live / "journal.csv").write_text(
            "date,action,symbol,price,qty,note\n2026-10-30,init,,,,\"capital 1,000,000\"\n"
            "2026-12-08,buy,LT.NS,4265.5,46,stop 4120.00; 25-day check 02 Jan 2027\n")

    def test_run_writes_state_and_backup(self):
        js.run(self.live, self.x)
        st = json.load(open(self.live / "journal_sync_state.json"))
        self.assertEqual(len(st["done"]), 1)
        self.assertEqual(len(list((self.tmp / "backups").glob("*.xlsx"))), 1)
        self.assertEqual(self.ws("Trades")["K5"].value, 4265.5)
        self.assertEqual(js.run(self.live, self.x), [])           # second run: nothing to do, no new backup
        self.assertEqual(len(list((self.tmp / "backups").glob("*.xlsx"))), 1)

    def test_dry_run_writes_nothing(self):
        b = self.x.read_bytes()
        log = js.run(self.live, self.x, dry_run=True)
        self.assertTrue(log)
        self.assertEqual(self.x.read_bytes(), b)
        self.assertFalse((self.live / "journal_sync_state.json").exists())
        self.assertFalse((self.tmp / "backups").exists())

    def test_refuses_when_excel_open(self):
        js.lock_file(self.x).write_text("x")
        b = self.x.read_bytes()
        with self.assertRaises(SystemExit) as e:
            js.run(self.live, self.x)
        self.assertIn("close it", str(e.exception))
        self.assertEqual(self.x.read_bytes(), b)

    def test_needs_plan(self):
        (self.live / "plan.json").unlink()
        with self.assertRaises(SystemExit):
            js.run(self.live, self.x)

    def test_backup_rotation(self):
        for i in range(13):
            js.backup(self.x, keep=10, now=datetime(2026, 12, 1, 10, 0, i))
        files = sorted((self.tmp / "backups").glob("*.xlsx"))
        self.assertEqual(len(files), 10)
        self.assertTrue(files[0].name.endswith("100003.xlsx"))

    def test_main_remembers_workbook(self):
        js.main(["--dir", str(self.live), "--xlsx", str(self.x)])
        self.assertEqual(json.load(open(self.live / "journal_sync.json"))["workbook"], str(self.x))
        js.main(["--dir", str(self.live), "--dry-run"])          # path now from the config

    def test_main_errors(self):
        with self.assertRaises(SystemExit):
            js.main(["--dir", str(self.live)])
        with self.assertRaises(SystemExit):
            js.main(["--dir", str(self.live), "--xlsx", str(self.tmp / "missing.xlsx")])

    def test_ignores_non_trade_events(self):
        ev = js.read_events(self.live / "journal.csv")
        self.assertEqual([e["action"] for e in ev], ["buy"])
        self.assertEqual(js.read_events(self.live / "nope.csv"), [])


class TestLivePlanFormat(unittest.TestCase):
    """live.py save_plan writes what sync() reads."""

    def test_save_plan_round_trip(self):
        import pandas as pd
        import live
        d = Path(tempfile.mkdtemp())
        try:
            orders = [{"symbol": "LT.NS", "setup_month": pd.Timestamp("2026-11-30"), "buy_stop": 4259.0, "stop": 4098.0,
                       "qty": 46, "valid_until": pd.Timestamp("2026-12-31"), "pct": 3.8, "note": ""},
                      {"symbol": "BEL.NS", "setup_month": pd.Timestamp("2026-11-30"), "buy_stop": 423.65, "stop": 395.8,
                       "qty": 0, "valid_until": pd.Timestamp("2026-12-31"), "trig_date": pd.Timestamp("2026-12-03"),
                       "trig_price": 423.65, "note": "TRIGGERED"},
                      {"symbol": "XYZ.NS", "setup_month": pd.Timestamp("2026-11-30"), "buy_stop": 100.0, "stop": 101.0,
                       "qty": 0, "valid_until": pd.Timestamp("2026-12-31"), "note": "stop above buy-stop: skip"}]
            live.save_plan(d, pd.Timestamp("2026-12-07"), pd.Timestamp("2026-12-08"), True, 1e6, 9e5, 0.5, 2, orders)
            p = json.load(open(d / "plan.json"))
            self.assertEqual((p["day"], p["mult"], p["positions"], p["max_positions"]), ("2026-12-07", 0.5, 2, 10))
            o = {x["symbol"]: x for x in p["orders"]}
            self.assertEqual((o["LT"]["trig_date"], o["LT"]["stop_above"], o["LT"]["setup_month"]), (None, False, "2026-11-30"))
            self.assertEqual((o["BEL"]["trig_date"], o["BEL"]["trig_price"]), ("2026-12-03", 423.65))
            self.assertTrue(o["XYZ"]["stop_above"])
        finally:
            shutil.rmtree(d)


@unittest.skipUnless(os.environ.get("JOURNAL_XLSX"), "set JOURNAL_XLSX to test against the real workbook")
class TestRealWorkbook(unittest.TestCase):
    """Dry run on a copy of the real journal: it must read it and produce sensible changes."""

    def test_copy_of_real_workbook(self):
        d = Path(tempfile.mkdtemp())
        try:
            x = d / "j.xlsx"
            shutil.copy(os.environ["JOURNAL_XLSX"], x)
            wb = js.Workbook(x)
            for s in ("Trades", "Skipped", "Daily Log"):
                self.assertIn(s, wb.sheet_part)
            self.assertEqual(wb.get("Trades", "C4"), "Symbol")
            log = js.sync(wb, plan(day="2026-12-07", orders=[order("LT", 4259, 4098), order("ZZTEST", 10, 9)]), [], set())
            self.assertTrue(any("ZZTEST" in x for x in log))
            self.assertFalse(any("new order LT" in x for x in log))
            wb.save()
            ws = openpyxl.load_workbook(x)["Trades"]
            r = [r for r in range(5, 305) if ws[f"C{r}"].value == "ZZTEST"]
            self.assertEqual(len(r), 1)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
