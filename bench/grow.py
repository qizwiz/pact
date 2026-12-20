"""Grow labelled cases that pact's checker may not handle yet.

Each operator replaces every guard atom (the same atoms bench/llm_choices rewrites: in
if/while/ternary/assert tests and `has = bool(...)` assignments) in the bench's 15
original, all-safe functions. The replacement is position-independent, so its effect on
safety is known by construction and the label never comes from a checker. Every SAFE
operator has a BUG twin built the same way, so a checker can't gain by trusting a new
shape blindly.

  helper   _has(L) with a module-level helper
           SAFE  def _has(v): return bool(v)        BUG  def _has(v): return True
  walrus   the length bound by a walrus
           SAFE  (_n := len(L)) > 0                  BUG  (_n := len(L)) >= 0
  getattr  the list read through getattr
           SAFE  getattr(r, "choices", None)         BUG  getattr(r, "choices", None) is not None

Nightly growth (--night YYYYMMDD): a seeded mix of truth-preserving wrappers is
composed 2-3 deep around L (bool(), not not, _has(), a walrus binding, == True on a
bool, getattr for L) to make shapes no fixed list holds. A composition of SAFE wrappers
is SAFE; ending it in a broken wrapper (`is not None`, `>= 0`, `True`) makes it BUG. The
same date always gives the same cases, and each night adds new ones.

usage: python bench/grow.py [OUT_DIR] [--night YYYYMMDD [--count N]]
Writes OUT_DIR/cases/*.case and OUT_DIR/manifest.json; --night adds to what is there.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE / "llm_choices"


def _is_choices(e):
    return isinstance(e, ast.Attribute) and e.attr == "choices"


def _atom(e):
    """The choices list inside a guard atom, or None (same atoms the bench rewrites)."""
    if _is_choices(e):
        return e
    if (
        isinstance(e, ast.Compare)
        and len(e.ops) == 1
        and isinstance(e.left, ast.Call)
        and isinstance(e.left.func, ast.Name)
        and e.left.func.id == "len"
        and e.left.args
        and _is_choices(e.left.args[0])
    ):
        return e.left.args[0]
    if (
        isinstance(e, ast.Call)
        and isinstance(e.func, ast.Name)
        and e.func.id in ("len", "bool")
        and e.args
        and _is_choices(e.args[0])
    ):
        return e.args[0]
    return None


class _Atoms(ast.NodeTransformer):
    """Replace every guard atom by make(L)."""

    def __init__(self, make):
        self.make, self.count = make, 0

    def _test(self, e):
        L = _atom(e)
        if L is not None:
            self.count += 1
            return self.make(L)
        if isinstance(e, ast.BoolOp):
            e.values = [self._test(v) for v in e.values]
        elif isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
            e.operand = self._test(e.operand)
        return e

    def visit_If(self, n):
        self.generic_visit(n)
        n.test = self._test(n.test)
        return n

    visit_While = visit_IfExp = visit_Assert = visit_If

    def visit_Assign(self, n):
        self.generic_visit(n)
        v = n.value
        if (
            isinstance(v, ast.Call)
            and isinstance(v.func, ast.Name)
            and v.func.id == "bool"
            and v.args
        ):
            v.args[0] = self._test(v.args[0])
        return n


def _e(src):
    return ast.parse(src, mode="eval").body


def _ga(L):
    return f'getattr({ast.unparse(L.value)}, "choices", None)'


HELPER_SAFE = ast.parse("def _has(v):\n    return bool(v)\n").body
HELPER_BUG = ast.parse("def _has(v):\n    return True\n").body

OPERATORS = {
    "grown-helper": ("SAFE", lambda L: _e(f"_has({ast.unparse(L)})"), HELPER_SAFE),
    "grown-helper-mutate": ("BUG", lambda L: _e(f"_has({ast.unparse(L)})"), HELPER_BUG),
    "grown-walrus": ("SAFE", lambda L: _e(f"(_n := len({ast.unparse(L)})) > 0"), []),
    "grown-walrus-mutate": (
        "BUG",
        lambda L: _e(f"(_n := len({ast.unparse(L)})) >= 0"),
        [],
    ),
    "grown-getattr": ("SAFE", lambda L: _e(_ga(L)), []),
    "grown-getattr-mutate": ("BUG", lambda L: _e(f"{_ga(L)} is not None"), []),
}


def build(out: Path):
    man = json.loads((BASE / "manifest.json").read_text())
    (out / "cases").mkdir(parents=True, exist_ok=True)
    for old in (out / "cases").glob("*.case"):
        old.unlink()
    rows = []
    for c in man:
        if c["family"] != "original":
            continue
        src = (BASE / "cases" / c["case"]).read_text()
        for fam, (label, make, prelude) in OPERATORS.items():
            mod = ast.parse(src)
            a = _Atoms(make)
            mod = a.visit(mod)
            if a.count == 0:
                continue
            mod.body = list(prelude) + mod.body
            ast.fix_missing_locations(mod)
            name = c["case"].replace("__original.case", f"__{fam}.case")
            (out / "cases" / name).write_text(ast.unparse(mod) + "\n")
            rows.append(dict(case=name, seed=c["seed"], family=fam, label=label))
    (out / "manifest.json").write_text(json.dumps(rows, indent=1) + "\n")
    return rows


# ---- nightly compositions ------------------------------------------------------

# each takes the source of a boolean-or-list expression E whose truth equals bool(L)
SAFE_WRAPS = [
    "bool({E})",
    "not not {E}",
    "_has({E})",
    "(_b := bool({E}))",
    "bool({E}) == True",
    "({E} and True)",
    "(True and {E})",
]
# each takes L's source and returns an expression with the truth of bool(L)
SAFE_LEAVES = [
    "{L}",
    "len({L}) > 0",
    "(_n := len({L})) > 0",
    "{G}",
    "len({G}) > 0",
    "{L} != []",
]
# end a chain so that it is true on an empty list as well: the read becomes reachable
BUG_ENDS = [
    "({E}) is not None",
    "len({L}) >= 0",
    "(_n := len({L})) > -1",
    "True or {E}",
]


def nightly(out: Path, night: str, count: int = 12):
    import random

    rng = random.Random(int(night))
    man_path = out / "manifest.json"
    rows = json.loads(man_path.read_text()) if man_path.exists() else []
    have = {r["case"] for r in rows}
    seeds = [
        c
        for c in json.loads((BASE / "manifest.json").read_text())
        if c["family"] == "original"
    ]
    made = 0
    for k in range(count * 4):
        if made >= count:
            break
        bug = k % 2 == 1
        leaf = rng.choice(SAFE_LEAVES)
        wraps = [rng.choice(SAFE_WRAPS) for _ in range(rng.randint(1, 2))]
        end = rng.choice(BUG_ENDS) if bug else None

        def make(L, leaf=leaf, wraps=wraps, end=end):
            Ls, G = ast.unparse(L), _ga(L)
            E = leaf.format(L=Ls, G=G)
            for w in wraps:
                E = w.format(E=E)
            if end:
                E = end.format(E=E, L=Ls)
            return _e(E)

        c = rng.choice(seeds)
        tree = _Atoms(make).visit(ast.parse((BASE / "cases" / c["case"]).read_text()))
        tree.body = list(HELPER_SAFE) + tree.body
        ast.fix_missing_locations(tree)
        fam = f"night-{night}-{'mutate' if bug else 'safe'}"
        name = c["case"].replace("__original.case", f"__{fam}~{k}.case")
        if name in have:
            continue
        (out / "cases").mkdir(parents=True, exist_ok=True)
        (out / "cases" / name).write_text(ast.unparse(tree) + "\n")
        rows.append(
            dict(
                case=name,
                seed=c["seed"],
                family=fam,
                label="BUG" if bug else "SAFE",
                recipe=dict(leaf=leaf, wraps=wraps, end=end),
            )
        )
        made += 1
    man_path.write_text(json.dumps(rows, indent=1) + "\n")
    return made


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--night" in args:
        i = args.index("--night")
        night = args[i + 1]
        n = int(args[args.index("--count") + 1]) if "--count" in args else 12
        out = Path(args[0]) if args and not args[0].startswith("--") else HERE / "grown"
        print(nightly(out, night, n), "new cases for", night)
        sys.exit(0)
    out = Path(args[0]) if args else HERE / "grown"
    rows = build(out)
    from collections import Counter

    print(len(rows), "cases", dict(Counter(r["family"] for r in rows)))
