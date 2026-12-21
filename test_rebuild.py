"""bench/rebuild/rebuild.py: rotation, disagreement cases, merge and add (no network)."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
_spec = importlib.util.spec_from_file_location(
    "_rebuild", HERE / "bench" / "rebuild" / "rebuild.py"
)
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)

MIT = "Permission is hereby granted, free of charge, to any person"
SRC = """
import os

def handle(tc):
    name = tc.function.name
    return getattr(os, name)()

def fine(tc):
    return getattr(tc, "id", None)
"""
ALWAYS = "def scan_file(path):\n    return [6, 9]\n"
NEVER = "def scan_file(path):\n    return []\n"


def test_pick_rotates_through_every_check():
    nights = [f"202612{d:02d}" for d in range(22, 26)]
    assert sorted(rb.pick(n) for n in nights) == rb.checks()
    assert "llm_tool_call_unvalidated" in rb.checks()


def _clone(tmp):
    c = tmp / "clone"
    c.mkdir()
    (c / "LICENSE").write_text(MIT)
    (c / "agent.py").write_text(SRC)
    subprocess.run(["git", "init", "-q", str(c)], check=True)
    subprocess.run(
        ["git", "-C", str(c), "-c", "user.email=t@t", "-c", "user.name=t", "add", "."],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(c),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-qm",
            "x",
        ],
        check=True,
    )
    return c


def test_disagreements_become_cases_and_land(tmp_path):
    clone = _clone(tmp_path)
    rebuilds = tmp_path / "rb"
    rebuilds.mkdir()
    (rebuilds / "rebuild_1.py").write_text(ALWAYS)
    (rebuilds / "rebuild_2.py").write_text(NEVER)
    out = tmp_path / "out"
    assert rb.compare("llm_tool_call_unvalidated", rebuilds, out, "o/r", clone) == 0
    sites = json.loads((out / "sites.json").read_text())
    funcs = {s["case"].split("__")[-1] for s in sites}
    assert funcs == {"handle.case", "fine.case"}
    for s in sites:
        assert s["licence"] == "MIT" and len(s["commit"]) == 40
    lab = "\n".join(f"{s['case']}\tSAFE\tok" for s in sites) + "\n"
    (out / "triage_a.tsv").write_text(lab)
    (out / "triage_b.tsv").write_text(
        lab.replace(sites[0]["case"] + "\tSAFE", sites[0]["case"] + "\tBUG")
    )
    rb.merge(out)
    rows = json.loads((out / "manifest.json").read_text())
    assert len(rows) == 1 and rows[0]["label"] == "QUIET"
    bench = tmp_path / "bench"
    (bench / "cases").mkdir(parents=True)
    (bench / "manifest.json").write_text("[]")
    rb.add(out, bench)
    man = json.loads((bench / "manifest.json").read_text())
    assert [r["origin"] for r in man] == ["rebuild-disagreement"]
    assert (bench / "cases" / man[0]["case"]).exists()
    assert "https://github.com/o/r" in (bench / "NOTICE.md").read_text()
    rb.add(out, bench)
    assert len(json.loads((bench / "manifest.json").read_text())) == 1


def test_unlicensed_clone_is_skipped(tmp_path):
    clone = _clone(tmp_path)
    (clone / "LICENSE").write_text("All rights reserved.")
    assert rb.compare("bare_except", tmp_path, tmp_path / "o", "o/r", clone) == 2


def test_cli_usage():
    r = subprocess.run(
        [sys.executable, str(HERE / "bench" / "rebuild" / "rebuild.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 2 and "usage" in r.stdout
