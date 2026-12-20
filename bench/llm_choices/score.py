"""Score pact's two llm-response checkers on the labelled cases (and, optionally, real repos).

usage:  python bench/llm_choices/score.py [--repos CAMEL_DIR AGNO_DIR MEM0_DIR]
A checker "flags" a case if it reports any `choices[0]` read in it.
"""

import importlib
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO.parent))  # pact uses relative imports: load it as a package
fm = importlib.import_module(REPO.name + ".failure_mode")
fg = importlib.import_module(REPO.name + ".flow_guard")

FAMS = [
    "original",
    "perturb-in-eq",
    "perturb-out-eq",
    "perturb-alpha",
    "thrash",
    "perturb-wild",
    "mutate",
]
PREFIX = {"camel": "", "agno": "libs/agno/agno/", "mem0": "mem0/"}


def old(path):
    return {
        e.line
        for e in fm._scan_file_llm_response_unguarded(str(path))
        if ".choices[0]" in e.call and e.call.endswith("[0]")
    }


def new(path):
    return {r["line"] for r in fg.unsafe_reads(str(path))}


CHECKERS = {"llm_response_unguarded (today)": old, "llm_response_unguarded_flow": new}


def score_cases():
    man = json.loads((HERE / "manifest.json").read_text())
    print(
        "| checker | "
        + " | ".join(FAMS)
        + " | all |\n"
        + "|---" * (len(FAMS) + 2)
        + "|"
    )
    with tempfile.TemporaryDirectory() as td:
        paths = {}
        for c in man:
            p = Path(td) / (c["case"][:-5] + ".py")
            p.write_text((HERE / "cases" / c["case"]).read_text())
            paths[c["case"]] = p
        for name, chk in CHECKERS.items():
            res = {}
            for c in man:
                flagged = bool(chk(paths[c["case"]]))
                ok = flagged if c["label"] == "BUG" else not flagged
                res.setdefault(c["family"], []).append(ok)
            tot = sum(sum(v) for v in res.values())
            n = sum(len(v) for v in res.values())
            cells = " | ".join(f"{sum(res[f])}/{len(res[f])}" for f in FAMS)
            print(f"| {name} | {cells} | {tot}/{n} |")


def score_repos(dirs):
    print(
        "\n| checker | repo | places read | false alarms | real bugs found |\n|---|---|---|---|---|"
    )
    for name, chk in CHECKERS.items():
        for repo, root in zip(("camel", "agno", "mem0"), dirs):
            tri = {}
            for row in (HERE / f"triage_{repo}.tsv").read_text().splitlines():
                if row.startswith("#") or not row.strip():
                    continue
                f, lines, site, verdict, _ = row.split("\t")
                for ln in lines.split(","):
                    tri[(PREFIX[repo] + f, int(ln))] = (site, verdict)
            bugs = {s for s, v in tri.values() if v == "BUG"}
            sites = set()
            for f in sorted({f for f, _ in tri}):
                for ln in chk(Path(root) / f):
                    if (f, ln) in tri:
                        sites.add(tri[(f, ln)][0])
            real = sites & bugs
            print(
                f"| {name} | {repo} | {len(sites)} | {len(sites - real)} | {len(real)} of {len(bugs)} |"
            )


if __name__ == "__main__":
    score_cases()
    if "--repos" in sys.argv:
        score_repos(sys.argv[sys.argv.index("--repos") + 1 :])
