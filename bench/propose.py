"""Ask a model for a better pact, aimed at grown cases the checker gets wrong.

usage: python bench/propose.py OUT_DIR [--n 3]                  ask a model over the API
       python bench/propose.py OUT_DIR [--n 3] --prompts-only   write prompt.md files only
       python bench/propose.py OUT_DIR --from-responses         turn response.md into files
The model may change or add any file in the repo, tests and cases included. Each
candidate is written to OUT_DIR/cand_<i>/files/<path> (+ prompt.md, response.md).
Nothing the model writes is executed here: bench/judge.py runs candidates in a job with
no secrets, grading them first with this checkout's tests and cases, then their own.

The API mode needs ANTHROPIC_API_KEY (or the PACT_LLM_* settings llm.py reads). The
other two modes need no key: a model outside CI (a Claude Duet run, a person) reads
each prompt.md, writes its answer to response.md beside it in the same
"=== FILE: path ===" format, and --from-responses checks and unpacks it.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO.parent))
llm = importlib.import_module(REPO.name + ".llm")
sys.path.insert(0, str(REPO))
from bench_gate import score  # noqa: E402


def parse_files(text: str) -> dict[str, str]:
    """Blocks of the form  === FILE: path ===  followed by a fenced code block."""
    out = {}
    for m in re.finditer(r"=== FILE: (.+?) ===\s*\n```[a-zA-Z]*\n(.*?)```", text, re.S):
        out[m.group(1).strip()] = m.group(2)
    return out


def static_check(files: dict[str, str]) -> list[str]:
    """Cheap first filter. The real judge runs the code in a job without secrets."""
    if not files:
        return ["no files returned"]
    for rel, src in files.items():
        if rel.startswith("/") or ".." in Path(rel).parts:
            return [f"path outside the repo: {rel}"]
        if rel.endswith(".py"):
            try:
                ast.parse(src)
            except SyntaxError as e:
                return [f"{rel} does not parse: {e}"]
    fg = files.get("flow_guard.py")
    if fg is not None:
        tree = ast.parse(fg)
        for name in ("check_source", "unsafe_reads", "check_file", "atom_fn"):
            if not any(
                isinstance(n, ast.FunctionDef) and n.name == name
                for n in ast.walk(tree)
            ):
                return [f"flow_guard.py drops the public function {name}"]
    return []


def failing(benches, root: Path, limit: int = 8):
    fg_path = root / "flow_guard.py"
    spec = importlib.util.spec_from_file_location("_fg_now", fg_path)
    fg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fg)
    if isinstance(benches, Path):
        benches = [benches]
    rows = []
    for bench in benches:
        if (bench / "manifest.json").exists():
            for c in json.loads((bench / "manifest.json").read_text()):
                rows.append((bench, c))
    bad = []
    for bench, c in rows:
        src = (bench / "cases" / c["case"]).read_text()
        flagged = any(r["status"] == "unsafe" for r in fg.check_source(src))
        if flagged != (c["label"] == "BUG"):
            bad.append((c, src))
    # spread the examples across families
    bad.sort(key=lambda x: x[0]["family"])
    picked, seen = [], {}
    for c, src in bad:
        if seen.get(c["family"], 0) < 2:
            picked.append((c, src))
            seen[c["family"]] = seen.get(c["family"], 0) + 1
    return picked[:limit], len(bad)


PROMPT = """You are improving pact's `flow_guard.py`, a static checker for Python code that
flags `X.choices[0]` reads (LLM responses) on paths where the list is not known to be
non-empty. Below is its full source, then cases it currently gets WRONG.

Each case's label is known by construction:
- SAFE: every `choices[0]` read only runs when the list has items. The checker must
  report no read as "unsafe".
- BUG: some read can run on an empty list. The checker must report at least one read
  as "unsafe".
Families starting `wild-` are real functions from open-source repos, labelled by two
independent reads that had to agree (bench/wild/LABELING.md); the rest are grown by
construction. Both count.

