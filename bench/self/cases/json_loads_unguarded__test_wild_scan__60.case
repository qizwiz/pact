def test_extract_merge_add(tmp_path):
    d = _repo(tmp_path, MIT)
    out = tmp_path / "out"
    assert ws.extract("o/r", d, out) == 0
    sites = json.loads((out / "sites.json").read_text())
    assert sorted(s["func"] for s in sites) == ["bug", "safe"]  # tests/ skipped
    by = {s["func"]: s["case"] for s in sites}
    (out / "triage_a.tsv").write_text(
        f"{by['safe']}\tSAFE\tguarded\n{by['bug']}\tBUG\tunguarded\n"
    )
    (out / "triage_b.tsv").write_text(
        f"{by['safe']}\tSAFE\tguarded\n{by['bug']}\tUNSURE\t?\n"
    )
    ws.merge(out)
    man = json.loads((out / "manifest.json").read_text())
    assert [r["case"] for r in man] == [by["safe"]]  # only the agreed label is kept
    bench = tmp_path / "wild"
    bench.mkdir()
    (bench / "queue.txt").write_text("o/r\nx/y\n")
    (out / "queue_add.txt").write_text("a/b\nnot a repo\n")
    ws.add(out, bench)
    assert (bench / "cases" / by["safe"]).exists()
    assert "o/r" in (bench / "done.txt").read_text()
    assert ws.next_repo(bench) == "x/y"
    assert "a/b" in (bench / "queue.txt").read_text()
    assert "MIT" in (bench / "NOTICE.md").read_text()
