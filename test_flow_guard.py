"""
Tests for flow_guard.py and the labelled bench in bench/llm_choices.

The bench test is the gate a self-improving loop must keep passing: every SAFE case
stays quiet and every broken guard (mutate) is flagged. A checker that goes quiet
everywhere fails it, so "0 violations" can't pass for "no bugs".
"""

import ast
import json
import textwrap
from pathlib import Path

from flow_guard import atom_fn, check_source

BENCH = Path(__file__).resolve().parent / "bench" / "llm_choices"


def _status(src):
    return [r["status"] for r in check_source(textwrap.dedent(src))]


def test_unguarded_param_read_is_unsafe():
    assert _status("""
        def parse(response):
            return response.choices[0].message.content
        """) == ["unsafe"]


def test_early_exit_guard_is_safe():
    assert _status("""
        def parse(response):
            if not response.choices:
                return None
            return response.choices[0].message.content
        """) == ["safe"]


def test_is_none_check_is_not_a_guard():
    assert _status("""
        def parse(response):
            if response.choices is not None:
                return response.choices[0]
        """) == ["unsafe"]


def test_guard_without_exit_is_not_a_guard():
    assert _status("""
        def parse(response):
            if not response.choices:
                log("empty")
            return response.choices[0]
        """) == ["unsafe"]


def test_handler_reports_handled():
    assert _status("""
        def parse(response):
            try:
                return response.choices[0]
            except IndexError:
                return None
        """) == ["handled"]


def test_atom_judged_on_empty_list():
    def judge(src):
        k, f = atom_fn(ast.parse(src, mode="eval").body)
        return f([])

    for implies_nonempty in (
        "len(r.choices) == 1",
        "r.choices != []",
        "not len(r.choices) < 1",
        "next(iter(r.choices), None) is not None",
    ):
        assert judge(implies_nonempty) is False, implies_nonempty
    assert judge("len(r.choices) >= 0") is True


def test_atom_refuses_unknown_names_and_attributes():
    for src in (
        "len(r.choices) != self.n",
        "r.choices.__class__",
        "open(r.choices)",
    ):
        assert atom_fn(ast.parse(src, mode="eval").body) is None, src


def test_bench_safe_quiet_and_broken_flagged():
    man = json.loads((BENCH / "manifest.json").read_text())
    wrong = []
    for c in man:
        src = (BENCH / "cases" / c["case"]).read_text()
        flagged = any(r["status"] == "unsafe" for r in check_source(src))
        if flagged != (c["label"] == "BUG"):
            wrong.append(c["case"])
    assert len(man) == 360
    assert wrong == []
