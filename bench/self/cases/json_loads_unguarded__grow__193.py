def nightly(out: Path, night: str, count: int = 12):
    import random

    rng = random.Random(int(night))
    man_path = out / "manifest.json"
    rows = json.loads(man_path.read_text()) if man_path.exists() else []
    have = {r["case"] for r in rows}
    seeds = [
        c
        for c in json.loads((BASE / "manifest.json").read_text())
        if c["family"] == "original"
    ]
    made = 0
    for k in range(count * 4):
        if made >= count:
            break
        bug = k % 2 == 1
        leaf = rng.choice(SAFE_LEAVES)
        wraps = [rng.choice(SAFE_WRAPS) for _ in range(rng.randint(1, 2))]
        end = rng.choice(BUG_ENDS) if bug else None

        def make(L, leaf=leaf, wraps=wraps, end=end):
            Ls, G = ast.unparse(L), _ga(L)
            E = leaf.format(L=Ls, G=G)
            for w in wraps:
                E = w.format(E=E)
            if end:
                E = end.format(E=E, L=Ls)
            return _e(E)

        c = rng.choice(seeds)
        tree = _Atoms(make).visit(ast.parse((BASE / "cases" / c["case"]).read_text()))
        tree.body = list(HELPER_SAFE) + tree.body
        ast.fix_missing_locations(tree)
        fam = f"night-{night}-{'mutate' if bug else 'safe'}"
        name = c["case"].replace("__original.case", f"__{fam}~{k}.case")
        if name in have:
            continue
        (out / "cases").mkdir(parents=True, exist_ok=True)
        (out / "cases" / name).write_text(ast.unparse(tree) + "\n")
        rows.append(
            dict(
                case=name,
                seed=c["seed"],
                family=fam,
                label="BUG" if bug else "SAFE",
                recipe=dict(leaf=leaf, wraps=wraps, end=end),
            )
        )
        made += 1
    man_path.write_text(json.dumps(rows, indent=1) + "\n")
    return made
