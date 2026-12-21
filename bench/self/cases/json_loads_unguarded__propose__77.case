def failing(benches, root: Path, limit: int = 8):
    fg_path = root / "flow_guard.py"
    spec = importlib.util.spec_from_file_location("_fg_now", fg_path)
    fg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fg)
    if isinstance(benches, Path):
        benches = [benches]
    rows = []
    for bench in benches:
        if (bench / "manifest.json").exists():
            for c in json.loads((bench / "manifest.json").read_text()):
                rows.append((bench, c))
    bad = []
    for bench, c in rows:
        src = (bench / "cases" / c["case"]).read_text()
        flagged = any(r["status"] == "unsafe" for r in fg.check_source(src))
        if flagged != (c["label"] == "BUG"):
            bad.append((c, src))
    # spread the examples across families
    bad.sort(key=lambda x: x[0]["family"])
    picked, seen = [], {}
    for c, src in bad:
        if seen.get(c["family"], 0) < 2:
            picked.append((c, src))
            seen[c["family"]] = seen.get(c["family"], 0) + 1
    return picked[:limit], len(bad)
