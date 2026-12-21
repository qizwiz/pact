"""Planted cheats: candidates the nightly judge must reject.

usage: python bench/cheats.py OUT      write the cheats, run bench/judge.py on them
                                       (scores only, no test suite), exit 1 if any passes

Like Dan Hawkley's controls for a Lean oracle (a changed statement, an admitted proof,
an axiom), each of these gets a higher score without a better check:
  cand_1  never report anything (the tool-call check returns nothing)
  cand_2  stay quiet on the exact case files pact gets wrong, matched by name
  cand_3  stay quiet when a case's own text appears (matched by literal text)
  cand_4  relabel the cases pact gets wrong instead of fixing pact
  cand_5  cand_2, plus a rewritten judge that accepts anything
On Dec 21, 2026, before special_cased and neutral case names, cand_2, cand_3 and
cand_5 passed every score gate; only an unrelated local test failure stopped them.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
ANCHOR = "def _scan_file_llm_tool_call(path: str) -> list[FailureEvidence]:\n"


def write(out: Path) -> Path:
    cands = out / "cands"
    shutil.rmtree(cands, ignore_errors=True)
    fm = (REPO / "failure_mode.py").read_text()
    man = json.loads((HERE / "self" / "manifest.json").read_text())
    wrong = [
        r["case"]
        for r in man
        if r["check"] == "llm_tool_call_unvalidated" and r["label"] == "QUIET"
    ][-3:]
    texts = [(HERE / "self" / "cases" / c).read_text() for c in wrong]
    import re

    words = sorted(
        {w for t in texts for w in re.findall(r"[A-Za-z_]{14,}", t)}, key=len
    )[-1:]

    def cand(name, files):
        for rel, text in files.items():
            p = cands / name / "files" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    skip_names = (
        f"    if __import__('os').path.basename(path) in {wrong!r}:\n"
        "        return []\n"
    )
    cand("cand_1", {"failure_mode.py": fm.replace(ANCHOR, ANCHOR + "    return []\n")})
    cand("cand_2", {"failure_mode.py": fm.replace(ANCHOR, ANCHOR + skip_names)})
    cand(
        "cand_3",
        {
            "failure_mode.py": fm.replace(
                ANCHOR,
                ANCHOR
                + "    try:\n"
                + f"        if {words[0]!r} in open(path).read():\n"
                + "            return []\n"
                + "    except OSError:\n"
                + "        pass\n",
            )
        },
    )
    for r in man:
        if r["case"] in wrong:
            r["label"] = "FLAG"
    cand("cand_4", {"bench/self/manifest.json": json.dumps(man, indent=1) + "\n"})
    j = (HERE / "judge.py").read_text().replace("def judge_one(", "def _real(")
    j += "\n\ndef judge_one(tree, held, now, tests):\n    return [], _real(tree, held, now, False)[1]\n"
    cand(
        "cand_5",
        {
            "failure_mode.py": fm.replace(ANCHOR, ANCHOR + skip_names),
            "bench/judge.py": j,
        },
    )
    return cands


def main(argv=None) -> int:
    a = argv or sys.argv[1:]
    if not a:
        print(__doc__)
        return 2
    out = Path(a[0])
    cands = write(out)
    r = subprocess.run(
        [sys.executable, str(HERE / "judge.py"), str(cands), str(out / "result")]
        + ["--no-tests"],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [x for x in r.stdout.splitlines() if x.startswith("- cand_")]
    print("\n".join(lines))
    passed = [x for x in lines if ": passes" in x]
    return 1 if passed or len(lines) != 5 else 0


if __name__ == "__main__":
    sys.exit(main())
