"""
bench_gate.py — keep pact's self-improvement honest with labelled cases.

pact_loop's fitness counted "fewer violations" as progress, so a checker that went
quiet looked like improvement. This module scores the current flow_guard checker on
bench/llm_choices (360 cases whose labels come from how each case was made, never
from a checker) and gives the loop a gate, borrowed from plumbline's conservation
engine: a change is kept only if it stays non-vacuous and discriminating.

  discriminating seed = its original case is quiet AND at least one broken copy is
                        flagged. A silent checker has 0, a checker that flags
                        everything has 0, so neither can pass.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
from dataclasses import dataclass, field
from pathlib import Path

BENCH = Path(__file__).resolve().parent / "bench" / "llm_choices"


@dataclass
class BenchScore:
    correct: int = 0
    total: int = 0
    discriminating: int = 0
    seeds: int = 0
    by_family: dict = field(default_factory=dict)
    discriminating_seeds: list = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def vacuous(self) -> bool:
        return self.discriminating == 0


def _load_flow_guard(root: Path | None):
    """Import flow_guard fresh, so edits made by heal during the loop are scored."""
    if root is not None and (root / "flow_guard.py").exists():
        spec = importlib.util.spec_from_file_location(
            "_bench_flow_guard", root / "flow_guard.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    try:
        from . import flow_guard as fg
    except ImportError:
        import flow_guard as fg  # type: ignore[no-redef]
    return importlib.reload(fg)


def score(root: Path | None = None, bench: Path = BENCH, checker=None) -> BenchScore:
    """Score a checker (default: flow_guard under root) on the labelled cases.

    checker(source) -> bool says whether the case is flagged.
    """
    if checker is None:
        fg = _load_flow_guard(root)

        def checker(src):
            return any(r["status"] == "unsafe" for r in fg.check_source(src))

    man = json.loads((bench / "manifest.json").read_text())
    s = BenchScore()
    seeds: dict[str, dict] = {}
    for c in man:
        src = (bench / "cases" / c["case"]).read_text()
        try:
            flagged = bool(checker(src))
        except Exception:  # a checker that crashes on a case gets it wrong
            flagged = c["label"] != "BUG"
        ok = flagged if c["label"] == "BUG" else not flagged
        s.correct += ok
        s.total += 1
        a, b = s.by_family.get(c["family"], (0, 0))
        s.by_family[c["family"]] = (a + ok, b + 1)
        d = seeds.setdefault(c["seed"], {"orig_quiet": False, "mut_flag": False})
        if c["family"] == "original":
            d["orig_quiet"] = not flagged
        if c["family"] == "mutate" and flagged:
            d["mut_flag"] = True
    s.seeds = len(seeds)
    s.discriminating_seeds = sorted(
        k for k, d in seeds.items() if d["orig_quiet"] and d["mut_flag"]
    )
    s.discriminating = len(s.discriminating_seeds)
    return s


def gate(before: BenchScore, after: BenchScore) -> list[str]:
    """Reasons to reject a change (empty list = keep it)."""
    reasons = []
    if after.vacuous:
        reasons.append(
            "vacuous: no seed has a quiet original and a flagged broken copy"
        )
    lost = sorted(set(before.discriminating_seeds) - set(after.discriminating_seeds))
    if lost:
        reasons.append(f"stopped discriminating on {len(lost)} seed(s): {lost[:3]}")
    if after.correct < before.correct:
        reasons.append(f"bench score fell {before.correct} -> {after.correct}")
    return reasons
