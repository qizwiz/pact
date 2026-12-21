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
