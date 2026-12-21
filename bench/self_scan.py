"""pact on pact: group its findings on its own code by template, and say what each
group does with the value the check worries about.

usage: python bench/self_scan.py OUT_DIR [ROOT]     (ROOT defaults to this repo)

1. Run every pact check on ROOT (`python -m pact --json`).
2. For each finding, take the statement it points at and anti-unify the statements
   of one check (Plotkin's least general generalization over the AST, as Getafix
   does): findings whose statements share the most specific template form a group.
   Keyword names and constants stay in the template, so `check=False` and
   `check=check` land in different groups.
3. Data flow, per finding: is the value the statement produces read later in the
   same function (`.returncode`, `.stdout`, the parsed result...)? A group where the
   result is always read is a likely false alarm for a "not checked" kind of check;
   one where it is never read is a likely real finding.

Shape and data flow only. Whether a group is a bug is settled per group by a test
(the finding reproduces, or the code handles it), never by this script.
Writes OUT_DIR/groups.json and OUT_DIR/report.md.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKIP = {"ctx", "lineno", "col_offset", "end_lineno", "end_col_offset", "type_comment"}


# ---------- anti-unification ----------
def to_tree(node):
    if isinstance(node, list):
        return ("list", tuple(to_tree(n) for n in node))
    if not isinstance(node, ast.AST):
        return ("lit:" + repr(node), ())
    if isinstance(node, ast.keyword) and isinstance(
        node.value, (ast.Constant, ast.Name)
    ):
        # a flag like check=False is one unit: it differs from check=<variable>
        return (f"keyword|{node.arg}={ast.unparse(node.value)}", ())
    label, kids = [type(node).__name__], []
    for f, v in ast.iter_fields(node):
        if f in SKIP:
            continue
        if isinstance(v, (ast.AST, list)):
            kids.append(to_tree(v))
        else:
            label.append(f"{f}={v!r}")
    return ("|".join(label), tuple(kids))


def lgg(trees, holes=None):
    """n-ary least general generalization; ('?', k) marks hole k."""
    holes = {} if holes is None else holes
    first = trees[0]
    if all(
        t[0] != "?" and t[0] == first[0] and len(t[1]) == len(first[1]) for t in trees
    ):
        return (
            first[0],
            tuple(lgg([t[1][i] for t in trees], holes) for i in range(len(first[1]))),
        )
    key = tuple(trees)
    holes.setdefault(key, len(holes) + 1)
    return ("?", holes[key])


def size(p):
    return 0 if p[0] == "?" else 1 + sum(size(c) for c in p[1])


def render(p) -> str:
    """A compact text form of a template (holes as ?k)."""
    if p[0] == "?":
        return f"?{p[1]}"
    head = p[0].split("|")
    kids = " ".join(render(k) for k in p[1])
    return f"({' '.join(head)}{' ' + kids if kids else ''})"


def cluster(items, min_share=0.6):
    """Greedy agglomerative clustering: merge the pair whose template keeps the most
    structure, while it keeps at least min_share of the smaller member's size."""
    groups = [([i], t) for i, t in items]
    while len(groups) > 1:
        best = None
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                p = lgg([groups[a][1], groups[b][1]])
                keep = size(p) / max(1, min(size(groups[a][1]), size(groups[b][1])))
                if keep >= min_share and (best is None or keep > best[0]):
                    best = (keep, a, b, p)
        if best is None:
            break
        _, a, b, p = best
        merged = (groups[a][0] + groups[b][0], p)
        groups = [g for k, g in enumerate(groups) if k not in (a, b)] + [merged]
    return groups


# ---------- finding -> statement, and its data flow ----------
def statement_at(tree, line):
    best = None
    for n in ast.walk(tree):
        if isinstance(n, ast.stmt) and n.lineno <= line <= (n.end_lineno or n.lineno):
            if best is None or (n.end_lineno - n.lineno) < (
                best.end_lineno - best.lineno
            ):
                best = n
    return best


def enclosing_function(tree, node):
    for f in ast.walk(tree):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and node in ast.walk(
            f
        ):
            inner = [
                g
                for g in ast.walk(f)
                if g is not f
                and isinstance(g, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node in ast.walk(g)
            ]
            if not inner:
                return f
    return tree


def result_use(tree, stmt) -> str:
    """'read' if the value the statement makes is read later, 'dropped' if it is
    bound or returned nowhere, 'returned' if it leaves the function."""
    if isinstance(stmt, ast.Return):
        return "returned"
    names = set()
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        for t in targets:
            names |= {n.id for n in ast.walk(t) if isinstance(n, ast.Name)}
    elif isinstance(stmt, ast.With):
        for it in stmt.items:
            if it.optional_vars is not None:
                names |= {
                    n.id for n in ast.walk(it.optional_vars) if isinstance(n, ast.Name)
                }
    if not names:
        return "dropped" if isinstance(stmt, ast.Expr) else "inline"
    fn = enclosing_function(tree, stmt)
    end = stmt.end_lineno or stmt.lineno
    for n in ast.walk(fn):
        if (
            isinstance(n, ast.Name)
            and n.id in names
            and isinstance(n.ctx, ast.Load)
            and getattr(n, "lineno", 0) > end
        ):
            return "read"
    return "dropped"


def run_pact(root: Path) -> list[dict]:
    out = subprocess.run(
        [sys.executable, "-m", root.name, "--json", root.name],
        cwd=root.parent,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if out.returncode not in (0, 1) or not out.stdout.strip():
        raise SystemExit(f"pact failed: {out.stderr[-500:]}")
    return json.loads(out.stdout)


def main(argv=None):
    a = argv or sys.argv[1:]
    out = Path(a[0])
    root = Path(a[1]).resolve() if len(a) > 1 else REPO
    findings = run_pact(root)
    by_check = defaultdict(list)
    for i, f in enumerate(findings):
        path = Path(f["file"])
        try:
            tree = ast.parse(path.read_text())
        except (SyntaxError, OSError):
            continue
        st = statement_at(tree, int(f["line"]))
        if st is None:
            continue
        f["use"] = result_use(tree, st)
        f["where"] = f"{path.relative_to(root)}:{f['line']}"
        by_check[f.get("context", "?")].append((i, to_tree(st), f))
    groups, lines = [], ["# pact on pact", ""]
    lines.append(f"{len(findings)} findings from {len(by_check)} checks.")
    for check, items in sorted(by_check.items()):
        fs = {i: f for i, _, f in items}
        lines += ["", f"## {check} ({len(items)})", ""]
        for members, pat in sorted(
            cluster([(i, t) for i, t, _ in items]), key=lambda g: -len(g[0])
        ):
            uses = sorted({fs[i]["use"] for i in members})
            g = dict(
                check=check,
                template=render(pat),
                size=size(pat),
                where=[fs[i]["where"] for i in members],
                use=uses,
            )
            groups.append(g)
            lines.append(
                f"- {len(members)} finding(s), result {'/'.join(uses)}: "
                + ", ".join(g["where"][:6])
                + (" ..." if len(members) > 6 else "")
            )
    out.mkdir(parents=True, exist_ok=True)
    (out / "groups.json").write_text(json.dumps(groups, indent=1) + "\n")
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
