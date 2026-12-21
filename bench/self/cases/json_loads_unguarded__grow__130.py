def build(out: Path):
    man = json.loads((BASE / "manifest.json").read_text())
    (out / "cases").mkdir(parents=True, exist_ok=True)
    for old in (out / "cases").glob("*.case"):
        old.unlink()
    rows = []
    for c in man:
        if c["family"] != "original":
            continue
        src = (BASE / "cases" / c["case"]).read_text()
        for fam, (label, make, prelude) in OPERATORS.items():
            mod = ast.parse(src)
            a = _Atoms(make)
            mod = a.visit(mod)
            if a.count == 0:
                continue
            mod.body = list(prelude) + mod.body
            ast.fix_missing_locations(mod)
            name = c["case"].replace("__original.case", f"__{fam}.case")
            (out / "cases" / name).write_text(ast.unparse(mod) + "\n")
            rows.append(dict(case=name, seed=c["seed"], family=fam, label=label))
    (out / "manifest.json").write_text(json.dumps(rows, indent=1) + "\n")
    return rows
