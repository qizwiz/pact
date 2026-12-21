"""A comprehension's `if` filter guards the element expression after it."""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "_fg_comp", Path(__file__).parent / "flow_guard.py"
)
fg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fg)


def _unsafe(src):
    return [r for r in fg.check_source(src) if r["status"] == "unsafe"]


def test_filter_guards_element():
    for src in (
        "def f(s):\n    return [c.choices[0] for c in s if c.choices]\n",
        "def f(s):\n    return ''.join(c.choices[0].x for c in s if len(c.choices) > 0)\n",
        "def f(s):\n    return {c.id: c.choices[0] for c in s if c.choices}\n",
    ):
        assert _unsafe(src) == [], src


def test_no_filter_or_wrong_filter_still_flags():
    for src in (
        "def f(s):\n    return [c.choices[0] for c in s]\n",
        "def f(s):\n    return [c.choices[0] for c in s if c.id]\n",
        "def f(s):\n    return [c.choices[0] for c in s if not c.choices]\n",
        "def f(r, s):\n    return [r.choices[0] for r in s] if r.choices else []\n",
    ):
        assert _unsafe(src), src
