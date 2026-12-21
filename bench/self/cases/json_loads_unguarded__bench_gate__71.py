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
