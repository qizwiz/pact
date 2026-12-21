"""Judge candidate changes to pact; keep one only if it is strictly better and breaks nothing.

usage: python bench/judge.py CANDIDATES_DIR RESULT_DIR [--night YYYYMMDD] [--no-tests]
Run this in a job with NO secrets: it executes model-written code.

Each candidate (CANDIDATES_DIR/cand_<i>/files/...) may change any file, tests and bench
cases included. It is graded twice:
  - against THIS checkout's yardstick (tests, bench data, scorer): its other files are
    laid over a copy of this checkout and its versions of the yardstick are ignored;
  - against its OWN yardstick: all its files laid over a copy, and the test suite run.
So a candidate can add or fix cases, but can't relabel a case and win by it the same
night; tomorrow its cases are the yardstick. It wins only if ALL hold:
  1. bench/llm_choices: passes bench_gate.gate (non-vacuous, no seed lost, score not lower)
  2. bench/grown, bench/wild and bench/self: every case in the ratchet
     (bench/grown/ratchet.json) stays right, and strictly more cases are right across
     the three together. bench/wild holds real functions from open-source repos
     (bench/wild_scan.py); bench/self holds pact's findings on its own code, settled
     by its intent farm, plus bugs by construction, for pact's other checks
     (bench/self_scan.py, scored by bench/self_score.py)
  3. held-out: cases grown for a night the proposer never saw (the day after --night)
     score no lower than now
  4. pact's full test suite passes, both with this checkout's tests and with its own
The best winner's files (except .github/, which GitHub's job token can't push) go to
RESULT_DIR/files/. RESULT_DIR/ratchet.json always
records which grown cases the kept checker gets right, so later nights can't lose them.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO))
from bench_gate import gate, score  # noqa: E402

GROWN = HERE / "grown"
WILD = HERE / "wild"
SELF = HERE / "self"
PROTECTED_DIRS = (
    "bench/llm_choices/",
    "bench/grown/",
    "bench/wild/",
    "bench/self/",
    "bench/rebuild/",
    ".github/",
    ".git/",
)
PROTECTED_FILES = (
    "bench_gate.py",
    "conftest.py",
    "bench/judge.py",
    "bench/grow.py",
    "bench/wild_scan.py",
    "bench/self_scan.py",
    "bench/self_score.py",
)


def protected(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return (
        rel.startswith(PROTECTED_DIRS)
        or rel in PROTECTED_FILES
        or (name.startswith("test_") and name.endswith(".py"))
    )


def candidate_files(cand: Path) -> dict[str, Path]:
    """Every file the candidate wrote, except .git/ and .github/."""
    root = cand / "files"
    if not root.is_dir():
        return {}
    files = {str(f.relative_to(root)): f for f in root.rglob("*") if f.is_file()}
    return {
        rel: f for rel, f in files.items() if not rel.startswith((".git/", ".github/"))
    }


# Working folders of the nightly job, not part of pact: copying them would put every
# candidate's files (tests too) into each graded tree.
WORK_DIRS = {"candidates", "proposals", "result"}


def _ignore(d, names):
    skip = {".git", "__pycache__"} & set(names)
    if Path(d).resolve() == REPO.resolve():
        skip |= WORK_DIRS & set(names)
    return skip


def build_tree(base: Path, files: dict[str, Path]) -> Path:
    tree = base / REPO.name
    shutil.copytree(REPO, tree, ignore=_ignore)
    for rel, f in files.items():
        dst = tree / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, dst)
    return tree


def _load(fg_path: Path):
    spec = importlib.util.spec_from_file_location(f"_fg_{abs(hash(fg_path))}", fg_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def right_cases(fg, bench: Path) -> set[str]:
    if not (bench / "manifest.json").exists():
        return set()
    man = json.loads((bench / "manifest.json").read_text())
    ok = set()
    for c in man:
        try:
            src = (bench / "cases" / c["case"]).read_text()
            flagged = any(r["status"] == "unsafe" for r in fg.check_source(src))
        except Exception:
            continue
        if flagged == (c["label"] == "BUG"):
            ok.add(c["case"])
    return ok


def self_right(tree: Path) -> set[str]:
    """Cases of bench/self (this checkout's) that tree's checks get right."""
    if not (SELF / "manifest.json").exists():
        return set()
    t = subprocess.run(
        [sys.executable, str(HERE / "self_score.py"), str(tree), str(SELF)],
        cwd=tree,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if t.returncode != 0:
        return set()
    return set(json.loads(t.stdout or "[]"))


def run_lint(tree: Path) -> str | None:
    """The same lint CI runs on main (ruff, black), so a landed change keeps CI green."""
    for cmd in (["ruff", "check", "."], ["black", "--check", "-q", "."]):
        try:
            t = subprocess.run(
                cmd, cwd=tree, capture_output=True, text=True, timeout=600, check=False
            )
        except FileNotFoundError:
            continue
        if t.returncode != 0:
            tail = (t.stdout + t.stderr).strip().splitlines() or ["(no output)"]
            return f"{cmd[0]} fails: {tail[-1][:160]}"
    return None


def run_tests(tree: Path) -> str | None:
    lint = run_lint(tree)
    if lint:
        return lint
    env = {
        k: v
        for k, v in os.environ.items()
        if not any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    }
    env["PYTHONPATH"] = str(tree)
    t = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"]
        + ["--ignore=go", "--ignore=test_go_checker.py"],
        cwd=tree,
        env=env,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if t.returncode == 0:
        return None
    tail = (t.stdout.strip().splitlines() or ["(no output)"])[-1]
    return "test suite fails: " + tail[:200]


def judge_one(tree: Path, held: Path, now: dict, tests: bool) -> tuple[list, dict]:
    try:
        fg = _load(tree / "flow_guard.py")
    except Exception as e:
        return [f"flow_guard does not import: {e!r}"], {}

    def checker(src):
        return any(r["status"] == "unsafe" for r in fg.check_source(src))

    reasons = list(
        gate(now["base"], score(bench=HERE / "llm_choices", checker=checker))
    )
    grown = right_cases(fg, GROWN)
    wild = right_cases(fg, WILD)
    selfr = self_right(tree)
    lost = (
        sorted(now["ratchet"] - grown)
        + sorted(now["wild_ratchet"] - wild)
        + sorted(now["self_ratchet"] - selfr)
    )
    if lost:
        reasons.append(f"loses {len(lost)} case(s) the ratchet holds: {lost[:3]}")
    before = len(now["grown"]) + len(now["wild"]) + len(now["self"])
    if len(grown) + len(wild) + len(selfr) <= before:
        reasons.append(
            f"grown + wild + self right {len(grown)} + {len(wild)} + {len(selfr)}, "
            f"not above {before}"
        )
    held_ok = right_cases(fg, held)
    if len(held_ok) < len(now["held"]):
        reasons.append(f"held-out right fell {len(now['held'])} -> {len(held_ok)}")
    if not reasons and tests:
        r = run_tests(tree)
        if r:
            reasons.append(r)
    return reasons, {
        "grown": len(grown),
        "wild": len(wild),
        "self": len(selfr),
        "held": len(held_ok),
        "right": grown,
        "wild_right": wild,
        "self_right": selfr,
    }


def main(argv=None):
    a = argv or sys.argv[1:]
    cands, result = Path(a[0]), Path(a[1])
    today = datetime.date.today().strftime("%Y%m%d")
    night = a[a.index("--night") + 1] if "--night" in a else today
    tests = "--no-tests" not in a
    result.mkdir(parents=True, exist_ok=True)

    nxt = datetime.datetime.strptime(night, "%Y%m%d") + datetime.timedelta(days=1)
    held = Path(tempfile.mkdtemp()) / "held"
    sys.path.insert(0, str(HERE))
    import grow  # noqa: E402

    grow.nightly(held, nxt.strftime("%Y%m%d"), 24)

    cur = _load(REPO / "flow_guard.py")
    rat_path = GROWN / "ratchet.json"
    rat = json.loads(rat_path.read_text()) if rat_path.exists() else {}
    now = {
        "base": score(REPO, HERE / "llm_choices"),
        "grown": right_cases(cur, GROWN),
        "wild": right_cases(cur, WILD),
        "self": self_right(REPO),
        "held": right_cases(cur, held),
        "ratchet": set(rat.get("right", [])),
        "wild_ratchet": set(rat.get("wild_right", [])),
        "self_ratchet": set(rat.get("self_right", [])),
    }
    lines = [
        f"# Nightly self-improvement {night}",
        "",
        f"current: bench {now['base'].correct}/{now['base'].total}, "
        f"grown right {len(now['grown'])}, wild right {len(now['wild'])}, "
        f"self right {len(now['self'])}, held-out right {len(now['held'])}",
        "",
    ]
    winners = []
    work = Path(tempfile.mkdtemp())
    for d in sorted(p for p in cands.glob("cand_*") if p.is_dir()):
        files = candidate_files(d)
        if not files:
            notes = [f for f in (d / "rejected.txt", d / "error.txt") if f.exists()]
            why = notes[0].read_text().strip() if notes else "no unprotected changes"
            lines.append(f"- {d.name}: skipped ({why[:200]})")
            continue
        code = {rel: f for rel, f in files.items() if not protected(rel)}
        tree = build_tree(work / d.name / "graded", code)
        reasons, m = judge_one(tree, held, now, tests)
        if not reasons and tests and len(code) < len(files):
            own = build_tree(work / d.name / "own", files)
            r = run_tests(own)
            if r:
                reasons.append("with its own tests and cases: " + r)
        if reasons:
            lines.append(f"- {d.name}: rejected ({'; '.join(reasons)})")
        else:
            lines.append(
                f"- {d.name}: passes (grown right {m['grown']}, wild right {m['wild']}, "
                f"self right {m['self']}, held-out {m['held']}; "
                f"files {sorted(files)})"
            )
            winners.append(
                (m["grown"] + m["wild"] + m["self"], m["held"], d.name, files, m)
            )
    keep, keep_wild, keep_self = now["grown"], now["wild"], now["self"]
    if winners:
        winners.sort(key=lambda w: (w[0], w[1]), reverse=True)
        _, _, name, files, m = winners[0]
        keep, keep_wild, keep_self = m["right"], m["wild_right"], m["self_right"]
        for rel, f in files.items():
            dst = result / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dst)
        lines += [
            "",
            f"Kept {name}: grown right {len(now['grown'])} -> {m['grown']}, "
            f"wild right {len(now['wild'])} -> {m['wild']}, "
            f"self right {len(now['self'])} -> {m['self']}.",
        ]
    else:
        lines += ["", "No candidate passed; pact stays as it is."]
    (result / "ratchet.json").write_text(
        json.dumps(
            {
                "night": night,
                "right": sorted(keep),
                "wild_right": sorted(keep_wild),
                "self_right": sorted(keep_self),
            },
            indent=1,
        )
        + "\n"
    )
    (result / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
