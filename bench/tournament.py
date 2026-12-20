"""Run several pact branches against each other on the same labelled cases, then merge.

usage:
  python bench/tournament.py BRANCH [BRANCH ...] [--base main] [--repos CAMEL AGNO MEM0]
                             [--merge] [--into NEW_BRANCH]

Every branch is checked out in a temporary git worktree and its flow_guard.py is scored
on ONE fixed copy of bench/llm_choices (this checkout's), so no branch can win by
editing the cases. With --repos, each branch is also scored on the hand-triaged camel,
agno and mem0 reads (local clones at the commits named in bench/llm_choices/NOTICE.md).

A branch qualifies only if it passes the bench gate against the base: non-vacuous, no
seed lost, bench score not lower (bench_gate.gate). Qualifiers are ranked by
(discriminating seeds, bench cases right, real bugs found - false alarms).

--merge builds NEW_BRANCH (default tournament/YYYYMMDD-HHMM) from the base, then merges
qualifiers in rank order. After each merge the result is scored again, and the merge is
undone if it fails the gate against the result so far: two changes that each win alone
can lose together. Nothing is pushed; push NEW_BRANCH yourself once you've looked.
"""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
BENCH = HERE / "llm_choices"
sys.path.insert(0, str(REPO))
from bench_gate import BenchScore, gate, score  # noqa: E402

PREFIX = {"camel": "", "agno": "libs/agno/agno/", "mem0": "mem0/"}


def git(*args, cwd=REPO, check=True):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=check, capture_output=True, text=True
    )


def load_flow_guard(tree: Path):
    f = tree / "flow_guard.py"
    if not f.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"_fg_{abs(hash(str(tree)))}", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def score_tree(tree: Path, repos: list[str] | None) -> dict:
    fg = load_flow_guard(tree)
    if fg is None:  # a branch without flow_guard reports nothing on these cases
        b = score(bench=BENCH, checker=lambda src: False)
    else:
        b = score(
            bench=BENCH,
            checker=lambda src: any(
                r["status"] == "unsafe" for r in fg.check_source(src)
            ),
        )
    found = false = 0
    if repos and fg is not None:
        for name, root in zip(("camel", "agno", "mem0"), repos):
            tri = {}
            for row in (BENCH / f"triage_{name}.tsv").read_text().splitlines():
                if row.startswith("#") or not row.strip():
                    continue
                f, lines, site, verdict, _ = row.split("\t")
                for ln in lines.split(","):
                    tri[(PREFIX[name] + f, int(ln))] = (site, verdict)
            bugs = {s for s, v in tri.values() if v == "BUG"}
            sites = set()
            for f in sorted({f for f, _ in tri}):
                for r in fg.unsafe_reads(str(Path(root) / f)):
                    if (f, r["line"]) in tri:
                        sites.add(tri[(f, r["line"])][0])
            found += len(sites & bugs)
            false += len(sites - bugs)
    return {"bench": b, "found": found, "false": false}


def rank_key(r):
    b: BenchScore = r["bench"]
    return (b.discriminating, b.correct, r["found"] - r["false"])


def show(name, r, verdict=""):
    b = r["bench"]
    extra = (
        f", bugs {r['found']}, false {r['false']}" if r["found"] or r["false"] else ""
    )
    print(
        f"  {name:40s} cases {b.correct}/{b.total}, seeds {b.discriminating}/{b.seeds}"
        f"{extra}  {verdict}"
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("branches", nargs="+")
    p.add_argument("--base", default="main")
    p.add_argument("--repos", nargs=3, metavar=("CAMEL", "AGNO", "MEM0"))
    p.add_argument("--merge", action="store_true")
    p.add_argument("--into", default=time.strftime("tournament/%Y%m%d-%H%M"))
    a = p.parse_args(argv)

    with tempfile.TemporaryDirectory() as td:
        results = {}
        for br in [a.base] + a.branches:
            wt = Path(td) / br.replace("/", "_")
            git("worktree", "add", "--detach", str(wt), br)
            try:
                results[br] = score_tree(wt, a.repos)
            finally:
                git("worktree", "remove", "--force", str(wt))

        print(f"base {a.base}:")
        show(a.base, results[a.base])
        print("candidates:")
        qualified = []
        for br in a.branches:
            reasons = gate(results[a.base]["bench"], results[br]["bench"])
            show(br, results[br], "qualifies" if not reasons else "; ".join(reasons))
            if not reasons:
                qualified.append(br)
        qualified.sort(key=lambda br: rank_key(results[br]), reverse=True)
        print("ranking: " + (" > ".join(qualified) if qualified else "(none qualify)"))

        if not a.merge or not qualified:
            return 0

        wt = Path(td) / "merge"
        git("worktree", "add", "-b", a.into, str(wt), a.base)
        try:
            cur = results[a.base]
            for br in qualified:
                m = git("merge", "--no-ff", "--no-edit", br, cwd=wt, check=False)
                if m.returncode != 0:
                    git("merge", "--abort", cwd=wt, check=False)
                    print(f"  merge {br}: conflicts, skipped")
                    continue
                after = score_tree(wt, a.repos)
                reasons = gate(cur["bench"], after["bench"])
                if not reasons and rank_key(after) < rank_key(cur):
                    reasons = ["merged result ranks lower than before"]
                if reasons:
                    git("reset", "--hard", "HEAD~1", cwd=wt)
                    print(f"  merge {br}: undone ({'; '.join(reasons)})")
                else:
                    cur = after
                    show(f"merge {br}", after, "kept")
            print(f"result on local branch {a.into} (not pushed)")
        finally:
            git("worktree", "remove", "--force", str(wt))
    return 0


if __name__ == "__main__":
    sys.exit(main())
