"""Mutation testing: change one operator in a release module at a time and check the fast tests fail.
A surviving mutant is a rule change no test notices.

    python release/s44984096/tests/mutate.py rules.py              # every mutant
    python release/s44984096/tests/mutate.py rules.py --max 40     # a sample
Mutations: < <= > >= == != swapped with their neighbour, + <-> -, * <-> /, and/or, numeric constant +1.
The module is restored after each run (and on Ctrl-C).
"""
import argparse, ast, random, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REL = HERE.parent
SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult, ast.And: ast.Or, ast.Or: ast.And}
TESTS = ["test_mutants.py", "test_rules.py", "test_properties.py", "test_backtest.py", "test_indicators.py", "test_live.py"]


def sites(tree):
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            out += [(node, "ops", i) for i, op in enumerate(node.ops) if type(op) in SWAP]
        elif isinstance(node, (ast.BinOp, ast.BoolOp)) and type(node.op) in SWAP:
            out.append((node, "op", None))
        elif isinstance(node, ast.Constant) and type(node.value) in (int, float) and not isinstance(node.value, bool):
            out.append((node, "const", None))
    return out


def in_docstring_or_print(tree):
    skip = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("print",):
            skip |= {id(x) for x in ast.walk(n)}
        if isinstance(n, ast.JoinedStr):
            skip |= {id(x) for x in ast.walk(n)}
    return skip


def apply(node, kind, i):
    if kind == "ops":
        old = node.ops[i]; node.ops[i] = SWAP[type(old)](); return lambda: node.ops.__setitem__(i, old), f"{type(old).__name__} -> {type(node.ops[i]).__name__}"
    if kind == "op":
        old = node.op; node.op = SWAP[type(old)](); return lambda: setattr(node, "op", old), f"{type(old).__name__} -> {type(node.op).__name__}"
    old = node.value; node.value = old + 1; return lambda: setattr(node, "value", old), f"{old!r} -> {old + 1!r}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("module", nargs="?", default="rules.py")
    ap.add_argument("--max", type=int, help="random sample of this many mutants")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--lines", help="only these lines, e.g. 15,21,101")
    a = ap.parse_args()
    f = REL / a.module
    src = f.read_text()
    tree = ast.parse(src)
    skip = in_docstring_or_print(tree)
    todo = [s for s in sites(tree) if id(s[0]) not in skip]
    if a.lines:
        keep = {int(x) for x in a.lines.split(",")}
        todo = [s for s in todo if s[0].lineno in keep]
    if a.max and len(todo) > a.max:
        todo = random.Random(a.seed).sample(todo, a.max)
    backup = f.with_suffix(".py.orig")
    shutil.copy(f, backup)
    killed, survived = 0, []
    t0 = time.time()
    try:
        for n, (node, kind, i) in enumerate(todo, 1):
            undo, what = apply(node, kind, i)
            line = node.lineno
            try:
                f.write_text(ast.unparse(tree))
            finally:
                undo()
            r = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "-m", "not slow",
                                *[str(HERE / t) for t in TESTS]], capture_output=True, text=True, cwd=REL, timeout=600)
            if r.returncode == 0:
                survived.append((line, what, src.splitlines()[line - 1].strip()))
                print(f"[{n}/{len(todo)}] SURVIVED line {line}: {what}   | {src.splitlines()[line - 1].strip()[:90]}", flush=True)
            else:
                killed += 1
                print(f"[{n}/{len(todo)}] killed   line {line}: {what}", flush=True)
    finally:
        shutil.copy(backup, f)
        backup.unlink()
    total = killed + len(survived)
    print(f"\n{a.module}: {killed}/{total} mutants killed ({killed / max(total, 1) * 100:.0f}%), {time.time() - t0:.0f}s")
    for line, what, code in survived:
        print(f"  survived line {line}: {what:20s} {code[:100]}")
    sys.exit(0 if not survived else 1)


if __name__ == "__main__":
    main()
