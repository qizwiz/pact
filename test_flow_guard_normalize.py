"""Atoms written through a helper, a walrus or getattr are judged like plain ones."""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "_fg_norm", Path(__file__).parent / "flow_guard.py"
)
fg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fg)


def _unsafe(src):
    return [r for r in fg.check_source(src) if r["status"] == "unsafe"]


SAFE = {
    "helper": "def _has(v):\n    return bool(v)\n\ndef f(r):\n    if _has(r.choices):\n        return r.choices[0]\n",
    "helper_doc": 'def _has(v):\n    "doc"\n    return len(v) > 0\n\ndef f(r):\n    if _has(r.choices):\n        return r.choices[0]\n',
    "walrus": "def f(r):\n    if (n := len(r.choices)) > 0:\n        return r.choices[0]\n",
    "getattr": "def f(r):\n    if len(getattr(r, 'choices', [])) > 0:\n        return r.choices[0]\n",
}

BUG = {
    "helper_true": "def _has(v):\n    return True\n\ndef f(r):\n    if _has(r.choices):\n        return r.choices[0]\n",
    "helper_rebound": "def _has(v):\n    return bool(v)\n\n_has = lambda v: True\n\ndef f(r):\n    if _has(r.choices):\n        return r.choices[0]\n",
    "helper_two_stmts": "def _has(v):\n    v = [1]\n    return bool(v)\n\ndef f(r):\n    if _has(r.choices):\n        return r.choices[0]\n",
    "walrus_wrong": "def f(r):\n    if (n := len(r.choices)) >= 0:\n        return r.choices[0]\n",
    "getattr_other": "def f(r):\n    if len(getattr(r, 'items', [])) > 0:\n        return r.choices[0]\n",
}


def test_safe_atoms_through_wrappers():
    for name, src in SAFE.items():
        assert _unsafe(src) == [], name


def test_wrong_or_unprovable_wrappers_still_flag():
    for name, src in BUG.items():
        assert _unsafe(src), name
