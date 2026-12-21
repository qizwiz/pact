"""repro.py on snippets written here: an unguarded read reproduces, a guarded one doesn't."""

import importlib.util
import subprocess
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "_repro", Path(__file__).parent / "repro.py"
)
rp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rp)

BUG = """
def answer(client, prompt: str | None = None) -> str:
    r = client.chat.completions.create(messages=[prompt])
    return r.choices[0].message.content
"""
SAFE = """
def answer(client, prompt):
    r = client.chat.completions.create(messages=[prompt])
    if not r.choices:
        return ""
    return r.choices[0].message.content
"""
BRANCH = """
async def answer(client):
    r = await client.create()
    if r.status == OK:
        return r.choices[0].text
    return None
"""


def test_confirm():
    assert rp.confirm(BUG)[0]
    assert not rp.confirm(SAFE)[0]
    assert rp.confirm(BRANCH)[0]  # explored with comparisons true


def test_written_test_fails_on_bug_and_passes_when_guarded(tmp_path):
    for src, fails in ((BUG, True), (SAFE, False)):
        out = tmp_path / "test_case.py"
        assert rp.write_test(src, "answer", "snippet", out)
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(out)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert (r.returncode != 0) == fails, r.stdout[-500:]


def test_diagnose_reports_what_else_was_raised():
    assert rp.diagnose(BUG)["reproduced"] is True
    d = rp.diagnose(SAFE)
    assert d["reproduced"] is False and d["other"]


def test_e2b_bench_runs_every_case_in_one_sandbox(tmp_path, monkeypatch):
    import json
    import types

    bench = tmp_path / "b"
    (bench / "cases").mkdir(parents=True)
    (bench / "cases" / "x.case").write_text(BUG)
    (bench / "cases" / "y.case").write_text(SAFE)
    (bench / "manifest.json").write_text(
        json.dumps(
            [{"case": "x.case", "label": "BUG"}, {"case": "y.case", "label": "SAFE"}]
        )
    )
    seen = {}

    def run_files(files, cmd, timeout=0):
        seen.update(files=files, cmd=cmd)
        out = "\n".join(
            json.dumps({"i": i, "r": {"reproduced": i == 0, "other": []}})
            for i in (0, 1)
        )
        return types.SimpleNamespace(
            exit_code=0, stdout=out, stderr="", template="pact-sandbox"
        )

    fake = types.ModuleType("fake_sandbox")
    fake.run_files = run_files
    monkeypatch.setattr(rp, "_e2b_bench", rp._e2b_bench)
    import builtins

    real_import = builtins.__import__

    def imp(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 1 and fromlist and "sandbox" in fromlist:
            return types.SimpleNamespace(sandbox=fake)
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", imp)
    r = rp._e2b_bench(bench, tmp_path / "out.json")
    assert r["BUG reproduced"] == [1, 1] and r["SAFE raising"] == [0, 1]
    assert set(seen["files"]) == {
        "repro_one.py",
        "cases/0.case",
        "cases/1.case",
        "driver.py",
    }
    assert (
        "range(2)" in seen["files"]["driver.py"] and seen["cmd"] == "python driver.py"
    )
