"""Rebuild one of pact's checks from its prompt and turn disagreements into cases.

usage:
  python bench/rebuild/rebuild.py pick NIGHT
        print tonight's check (rotates through the checks that have a PROMPT.md).
  python bench/rebuild/rebuild.py compare CHECK REBUILDS OUT OWNER/NAME CLONE
        run pact's check and every REBUILDS/rebuild_*.py (each defines
        scan_file(path) -> list[int]) on bench/self's labelled cases for CHECK and on
        the clone's Python files. Prints each version's score on the labelled cases.
        Every function the versions disagree on is written to OUT/cases/*.case and
        OUT/sites.json (repo, commit, path, line, licence). No labels.
  python bench/rebuild/rebuild.py merge OUT
        keep the cases that OUT/triage_a.tsv and OUT/triage_b.tsv (two blind reads,
        case<TAB>SAFE|BUG|UNSURE<TAB>reason) label the same; write OUT/manifest.json.
  python bench/rebuild/rebuild.py add OUT BENCH
        add the agreed cases to BENCH (bench/self): SAFE becomes QUIET, BUG becomes
        FLAG, origin "rebuild-disagreement"; cases already there are left alone.

The rebuilds are written each night by workers that read only CHECK/PROMPT.md and
never see pact's code. The label rule for the reads is the same PROMPT.md (plus
bench/self/TOOL_LABELING.md for the tool-call check). Clones are read as data only:
nothing from them is imported or run. Only MIT, Apache-2.0 or BSD code is copied.
"""

from __future__ import annotations

import ast
import datetime as dt
import importlib
import importlib.util
import json
import re
import signal
import subprocess
import sys
import textwrap
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", category=SyntaxWarning)

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
REPO = BENCH.parent
sys.path.insert(0, str(BENCH))
from self_score import SCANNERS  # noqa: E402
from wild_scan import SKIP_PARTS, licence  # noqa: E402

MAX_CASES = 30
FILE_SECONDS = 10


def checks() -> list[str]:
    return sorted(c for c in SCANNERS if (HERE / c / "PROMPT.md").is_file())


def pick(night: str) -> str:
    cs = checks()
    day = dt.date(int(night[:4]), int(night[4:6]), int(night[6:8])).toordinal()
    return cs[day % len(cs)]


class _Slow(Exception):
    pass


def _alarm(*_):
    raise _Slow()


def versions(check: str, rebuilds: Path) -> dict:
    sys.path.insert(0, str(REPO.parent))
    fm = importlib.import_module(REPO.name + ".failure_mode")
    scan = getattr(fm, SCANNERS[check])
    out = {
        "pact": lambda p: [
            e.line for e in scan(p) if getattr(e, "mode_name", check) == check
        ]
    }
    for f in sorted(rebuilds.glob("rebuild_*.py")):
        spec = importlib.util.spec_from_file_location("rb_" + f.stem, f)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out[f.stem] = mod.scan_file
    return out


