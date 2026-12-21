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
