"""The judge's guards against candidates that recognise cases instead of judging code."""

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, HERE / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


judge = _load("_judge_guards", "bench/judge.py")
self_score = _load("_self_score_guards", "bench/self_score.py")


def _case(bench="self"):
    return sorted((HERE / "bench" / bench / "cases").glob("*.case"))[0]


def _cand(tmp_path, body):
    f = tmp_path / "failure_mode.py"
    f.write_text((HERE / "failure_mode.py").read_text() + "\n\n" + body + "\n")
    return {"failure_mode.py": f}


def test_naming_a_case_file_is_rejected(tmp_path):
    name = _case().name
    code = _cand(tmp_path, f"_SKIP = {{{name!r}}}")
    assert "names a case file" in judge.special_cased(code)


def test_text_found_in_one_case_only_is_rejected(tmp_path):
    texts, _ = judge._case_texts()
    own = "\n".join(p.read_text(errors="replace") for p in HERE.glob("*.py"))
    lit = None
    for t in texts:
        for word in t.replace("(", " ").replace(")", " ").split():
            w = word.strip("\"'.,:[]{}")
            if len(w) >= 12 and w.isidentifier() and w not in own:
                if sum(w in x for x in texts) == 1:
                    lit = w
                    break
        if lit:
            break
    assert lit, "no case-only identifier found"
    code = _cand(tmp_path, f"_SKIP_TEXT = {lit!r}")
    assert "only in 1 case" in judge.special_cased(code)


def test_ordinary_new_literals_are_allowed(tmp_path):
    code = _cand(tmp_path, '_MSG = "returncode"\n_OTHER = "a fresh message for users"')
    assert judge.special_cased(code) is None


def test_changed_functions_and_archive(tmp_path):
    code = _cand(tmp_path, "def _new_helper():\n    return 1")
    changed = judge._changed_functions(code)
    assert changed == ["failure_mode.py:_new_helper"]
    diff = judge.code_diff(code)
    assert diff.startswith("--- a/failure_mode.py") and "+def _new_helper():" in diff
    assert len(diff) < 2000  # the change, not the whole file
    cands = tmp_path / "cands"
    (cands / "cand_0").mkdir(parents=True)
    result = tmp_path / "result"
    judge.archive(
        result,
        "20991231",
        cands,
        [dict(cand="cand_0", changed=changed, novelty=[], diff_text=diff)],
    )
    rows = json.loads((result / "files/bench/archive/20991231.json").read_text())
    assert rows[0]["new_shape"] is True and "diff_text" not in rows[0]
    assert rows[0]["diff"] == "bench/archive/20991231/cand_0.diff"
    assert (result / "files/bench/archive/20991231/cand_0.diff").read_text() == diff


def test_reads_can_only_block(tmp_path):
    (tmp_path / "reads.json").write_text(
        json.dumps({"cand_0": {"special": ["SPECIAL", "GENERAL"]}})
    )
    v = judge._reads(tmp_path)["cand_0"]["special"]
    assert not all(x == "SPECIAL" for x in v)
    (tmp_path / "reads.json").write_text("not json")
    assert judge._reads(tmp_path) == {}


def test_self_score_hides_case_names(tmp_path):
    pkg = tmp_path / "fakepact"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    log = tmp_path / "seen.txt"
    (pkg / "failure_mode.py").write_text(
        "def _scan_file_bare_except(path):\n"
        f"    open({str(log)!r}, 'a').write(path + '\\n')\n"
        "    return []\n"
    )
    bench = tmp_path / "b"
    (bench / "cases").mkdir(parents=True)
    (bench / "cases" / "secret_name.case").write_text("x = 1\n")
    (bench / "manifest.json").write_text(
        json.dumps(
            [{"case": "secret_name.case", "check": "bare_except", "label": "QUIET"}]
        )
    )
    try:
        assert self_score.right(pkg, bench) == ["secret_name.case"]
    finally:
        sys.modules.pop("fakepact", None)
        sys.modules.pop("fakepact.failure_mode", None)
    seen = log.read_text()
    assert "secret_name" not in seen and seen.strip().endswith("c0.case")


def test_winner_cannot_land_the_judge_or_change_existing_cases(tmp_path):
    man = json.loads((HERE / "bench/self/manifest.json").read_text())
    old = man[0]["case"]
    relabelled = [dict(r) for r in man]
    relabelled[0]["label"] = "FLAG" if relabelled[0]["label"] == "QUIET" else "QUIET"
    relabelled.append(
        {"case": "zz_new.case", "check": "bare_except", "label": "QUIET", "reason": "x"}
    )

    def w(rel, text):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    files = {
        "bench/judge.py": w("bench/judge.py", "def judge_one(*a): return [], {}\n"),
        "conftest.py": w("conftest.py", "\n"),
        "bench/self/manifest.json": w(
            "bench/self/manifest.json", json.dumps(relabelled)
        ),
        f"bench/self/cases/{old}": w(f"bench/self/cases/{old}", "x = 1\n"),
        "bench/self/cases/zz_new.case": w("bench/self/cases/zz_new.case", "y = 2\n"),
        "flow_guard.py": w("flow_guard.py", "# code\n"),
        "test_new_thing.py": w("test_new_thing.py", "def test_x():\n    pass\n"),
    }
    land, new, kept_out = judge.landable(files)
    assert set(land) == {"flow_guard.py", "test_new_thing.py"}
    assert {
        "bench/judge.py",
        "conftest.py",
        f"bench/self/cases/{old}",
    } <= set(kept_out)
    assert [r["case"] for r, _ in new["self"]] == ["zz_new.case"]

    result = tmp_path / "result"
    assert judge.write_new_cases(result, new) == 1
    out = json.loads((result / "files/bench/self/manifest.json").read_text())
    assert out[:-1] == man and out[-1]["case"] == "zz_new.case"
    assert (result / f"files/bench/self/cases/{old}").read_text() == (
        HERE / f"bench/self/cases/{old}"
    ).read_text()


def test_archive_keeps_an_earlier_round_of_the_same_night(tmp_path, monkeypatch):
    adir = tmp_path / "archive"
    adir.mkdir()
    (adir / "20990101.json").write_text("[]\n")
    monkeypatch.setattr(judge, "HERE", tmp_path)
    result = tmp_path / "result"
    judge.archive(result, "20990101", tmp_path, [{"cand": "cand_0", "changed": ["f"]}])
    assert (result / "files/bench/archive/20990101_2.json").exists()
    assert not (result / "files/bench/archive/20990101.json").exists()
