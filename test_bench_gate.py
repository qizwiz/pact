"""
Tests for bench_gate.py and its use in pact_loop: a change that makes pact quieter
or blinder on the labelled cases must not count as progress.
"""

from pathlib import Path

from bench_gate import gate, score
from pact_loop import IterationState, compute_fitness

ROOT = Path(__file__).resolve().parent


def _silent(src):
    return False


def _loud(src):
    return True


def test_current_checker_scores_full_bench():
    s = score(ROOT)
    assert (s.correct, s.total) == (360, 360)
    assert s.discriminating == s.seeds == 15


def test_silent_checker_is_vacuous_and_rejected():
    before = score(ROOT)
    after = score(checker=_silent)
    assert after.vacuous
    assert after.correct == 285  # every SAFE case "right", every broken guard missed
    reasons = gate(before, after)
    assert any("vacuous" in r for r in reasons)


def test_flag_everything_checker_is_rejected():
    after = score(checker=_loud)
    assert after.vacuous
    assert gate(score(ROOT), after)


def test_checker_that_loses_one_seed_is_rejected():
    before = score(ROOT)
    victim = before.discriminating_seeds[0].split(":")[-1]

    def blind_to_one(src):
        from flow_guard import check_source

        if f"def {victim}(" in src:
            return False
        return any(r["status"] == "unsafe" for r in check_source(src))

    reasons = gate(before, score(checker=blind_to_one))
    assert any("stopped discriminating" in r for r in reasons)


def test_unchanged_checker_passes_gate():
    s = score(ROOT)
    assert gate(s, s) == []


def test_fitness_without_bench_is_unchanged():
    s = IterationState(iteration=1)
    s.total_violations = 5
    s.heal_accept_rate = 0.5
    assert s.bench_rate is None
    base = compute_fitness(s, initial_violations=10)
    s.bench_rate, s.bench_discriminating = 1.0, 15
    assert abs(compute_fitness(s, initial_violations=10) - (0.8 * base + 0.2)) < 1e-9


def test_vacuous_bench_zeroes_fitness():
    s = IterationState(iteration=1)
    s.total_violations = 0  # "clean": the silent checker's favourite result
    s.bench_rate, s.bench_discriminating = 285 / 360, 0
    assert compute_fitness(s, initial_violations=10) == 0.0


def test_loop_reverts_a_heal_that_silences_the_checker(tmp_path):
    import shutil

    from pact_loop import PactLoop

    shutil.copy(ROOT / "flow_guard.py", tmp_path / "flow_guard.py")
    shutil.copytree(ROOT / "bench", tmp_path / "bench")
    loop = PactLoop(target=tmp_path, test_cmd="true", generate_tla=False)
    before, snap = loop._bench_snapshot()
    assert before.discriminating == 15

    # a "heal" that makes the checker stop reporting anything
    fg = tmp_path / "flow_guard.py"
    original = fg.read_text()
    fg.write_text(original.replace('(e, "unsafe", "")', '(e, "safe", "silenced")'))

    state = IterationState(iteration=1)
    h_acc, h_orc = loop._bench_gate(state, before, snap, 3, 3)
    assert fg.read_text() == original
    assert (h_acc, h_orc) == (0, 0)
    assert any("vacuous" in r for r in state.bench_rejected)
    assert state.bench_discriminating == 15


def test_loop_keeps_a_heal_that_leaves_the_bench_intact(tmp_path):
    import shutil

    from pact_loop import PactLoop

    shutil.copy(ROOT / "flow_guard.py", tmp_path / "flow_guard.py")
    shutil.copytree(ROOT / "bench", tmp_path / "bench")
    loop = PactLoop(target=tmp_path, test_cmd="true", generate_tla=False)
    before, snap = loop._bench_snapshot()
    fg = tmp_path / "flow_guard.py"
    edited = fg.read_text() + "\n# a harmless edit\n"
    fg.write_text(edited)
    state = IterationState(iteration=1)
    assert loop._bench_gate(state, before, snap, 2, 1) == (2, 1)
    assert fg.read_text() == edited
    assert state.bench_rejected == [] and state.bench_rate == 1.0


def test_tournament_scores_this_tree_and_a_missing_checker(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_tournament", ROOT / "bench" / "tournament.py"
    )
    t = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(t)
    here = t.score_tree(ROOT, None)
    empty = t.score_tree(tmp_path, None)  # a branch with no flow_guard.py
    assert here["bench"].correct == 360 and here["bench"].discriminating == 15
    assert empty["bench"].vacuous
    assert t.rank_key(here) > t.rank_key(empty)
    assert gate(empty["bench"], here["bench"]) == []


def test_grown_ratchet_holds():
    """Every grown case a kept checker once got right must stay right."""
    import json

    from flow_guard import check_source

    grown = ROOT / "bench" / "grown"
    keep = set(json.loads((grown / "ratchet.json").read_text())["right"])
    man = {c["case"]: c for c in json.loads((grown / "manifest.json").read_text())}
    lost = []
    for case in sorted(keep):
        c = man[case]
        src = (grown / "cases" / case).read_text()
        flagged = any(r["status"] == "unsafe" for r in check_source(src))
        if flagged != (c["label"] == "BUG"):
            lost.append(case)
    assert lost == []


def test_propose_from_responses_unpacks_and_rejects(tmp_path):
    """Answers written outside CI are checked and unpacked the same way as API ones."""
    import importlib.util as iu

    spec = iu.spec_from_file_location(
        "_propose", Path(__file__).parent / "bench" / "propose.py"
    )
    prop = iu.module_from_spec(spec)
    spec.loader.exec_module(prop)
    good = tmp_path / "cand_0"
    bad = tmp_path / "cand_1"
    good.mkdir()
    bad.mkdir()
    (good / "response.md").write_text(
        "=== FILE: notes/x.py ===\n```python\nX = 1\n```\n"
    )
    (bad / "response.md").write_text(
        "=== FILE: ../escape.py ===\n```python\nX = 1\n```\n"
    )
    assert prop.main([str(tmp_path), "--from-responses"]) == 0
    assert (good / "files" / "notes" / "x.py").read_text() == "X = 1\n"
    assert not (bad / "files").exists()
    assert "outside the repo" in (bad / "rejected.txt").read_text()