Rules for your answer:
- You may change or add ANY file in the pact repo (file list below). For each file,
  write a line `=== FILE: relative/path.py ===` followed by its COMPLETE new contents in
  one fenced block. Files you don't mention stay as they are.
- Keep flow_guard.py's check_source, unsafe_reads, check_file and atom_fn working with
  the same signatures: the rest of pact and the judge call them.
- You may also add or change tests, and add NEW bench cases (a new case file plus a
  new manifest entry). You are graded with the repo's CURRENT tests, cases and
  scorer, and then your own tests must pass too. Existing cases and labels, and the
  judge's own files (bench/judge.py, bench_gate.py, conftest.py, bench/*_score.py,
  bench/grow.py, ...), never change: edits to them are dropped.
- Generalize. Do not match on function names, variable names, file names or anything
  specific to these cases: the judge also scores cases you have not seen, and the
  existing 360-case bench must stay perfect, including every BUG case.
- Prefer sound reasoning about what a condition implies on each path. A helper call
  may count as a guard only if you can see that its body returns a value with the same
  truth as its argument.

{focus}

### Files in the repo

{listing}

### flow_guard.py

```python
{source}
```

### Cases it gets wrong ({nbad} in total; up to {nshow} shown)

{cases}
"""


def unpack(d: Path, text: str) -> bool:
    """Write a candidate's answer to d/files after the static check. True if kept."""
    (d / "response.md").write_text(text)
    files = parse_files(text)
    problems = static_check(files)
    if problems:
        (d / "rejected.txt").write_text("\n".join(problems))
        print(f"{d.name}: rejected before judging: {problems}")
        return False
    for rel, src in files.items():
        f = d / "files" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(src)
    print(f"{d.name}: {len(files)} file(s): {sorted(files)}")
    return True


def from_responses(out: Path) -> int:
    """Unpack response.md answers written outside CI; drop any stale files/ first."""
    import shutil

    for d in sorted(p for p in out.glob("cand_*") if p.is_dir()):
        shutil.rmtree(d / "files", ignore_errors=True)
        (d / "rejected.txt").unlink(missing_ok=True)
        r = d / "response.md"
        if not r.exists():
            print(f"{d.name}: no response.md")
            continue
        unpack(d, r.read_text())
    return 0


SELF_PART = """

### pact's other checks: cases they get wrong ({nbad} in total; up to {nshow} shown)

These come from bench/self: pact's findings on its own code, settled against each
module's own stated intent (docstrings, comments, tests, git history) by two reads
that had to agree, plus bugs written by construction. Label QUIET: the check must
report nothing for that function. Label FLAG: it must report it. The scanners live
in failure_mode.py (sources below); you may change them and anything they use.
Generalize: no matching on these function, file or variable names. Every FLAG case
and pact's tests must still pass.

{cases}

{scanners}
"""


