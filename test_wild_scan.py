"""bench/wild_scan.py: licence gate, extraction, agreement-only labels, adding cases."""

import importlib.util
import json
import subprocess
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "_wild_scan", Path(__file__).parent / "bench" / "wild_scan.py"
)
ws = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ws)

MIT = "MIT License\n\nPermission is hereby granted, free of charge, to any person\n"
SRC = """
def safe(r):
    if r.choices:
        return r.choices[0]

def bug(r):
    return r.choices[0].message

def unrelated(x):
    return x
"""


def _repo(tmp_path, licence_text):
    d = tmp_path / "clone"
    (d / "pkg").mkdir(parents=True)
    (d / "pkg" / "m.py").write_text(SRC)
    (d / "tests").mkdir()
    (d / "tests" / "t.py").write_text(SRC)
    (d / "LICENSE").write_text(licence_text)
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
        cwd=d,
        check=True,
    )
    return d


def test_licence_gate(tmp_path):
    d = _repo(tmp_path, "All rights reserved.\n")
    out = tmp_path / "out"
    assert ws.extract("o/r", d, out) == 2
    bench = tmp_path / "wild"
    bench.mkdir()
    (bench / "queue.txt").write_text("o/r\nx/y\n")
    ws.add(out, bench)  # a skipped repo is marked done, so the queue moves on
    assert ws.next_repo(bench) == "x/y"


def test_extract_merge_add(tmp_path):
    d = _repo(tmp_path, MIT)
    out = tmp_path / "out"
    assert ws.extract("o/r", d, out) == 0
    sites = json.loads((out / "sites.json").read_text())
    assert sorted(s["func"] for s in sites) == ["bug", "safe"]  # tests/ skipped
    by = {s["func"]: s["case"] for s in sites}
    (out / "triage_a.tsv").write_text(
        f"{by['safe']}\tSAFE\tguarded\n{by['bug']}\tBUG\tunguarded\n"
    )
    (out / "triage_b.tsv").write_text(
        f"{by['safe']}\tSAFE\tguarded\n{by['bug']}\tUNSURE\t?\n"
    )
    ws.merge(out)
    man = json.loads((out / "manifest.json").read_text())
    assert [r["case"] for r in man] == [by["safe"]]  # only the agreed label is kept
    bench = tmp_path / "wild"
    bench.mkdir()
    (bench / "queue.txt").write_text("o/r\nx/y\n")
    (out / "queue_add.txt").write_text("a/b\nnot a repo\n")
    ws.add(out, bench)
    assert (bench / "cases" / by["safe"]).exists()
    assert "o/r" in (bench / "done.txt").read_text()
    assert ws.next_repo(bench) == "x/y"
    assert "a/b" in (bench / "queue.txt").read_text()
    assert "MIT" in (bench / "NOTICE.md").read_text()
