"""Command reference for the S44984096 release (PDF): every script you run, every switch, and the routine.

    python release/s44984096/commands.py        # -> release/s44984096/S44984096_commands.pdf

The appendix is each script's own --help, captured when the PDF is built, so it cannot fall behind the code.
Rebuild after changing any switch (tests/run_tests.py checks that the PDF is newer than the scripts).
"""
import os, subprocess, sys
from datetime import date
from pathlib import Path

import matplotlib
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, Preformatted, PageBreak

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / "S44984096_commands.pdf"
PY = ".venv/bin/python"                          # as typed from the repo root
R = "release/s44984096"

# scripts in the reference, with the --help calls captured for the appendix
SCRIPTS = ["live.py", "journal_sync.py", "backtest.py", "guide.py", "commands.py", "tests/run_tests.py",
           "tests/chartink_parity.py", "scheduled_report.sh", "tests/replay.py", "tests/mutate.py", "data_checks.py"]
HELP_CALLS = [["live.py", "-h"], ["live.py", "init", "-h"], ["live.py", "report", "-h"], ["live.py", "buy", "-h"],
              ["live.py", "sell", "-h"], ["live.py", "cash", "-h"], ["journal_sync.py", "-h"], ["backtest.py", "-h"],
              ["guide.py", "-h"], ["tests/chartink_parity.py", "-h"],
              ["tests/replay.py", "-h"], ["tests/mutate.py", "-h"]]

_F = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
for _n, _f in [("DV", "DejaVuSans.ttf"), ("DV-B", "DejaVuSans-Bold.ttf"), ("DVM", "DejaVuSansMono.ttf")]:
    pdfmetrics.registerFont(TTFont(_n, os.path.join(_F, _f)))
INK, GREY, AMBER = colors.HexColor("#1f2933"), colors.HexColor("#616e7c"), colors.HexColor("#b7791f")
_ss = getSampleStyleSheet()
H1 = ParagraphStyle("h1", _ss["Title"], fontName="DV-B", fontSize=19, textColor=INK, alignment=0, spaceAfter=3)
H2 = ParagraphStyle("h2", _ss["Heading2"], fontName="DV-B", fontSize=12.5, textColor=INK, spaceBefore=9, spaceAfter=4)
P = ParagraphStyle("p", _ss["Normal"], fontName="DV", fontSize=9, leading=12.5, spaceAfter=3)
SUB = ParagraphStyle("sub", P, textColor=GREY)
CELL = ParagraphStyle("cell", P, fontSize=8, leading=10.5, spaceAfter=0)
HEAD = ParagraphStyle("head", CELL, fontName="DV-B")
MONO = ParagraphStyle("mono", P, fontName="DVM", fontSize=7, leading=8.6)


def c(s):
    """Inline code."""
    return f"<font face='DVM' size='7.6'>{s}</font>"


def table(rows, widths):
    data = [[Paragraph(x, HEAD) for x in rows[0]]] + [[Paragraph(x, CELL) for x in r] for r in rows[1:]]
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
                           ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#cbd2d9")),
                           ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return t


def capture_help(call):
    r = subprocess.run([sys.executable, str(HERE / call[0]), *call[1:]], capture_output=True, text=True, cwd=ROOT,
                       timeout=120)
    if r.returncode != 0:
        raise SystemExit(f"{' '.join(call)} failed:\n{r.stderr}")
    return r.stdout.replace(str(ROOT) + "/", "").rstrip()