def functions(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    found = []

    def walk(node, prefix):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append((".".join(prefix + [c.name]), c))
                walk(c, prefix + [c.name])
            elif isinstance(c, ast.ClassDef):
                walk(c, prefix + [c.name])
            else:
                walk(c, prefix)

    walk(tree, [])
    return found


def owner(fns, line: int) -> str | None:
    best = None
    for q, n in fns:
        if n.lineno <= line <= (n.end_lineno or n.lineno):
            if best is None or n.lineno >= best[1].lineno:
                best = (q, n)
    return best[0] if best else None


def verdicts(vers: dict, path: str, fns) -> dict[str, set | None]:
    res = {}
    for name, scan in vers.items():
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(FILE_SECONDS)
        try:
            lines = scan(path)
            res[name] = {owner(fns, ln) for ln in lines} - {None}
        except Exception:  # a crash or a timeout counts as no verdict
            res[name] = None
        finally:
            signal.alarm(0)
    return res


def score(check: str, vers: dict) -> dict[str, int]:
    man = json.loads((BENCH / "self" / "manifest.json").read_text())
    rows = [r for r in man if r["check"] == check]
    sc = {k: 0 for k in vers}
    for r in rows:
        p = str(BENCH / "self" / "cases" / r["case"])
        try:
            fns = functions(ast.parse(Path(p).read_text()))
        except SyntaxError:
            continue
        for k, v in verdicts(vers, p, fns).items():
            sc[k] += v is not None and bool(v) == (r["label"] == "FLAG")
    print(f"{check}: {len(rows)} labelled cases right: {sc}")
    return sc


def compare(check: str, rebuilds: Path, out: Path, repo: str, clone: Path) -> int:
    lic = licence(clone)
    if lic is None:
        print("licence is not MIT, Apache-2.0 or BSD: skipped")
        return 2
    vers = versions(check, rebuilds)
    score(check, vers)
    commit = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    (out / "cases").mkdir(parents=True, exist_ok=True)
    sites = []
    for f in sorted(clone.rglob("*.py")):
        rel = f.relative_to(clone)
        if SKIP_PARTS & set(rel.parts) or f.stat().st_size > 400_000:
            continue
        try:
            src = f.read_text(errors="replace")
            fns = functions(ast.parse(src))
        except (SyntaxError, ValueError, OSError):
            continue
        v = verdicts(vers, str(f), fns)
        live = {k: s for k, s in v.items() if s is not None}
        if len(live) < 2:
            continue
        flagged = set().union(*live.values())
        for q in sorted(flagged):
            votes = {k: q in s for k, s in live.items()}
            if len(set(votes.values())) == 1:
                continue
            node = dict(fns)[q]
            seg = ast.get_source_segment(src, node)
            if not seg:
                continue
            name = re.sub(
                r"[^A-Za-z0-9_.-]",
                "_",
                f"rb__{repo.replace('/', '__')}__{rel.with_suffix('')}__{q}",
            )[:180]
            (out / "cases" / (name + ".case")).write_text(textwrap.dedent(seg) + "\n")
            sites.append(
                dict(
                    case=name + ".case",
                    check=check,
                    repo=repo,
                    commit=commit,
                    path=str(rel),
                    line=node.lineno,
                    licence=lic,
                    votes=votes,
                )
            )
            if len(sites) >= MAX_CASES:
                break
        if len(sites) >= MAX_CASES:
            break
    (out / "sites.json").write_text(json.dumps(sites, indent=1) + "\n")
    print(f"{len(sites)} functions where the versions disagree")
    return 0


def _triage(path: Path) -> dict[str, tuple[str, str]]:
    got = {}
    if not path.exists():
        return got
    for line in path.read_text().splitlines():
        parts = line.split("\t", 2)
        if len(parts) >= 2:
            case = parts[0].strip()
            case = case if case.endswith(".case") else case + ".case"
            got[case] = (parts[1].strip().upper(), parts[2] if len(parts) > 2 else "")
    return got


def merge(out: Path) -> int:
    sites = json.loads((out / "sites.json").read_text())
    a, b = _triage(out / "triage_a.tsv"), _triage(out / "triage_b.tsv")
    rows = []
    for s in sites:
        la, lb = a.get(s["case"]), b.get(s["case"])
        if la and lb and la[0] == lb[0] and la[0] in ("SAFE", "BUG"):
            rows.append(
                dict(
                    case=s["case"],
                    check=s["check"],
                    label="QUIET" if la[0] == "SAFE" else "FLAG",
                    reason=la[1][:150],
                    source=f"{s['repo']}@{s['commit'][:12]}:{s['path']}:{s['line']}",
                    licence=s["licence"],
                    origin="rebuild-disagreement",
                )
            )
    (out / "manifest.json").write_text(json.dumps(rows, indent=1) + "\n")
    print(f"agreed {len(rows)} of {len(sites)}")
    return 0


def add(out: Path, bench: Path) -> int:
    rows = json.loads((out / "manifest.json").read_text())
    man_path = bench / "manifest.json"
    man = json.loads(man_path.read_text())
    have = {r["case"] for r in man}
    added = {}
    for r in rows:
        name = r["case"]
        if name in have or "/" in name or ".." in name or r["check"] not in SCANNERS:
            continue
        if r["label"] not in ("QUIET", "FLAG"):
            continue
        try:
            text = (out / "cases" / name).read_text()
            ast.parse(text)
        except (SyntaxError, ValueError, OSError):
            continue
        (bench / "cases" / name).write_text(text)
        man.append(r)
        repo, rest = r["source"].split("@", 1)
        key = (repo, rest.split(":", 1)[0], r["licence"])
        added[key] = added.get(key, 0) + 1
    man_path.write_text(json.dumps(man, indent=1) + "\n")
    notice = bench / "NOTICE.md"
    text = notice.read_text().rstrip("\n") if notice.exists() else ""
    for (repo, sha, lic), n in added.items():
        text += f"\n- https://github.com/{repo} at {sha}, {lic}: {n} function(s)"
    notice.write_text(text + "\n")
    print(f"added {sum(added.values())} cases")
    return 0


def main(a: list[str]) -> int:
    if a[:1] == ["pick"] and len(a) == 2:
        print(pick(a[1]))
        return 0
    if a[:1] == ["compare"] and len(a) == 6:
        return compare(a[1], Path(a[2]), Path(a[3]), a[4], Path(a[5]))
    if a[:1] == ["merge"] and len(a) == 2:
        return merge(Path(a[1]))
    if a[:1] == ["add"] and len(a) == 3:
        return add(Path(a[1]), Path(a[2]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
