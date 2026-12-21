"""Real-code cases for the nightly job: one unseen open-source repo a night.

usage:
  python bench/wild_scan.py next                       print tonight's repo (owner/name)
  python bench/wild_scan.py extract OWNER/NAME CLONE OUT
        check the licence, then write every function that reads `.choices[0]` to
        OUT/cases/*.case and OUT/sites.json (repo, commit, path, licence). No labels.
  python bench/wild_scan.py merge OUT
        read OUT/triage_a.tsv and OUT/triage_b.tsv (case<TAB>SAFE|BUG<TAB>reason), two
        reads made without seeing each other or pact's verdict; keep only cases both
        label the same, write OUT/manifest.json, drop the rest (OUT/disagreed.tsv).
  python bench/wild_scan.py add OUT BENCH
        add OUT's agreed cases to BENCH (bench/wild), mark the repo done, rewrite
        BENCH/NOTICE.md. Cases already in BENCH are left as they are.

The label rule is in bench/wild/LABELING.md. Labels never come from pact: a case only
teaches pact something if someone other than pact decided it. Only repos whose licence
is MIT, Apache-2.0 or BSD are used, and each case keeps its source and licence.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
WILD = HERE / "wild"
MAX_SITES = 30
LICENSE_FILES = ("LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE", "COPYING")
SKIP_PARTS = {"test", "tests", "testing", "node_modules", ".git", "site-packages"}


def licence(clone: Path) -> str | None:
    """MIT, Apache-2.0 or BSD from the repo's own licence file, else None."""
    for name in LICENSE_FILES:
        f = clone / name
        if not f.is_file():
            continue
        text = " ".join(f.read_text(errors="replace").split())
        if re.search(r"portions of this software|commercial license", text, re.I):
            return None
        if "Permission is hereby granted, free of charge" in text:
            return "MIT"
        if "Apache License" in text and "Version 2.0" in text:
            return "Apache-2.0"
        if "Redistribution and use in source and binary forms" in text:
            return "BSD"
        return None
    return None


def reads_choices0(node: ast.AST) -> bool:
    for n in ast.walk(node):
        if (
            isinstance(n, ast.Subscript)
            and isinstance(n.value, ast.Attribute)
            and n.value.attr == "choices"
            and isinstance(n.slice, ast.Constant)
            and n.slice.value == 0
        ):
            return True
    return False


def outer_functions(tree: ast.AST):
    """Functions not nested in another function (methods count), in file order."""

    def walk(node, inside):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not inside:
                    yield ch
                yield from walk(ch, True)
            else:
                yield from walk(ch, inside)

    yield from walk(tree, False)


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", s).strip("_")


def extract(repo: str, clone: Path, out: Path) -> int:
    lic = licence(clone)
    if lic is None:
        print(f"{repo}: licence is not MIT, Apache-2.0 or BSD; skipped")
        out.mkdir(parents=True, exist_ok=True)
        (out / "skipped.txt").write_text(repo + "\n")
        (out / "sites.json").write_text("[]\n")
        (out / "manifest.json").write_text("[]\n")
        return 2
    sha = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (out / "cases").mkdir(parents=True, exist_ok=True)
    sites = []
    for f in sorted(clone.rglob("*.py")):
        rel = f.relative_to(clone)
        if SKIP_PARTS & {p.lower() for p in rel.parts}:
            continue
        if rel.name.startswith("test_") or rel.name.endswith("_test.py"):
            continue
        src = f.read_text(errors="replace")
        if ".choices[0]" not in src:
            continue
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError):
            continue
        for fn in outer_functions(tree):
            if not reads_choices0(fn):
                continue
            seg = ast.get_source_segment(src, fn, padded=True)
            if not seg:
                continue
            code = textwrap.dedent(seg)
            try:
                ast.parse(code)
            except SyntaxError:
                continue
            name = slug(
                f"wild__{repo.replace('/', '__')}__{rel.with_suffix('')}__{fn.name}"
            )
            name = name[:180] + ".case"
            if any(s["case"] == name for s in sites):
                continue
            (out / "cases" / name).write_text(code)
            sites.append(
                dict(
                    case=name,
                    repo=repo,
                    commit=sha,
                    path=str(rel),
                    line=fn.lineno,
                    func=fn.name,
                    licence=lic,
                )
            )
            if len(sites) >= MAX_SITES:
                break
        if len(sites) >= MAX_SITES:
            break
    (out / "sites.json").write_text(json.dumps(sites, indent=1) + "\n")
    print(f"{repo}@{sha[:7]} ({lic}): {len(sites)} function(s) read choices[0]")
    return 0


