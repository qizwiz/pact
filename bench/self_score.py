"""Score pact's general checks on bench/self: which labelled cases each gets right.

usage: python bench/self_score.py TREE [BENCH]      prints a JSON list of right cases

TREE is a pact checkout (its folder name is the package name). Each case in
BENCH/manifest.json names a check and a label: FLAG (the check must report it) or
QUIET (it must not). Run in a fresh process per tree, so two versions of the package
never share one interpreter.
"""

from __future__ import annotations

import importlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

SCANNERS = {
    "bare_except": "_scan_file_bare_except",
    "subprocess_exit_code_unchecked": "_scan_file_subprocess_exit_code",
    "json_loads_unguarded": "_scan_file_json_loads_unguarded",
    "llm_tool_call_unvalidated": "_scan_file_llm_tool_call",
}


def right(tree: Path, bench: Path) -> list[str]:
    if not (bench / "manifest.json").exists():
        return []
    sys.path.insert(0, str(tree.parent))
    fm = importlib.import_module(tree.name + ".failure_mode")
    ok = []
    # Each case is scored under a neutral name (c<i>.case), so a check can't
    # recognise a case by its file name.
    neutral = Path(tempfile.mkdtemp())
    for i, c in enumerate(json.loads((bench / "manifest.json").read_text())):
        scan = getattr(fm, SCANNERS.get(c["check"], ""), None)
        if scan is None:
            continue
        copy = neutral / f"c{i}.case"
        try:
            shutil.copy(bench / "cases" / c["case"], copy)
            found = [
                e
                for e in scan(str(copy))
                if getattr(e, "mode_name", c["check"]) == c["check"]
            ]
        except Exception:
            continue
        if bool(found) == (c["label"] == "FLAG"):
            ok.append(c["case"])
    return ok


if __name__ == "__main__":
    t = Path(sys.argv[1]).resolve()
    b = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else t / "bench" / "self"
    print(json.dumps(right(t, b)))
