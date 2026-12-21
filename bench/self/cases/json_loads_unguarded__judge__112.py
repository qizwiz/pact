def right_cases(fg, bench: Path) -> set[str]:
    if not (bench / "manifest.json").exists():
        return set()
    man = json.loads((bench / "manifest.json").read_text())
    ok = set()
    for c in man:
        try:
            src = (bench / "cases" / c["case"]).read_text()
            flagged = any(r["status"] == "unsafe" for r in fg.check_source(src))
        except Exception:
            continue
        if flagged == (c["label"] == "BUG"):
            ok.add(c["case"])
    return ok