def self_failing(limit: int = 8):
    import subprocess as sp

    bench = HERE / "self"
    if not (bench / "manifest.json").exists():
        return [], 0, set()
    t = sp.run(
        [sys.executable, str(HERE / "self_score.py"), str(REPO), str(bench)],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    right = set(json.loads(t.stdout or "[]")) if t.returncode == 0 else set()
    man = json.loads((bench / "manifest.json").read_text())
    bad = [c for c in man if c["case"] not in right]
    seen, picked = {}, []
    for c in bad:
        if seen.get(c["check"], 0) < 3:
            picked.append((c, (bench / "cases" / c["case"]).read_text()))
            seen[c["check"]] = seen.get(c["check"], 0) + 1
    return picked[:limit], len(bad), {c["check"] for c in bad}


def scanner_sources(checks) -> str:
    sys.path.insert(0, str(HERE))
    from self_score import SCANNERS

    src = (REPO / "failure_mode.py").read_text()
    tree = ast.parse(src)
    want = {SCANNERS[c] for c in checks if c in SCANNERS}
    out = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in want:
            seg = ast.get_source_segment(src, n, padded=True)
            out.append(f"#### failure_mode.{n.name}\n```python\n{seg}\n```")
    return "\n\n".join(out)


ARCHIVE_PART = """

### Approaches that passed on earlier nights (bench/archive)

Each of these passed every gate. Build on one, or try a different idea: a
candidate that changes the same functions in the same way adds nothing new.

{entries}
"""


def archive_part(limit: int = 3, chars: int = 1500) -> str:
    """The latest passing candidates, so the next night can build on them or diverge."""
    rows = []
    for f in sorted((HERE / "archive").glob("*.json"), reverse=True):
        try:
            for r in json.loads(f.read_text()):
                rows.append((f.stem, r))
        except ValueError:
            continue
        if len(rows) >= limit:
            break
    if not rows:
        return ""
    entries = []
    for night, r in rows[:limit]:
        text = ""
        ref = r.get("diff") or r.get("response")
        if ref and (REPO / ref).exists():
            text = (REPO / ref).read_text()[:chars]
        entries.append(
            f"#### {night} {r['cand']}: changed {', '.join(r.get('changed', [])[:8])}; "
            f"grown {r.get('grown')}, wild {r.get('wild')}, self {r.get('self')}\n"
            f"```\n{text}\n```"
        )
    return ARCHIVE_PART.format(entries="\n\n".join(entries))


def main(argv=None):
    a = argv or sys.argv[1:]
    out = Path(a[0])
    if "--from-responses" in a:
        return from_responses(out)
    n = int(a[a.index("--n") + 1]) if "--n" in a else 3
    prompts_only = "--prompts-only" in a
    picked, nbad = failing([HERE / "grown", HERE / "wild"], REPO)
    base = score(REPO, HERE / "llm_choices")
    print(f"current: bench {base.correct}/{base.total}, grown + wild wrong {nbad}")
    s_picked, s_nbad, s_checks = self_failing()
    print(f"other checks: self cases wrong {s_nbad}")
    if not picked and not s_picked:
        print("nothing to improve on")
        return 0
    self_part = ""
    if s_picked:
        self_part = SELF_PART.format(
            nbad=s_nbad,
            nshow=len(s_picked),
            cases="\n\n".join(
                f"#### {c['check']} (label {c['label']}; from {c['source']}; "
                f"intent: {c['reason'][:200]})\n```python\n{src}```"
                for c, src in s_picked
            ),
            scanners=scanner_sources(s_checks),
        )
    cases = "\n\n".join(
        f"#### {c['family']} (label {c['label']})\n```python\n{src}```"
        for c, src in picked
    )
    families = sorted({c["family"] for c, _ in picked}) or sorted(s_checks)
    listing = "\n".join(
        sorted(
            str(p.relative_to(REPO))
            for p in REPO.rglob("*.py")
            if ".git" not in p.parts and "cases" not in p.parts
        )
    )
    client = model = None
    if not prompts_only:
        client = llm.make_client()
        model = llm.resolve_model(None)
    for i in range(n):
        fam = families[i % len(families)]
        focus = (
            f"This is attempt {i + 1} of {n}. Concentrate on the `{fam}` cases first."
        )
        prompt = (
            PROMPT.format(
                source=(REPO / "flow_guard.py").read_text(),
                focus=focus,
                nbad=nbad,
                nshow=len(picked),
                cases=cases,
                listing=listing,
            )
            + self_part
            + archive_part()
        )
        d = out / f"cand_{i}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "prompt.md").write_text(prompt)
        if prompts_only:
            print(f"cand_{i}: prompt written ({fam})")
            continue
        try:
            msg = client.messages.create(
                model=model,
                max_tokens=32000,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(getattr(b, "text", "") for b in msg.content)
        except Exception as e:  # one failed call should not stop the night
            (d / "error.txt").write_text(repr(e))
            print(f"cand_{i}: call failed: {e!r}")
            continue
        unpack(d, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
