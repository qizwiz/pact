"""bench/self_scan.py: templates keep keyword constants apart; result use is tracked."""

import ast
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "_self_scan", Path(__file__).parent / "bench" / "self_scan.py"
)
ss = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ss)


def _stmt(src):
    return ast.parse(src).body[0]


def test_check_false_and_check_variable_do_not_merge():
    items = [
        (0, ss.to_tree(_stmt("r = subprocess.run(a, check=False)"))),
        (1, ss.to_tree(_stmt("r = subprocess.run(b, check=False)"))),
        (2, ss.to_tree(_stmt("r = subprocess.run(a, check=check)"))),
    ]
    groups = sorted(sorted(m) for m, _ in ss.cluster(items, min_share=0.9))
    assert groups == [[0, 1], [2]]


def test_result_use():
    src = (
        "def f():\n    r = run()\n    return r.stdout\n"
        "def g():\n    r = run()\n    return 1\n"
        "def h():\n    run()\n"
    )
    tree = ast.parse(src)
    f, g, h = tree.body
    assert ss.result_use(tree, f.body[0]) == "read"
    assert ss.result_use(tree, g.body[0]) == "dropped"
    assert ss.result_use(tree, h.body[0]) == "dropped"