def read_triage(path: Path) -> dict[str, tuple[str, str]]:
    out = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or parts[0] == "case":
            continue
        label = parts[1].strip().upper()
        if label in ("SAFE", "BUG"):
            out[parts[0].strip()] = (label, parts[2].strip() if len(parts) > 2 else "")
    return out


def merge(out: Path) -> int:
    sites = {s["case"]: s for s in json.loads((out / "sites.json").read_text())}
    a = read_triage(out / "triage_a.tsv")
    b = read_triage(out / "triage_b.tsv")
    rows, dis = [], []
    for case, s in sites.items():
        la, lb = a.get(case), b.get(case)
        if la and lb and la[0] == lb[0]:
            rows.append(
                dict(
                    case=case,
                    label=la[0],
                    family="wild-" + s["repo"].split("/")[1],
                    source=f"{s['repo']}@{s['commit'][:12]}:{s['path']}:{s['line']}",
                    licence=s["licence"],
                    reason=la[1],
                )
            )
        else:
            dis.append(f"{case}\t{la[0] if la else '-'}\t{lb[0] if lb else '-'}")
            (out / "cases" / case).unlink(missing_ok=True)
    (out / "manifest.json").write_text(json.dumps(rows, indent=1) + "\n")
    (out / "disagreed.tsv").write_text("\n".join(dis) + ("\n" if dis else ""))
    print(f"agreed {len(rows)} of {len(sites)}; dropped {len(dis)}")
    return 0


def notice(bench: Path) -> None:
    man = json.loads((bench / "manifest.json").read_text())
    by = {}
    for r in man:
        repo, rest = r["source"].split("@", 1)
        by.setdefault((repo, rest.split(":", 1)[0], r["licence"]), 0)
        by[(repo, rest.split(":", 1)[0], r["licence"])] += 1
    lines = [
        "# Third-party code in bench/wild",
        "",
        "Each case is one function copied unchanged from the repository and commit",
        "below, under that repository's licence. Labels were added by two independent",
        "reads (see LABELING.md); the code itself is the original authors'.",
        "",
    ]
    for (repo, commit, lic), n in sorted(by.items()):
        lines.append(f"- https://github.com/{repo} at {commit}, {lic}: {n} function(s)")
    (bench / "NOTICE.md").write_text("\n".join(lines) + "\n")


def add(out: Path, bench: Path) -> int:
    rows = json.loads((out / "manifest.json").read_text())
    (bench / "cases").mkdir(parents=True, exist_ok=True)
    man_path = bench / "manifest.json"
    man = json.loads(man_path.read_text()) if man_path.exists() else []
    have = {r["case"] for r in man}
    added = 0
    for r in rows:
        if r["case"] in have or r["label"] not in ("SAFE", "BUG"):
            continue
        src = out / "cases" / r["case"]
        try:
            ast.parse(src.read_text())
        except (SyntaxError, ValueError, OSError):
            continue
        if "/" in r["case"] or ".." in r["case"]:
            continue
        shutil.copy(src, bench / "cases" / r["case"])
        man.append(r)
        added += 1
    man_path.write_text(json.dumps(man, indent=1) + "\n")
    sites = json.loads((out / "sites.json").read_text())
    repos = {s["repo"] for s in sites}
    if (out / "skipped.txt").exists():
        repos |= set((out / "skipped.txt").read_text().split())
    done = bench / "done.txt"
    prev = set(done.read_text().split()) if done.exists() else set()
    done.write_text("\n".join(sorted(prev | repos)) + "\n")
    extra = out / "queue_add.txt"
    if extra.exists():
        q = bench / "queue.txt"
        queued = set(q.read_text().split()) if q.exists() else set()
        new = [
            r.strip()
            for r in extra.read_text().splitlines()
            if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", r.strip())
            and r.strip() not in queued | prev | repos
        ]
        if new:
            with q.open("a") as fh:
                fh.write("\n".join(new) + "\n")
    notice(bench)
    print(f"added {added} case(s) to {bench}")
    return 0


def next_repo(bench: Path = WILD) -> str | None:
    done = (
        set((bench / "done.txt").read_text().split())
        if (bench / "done.txt").exists()
        else set()
    )
    for line in (bench / "queue.txt").read_text().splitlines():
        r = line.split("#", 1)[0].strip()
        if r and r not in done:
            return r
    return None


def main(argv=None):
    a = argv or sys.argv[1:]
    if a[0] == "next":
        r = next_repo()
        print(r or "")
        return 0 if r else 1
    if a[0] == "extract":
        return extract(a[1], Path(a[2]), Path(a[3]))
    if a[0] == "merge":
        return merge(Path(a[1]))
    if a[0] == "add":
        return add(Path(a[1]), Path(a[2]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
