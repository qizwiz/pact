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
