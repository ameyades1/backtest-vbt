"""Release and research stay apart.  Run:  .venv/bin/python -m unittest release/s44984096/tests/test_isolation.py

1. Release code imports nothing from research/ (no research path on sys.path, no research modules).
2. No research script writes into release/, live/ or the release price cache (data/ohlcv_release.parquet).
   Research may import the release modules to test ideas on the release engine; that is reading, not writing.
3. The release price cache is only written by release/s44984096/data.py.
4. The command reference PDF is newer than every script it documents.
"""
import ast, re, unittest
from pathlib import Path

REL = Path(__file__).resolve().parents[1]
ROOT = REL.parents[1]
RESEARCH = ROOT / "research"
RESEARCH_MODULES = {"lib", "run_strategy", "run", "report", "compare", "download", "site", "md_to_pdf", "studies"}
WRITES = re.compile(r"\.to_(csv|parquet|excel|json|pickle)\(|\.write_(text|bytes)\(|open\([^)]*['\"][wa]b?['\"]|"
                    r"\.savefig\(|\.save\(|shutil\.(copy\w*|move|rmtree)\(|\.unlink\(|\.rename\(|\.replace\(\s*[A-Za-z_]|"
                    r"os\.remove\(|\.mkdir\(|SimpleDocTemplate\(")
PROTECTED = re.compile(r"release|\bREL\b|[\"']live[\"']|live/|ohlcv_release")


def py_files(d):
    return [p for p in d.rglob("*.py") if "__pycache__" not in p.parts]


def statements(src):
    """Source of each top-level-or-nested simple statement, so a write split over lines is seen whole."""
    tree = ast.parse(src)
    out = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Expr, ast.Assign, ast.AugAssign, ast.With, ast.Return)):
            seg = ast.get_source_segment(src, n) or ""
            if isinstance(n, ast.With):
                seg = seg.split(":", 1)[0]
            out.append((n.lineno, seg))
    return out


class TestIsolation(unittest.TestCase):
    def test_release_imports_no_research(self):
        bad = []
        for p in py_files(REL):
            if p.name == "test_isolation.py":
                continue
            tree = ast.parse(p.read_text())
            for n in ast.walk(tree):
                names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                    [n.module or ""] if isinstance(n, ast.ImportFrom) else []
                bad += [f"{p.relative_to(ROOT)}:{n.lineno} imports {m}" for m in names
                        if m.split(".")[0] in RESEARCH_MODULES]
            for i, line in enumerate(p.read_text().splitlines(), 1):
                if "sys.path" in line and "research" in line:
                    bad.append(f"{p.relative_to(ROOT)}:{i} puts research on sys.path")
        self.assertEqual(bad, [])

    def test_research_writes_nothing_in_release(self):
        bad = []
        for p in py_files(RESEARCH):
            src = p.read_text()
            for ln, seg in statements(src):
                if WRITES.search(seg) and PROTECTED.search(seg):
                    bad.append(f"{p.relative_to(ROOT)}:{ln}: {seg.splitlines()[0][:100]}")
            if "ohlcv_release" in src:
                bad.append(f"{p.relative_to(ROOT)}: mentions the release price cache")
        self.assertEqual(bad, [], "research must not write into release/, live/ or the release cache")

    def test_release_cache_written_only_by_release_data(self):
        import data
        self.assertEqual(data.CACHE.name, "ohlcv_release.parquet")
        writers = [p for p in py_files(ROOT / "research") + py_files(REL)
                   if "ohlcv_release" in p.read_text() and "tests" not in p.relative_to(ROOT).parts]
        self.assertEqual([p.relative_to(ROOT) for p in writers], [Path("release/s44984096/data.py")])

    def test_checker_catches_a_violation(self):
        """The research scan really flags writes to protected places (and not plain reads)."""
        flagged = lambda s: any(WRITES.search(seg) and PROTECTED.search(seg) for _, seg in statements(s))
        self.assertTrue(flagged('df.to_csv(ROOT / "release" / "x.csv")'))
        self.assertTrue(flagged('df.to_csv(\n    REL / "out" / "x.csv",\n    index=False)'))
        self.assertTrue(flagged('with open(ROOT / "live" / "state.json", "w") as f:\n    pass'))
        self.assertTrue(flagged('shutil.copy(a, ROOT / "release")'))
        self.assertFalse(flagged('rules = load(REL / "rules.py")'))
        self.assertFalse(flagged('df.to_csv(ROOT / "reports" / "x.csv")'))

    def test_command_reference_up_to_date(self):
        import commands
        pdf = commands.OUT
        self.assertTrue(pdf.exists(), "run release/s44984096/commands.py")
        stale = [s for s in commands.SCRIPTS if (REL / s).stat().st_mtime > pdf.stat().st_mtime]
        self.assertEqual(stale, [], "scripts changed after the command reference: rebuild it with commands.py")


if __name__ == "__main__":
    unittest.main()