def build(out=OUT):
    s = [Paragraph("S44984096 command reference", H1),
         Paragraph(f"Every script you run for the strategy, every switch, and when to run it. All of them live in "
                   f"{c(R)} and use only release code; research scripts never write here. Run from the repo root "
                   f"with the project's Python ({c(PY)}; or {c('source .venv/bin/activate')} first and type "
                   f"{c('python')}). Built {date.today():%d %b %Y} by {c(R + '/commands.py')}.", SUB)]

    s += [Paragraph("1. The routine", H2), table([
        ["When", "Do", "Command"],
        ["Every trading day after the close", "Nothing by hand if the scheduled task ran (weekdays 18:30): prices "
         "refreshed, report, PDF, dashboard and journal updated. Read the PDF or dashboard; place, cancel or move "
         "orders and GTT stops as it says.", c(f"{PY} {R}/live.py report --refresh") + "<br/>" +
         c(f"{PY} {R}/journal_sync.py")],
        ["After a buy fills", "Record it the same evening: the stop is set to the low of the last completed week. "
         "Place the GTT stop for the next session.", c(f"{PY} {R}/live.py buy LT 4265.5 46")],
        ["After a sale", "Record it with the reason (time stop, stop, supertrend, trim). --qty for a part sale.",
         c(f"{PY} {R}/live.py sell LT 4100 --why \"stop\"")],
        ["Month end (last trading day)", "The report lists the new setups and their buy-stops, and any 20% trims. "
         "Cancel last month's unfilled buy-stops.", c(f"{PY} {R}/live.py report --refresh")],
        ["Once a month", "Match the cash to your broker's ledger (charges, DP fees, liquid-fund income).",
         c(f"{PY} {R}/live.py cash 1003250")],
        ["Once a month, and after a data refresh or code change", "Release tests; Chartink parity (needs internet).",
         c(f"{PY} {R}/tests/run_tests.py") + "<br/>" + c(f"{PY} {R}/tests/chartink_parity.py")],
    ], [33, 77, 70])]

    s += [Paragraph("2. live.py: the daily tool", H2),
          Paragraph("Applies the rules in rules.py to the latest data and keeps the account in live/ (state.json, "
                    "positions.csv, orders.csv, journal.csv, equity_log.csv, plan.json, reports/, dashboard.html). "
                    "No broker connection: you place orders and record fills.", P), table([
        ["Command", "Switches", "What it does"],
        [c("init --capital N"), c("--capital") + " starting cash (required)<br/>" + c("--date") + " start date "
         "(default today)<br/>" + c("--force") + " start over: wipes the account in --dir", "Creates the account."],
        [c("report"), c("--refresh") + " download today's prices first (Yahoo)<br/>" + c("--date YYYY-MM-DD") +
         " report as of that day (re-run a past day)",
         "Tomorrow's to-do list: market filter, equity and drawdown mode, exits (stop, time stop, Supertrend on "
         "Fridays, 20% trims at month end), new setups at month end, buy-stops with shares sized on today's "
         "equity. Writes the PDF, the dashboard and plan.json."],
        [c("buy SYMBOL PRICE QTY"), c("--date") + " fill day (default today)",
         "Records a fill; the stop is the low of the last completed week. Refuses if that stop is not below the "
         "price."],
        [c("sell SYMBOL PRICE"), c("--qty N") + " part sale (default all)<br/>" + c("--why TEXT") + " reason, also "
         "used for the journal's exit reason<br/>" + c("--date"), "Records a sale, its R multiple and net rupees."],
        [c("cash AMOUNT"), "", "Sets the cash to your broker's figure."],
        ["all commands", c("--dir PATH") + " account folder (default live/ at the repo root); put it before the "
         "command: " + c("live.py --dir paper report"), "Lets you keep a paper account next to the real one."],
    ], [42, 70, 68])]

    s += [Paragraph("3. journal_sync.py: the trading journal workbook", H2),
          Paragraph("Fills Trading Journal.xlsx from plan.json and journal.csv: new orders and their weekly stops, "
                    "fills, exits (part sales averaged), Skipped rows for triggered buy-stops with no buy (no free "
                    "slot / drawdown pause / not enough cash / missed it) and for stops above the buy-stop, and one "
                    "Daily Log row per report day. Never overwrites what you typed; never writes twice; backs the "
                    "workbook up to backups/ next to it (last 10). Refuses while Excel has the file open.", P), table([
        ["Switch", "What it does"],
        [c("--xlsx PATH"), "The workbook. Needed once; remembered in live/journal_sync.json."],
        [c("--dry-run"), "Prints the changes and writes nothing."],
        [c("--dir PATH"), "Account folder, as for live.py."],
    ], [42, 138])]

    s += [Paragraph("4. scheduled_report.sh: the evening run", H2),
          Paragraph(f"Run by the Windows scheduled task \"S44984096 report\" (weekdays 18:30 IST, through WSL). It runs "
                    f"{c('live.py report --refresh')}, then {c('journal_sync.py')}, and appends everything to "
                    f"{c('live/scheduled.log')}. Check the end of the log if the PDF looks stale: "
                    f"{c('tail -40 live/scheduled.log')}. It takes no switches (tests use the environment overrides "
                    f"LIVE_DIR, PY, REFRESH=0 and REPORT_ARGS). If the report starts with DATA PROBLEM, do not act on "
                    f"it: refresh again, and journal_sync.py leaves the journal alone that day. On NSE holidays the report repeats the "
                    f"last trading day, which is harmless. If Excel had the journal open, the log says so: run "
                    f"journal_sync.py by hand later.", P)]

    s += [Paragraph("5. Occasional scripts", H2), table([
        ["Script", "Switches", "When"],
        [c("backtest.py"), c("--capital N") + " (default 1,00,000)", "To see the backtest on the latest data: "
         "out/trades.csv, out/equity.csv and a summary."],
        [c("tests/run_tests.py"), "", "Golden trades plus the whole fast pytest suite. After a data refresh or any code change."],
        [c("-m pytest"), c("-m slow") + " real-data tests (~8 min); " + c("--cov=release/s44984096") + " coverage; "
         + c("GOLDEN_UPDATE=1") + " refreeze golden reports", "Fast tests run before every commit (pre-commit hook). "
         "Slow ones monthly and after a split/bonus."],
        [c("tests/replay.py START END"), c("--mode user|exact") + ", " + c("--capital N"), "Acts on every live.py "
         "report day by day and compares the trades with the backtest. After changing live.py."],
        [c("tests/mutate.py MODULE"), c("--max N") + " random sample", "Mutation testing: every surviving mutant is a "
         "rule change no test notices. After changing rules.py."],
        [c("tests/test_journal_sync.py"), "Run with " + c("-m unittest") + "; set " + c("JOURNAL_XLSX=PATH") +
         " to also dry-run on a copy of your workbook", "After changing journal_sync.py or the workbook layout."],
        [c("tests/chartink_parity.py"), c("--fridays") + " also every Friday (noisy)", "Monthly: Chartink scan "
         "vs rules.py. Needs internet."],
        [c("guide.py"), c("--rerun") + " run the backtest first", "Rebuild S44984096_guide.pdf after a rule change."],
        [c("commands.py"), "", "Rebuild this PDF after changing any switch."],
    ], [45, 60, 75])]

    s += [Paragraph("6. Keeping release and research apart", H2),
          Paragraph("Everything you trade with is in " + c(R) + " and imports nothing from research/. Research may "
                    "read the release modules to test ideas on the release engine, but must not write into "
                    "release/ or live/: tests/test_isolation.py checks this on every run of the release tests. A "
                    "rule change reaches release only by the route in the README: tested in research, changed in "
                    "rules.py, golden trades refrozen with the reason, guides rebuilt.", P)]

    s += [PageBreak(), Paragraph("Appendix: each script's own --help", H2),
          Paragraph("Captured from the scripts when this PDF was built.", SUB)]
    for call in HELP_CALLS:
        s += [Paragraph(c(f"{PY} {R}/" + " ".join(call)), HEAD), Spacer(1, 2),
              Preformatted(capture_help(call), MONO), Spacer(1, 6)]

    SimpleDocTemplate(str(out), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                      bottomMargin=14 * mm, title="S44984096 command reference").build(s)
    return out


if __name__ == "__main__":
    import argparse
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    print("PDF:", build())
