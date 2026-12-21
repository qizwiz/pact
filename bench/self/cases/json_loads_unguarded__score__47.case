def score_cases():
    man = json.loads((HERE / "manifest.json").read_text())
    print(
        "| checker | "
        + " | ".join(FAMS)
        + " | all |\n"
        + "|---" * (len(FAMS) + 2)
        + "|"
    )
    with tempfile.TemporaryDirectory() as td:
        paths = {}
        for c in man:
            p = Path(td) / (c["case"][:-5] + ".py")
            p.write_text((HERE / "cases" / c["case"]).read_text())
            paths[c["case"]] = p
        for name, chk in CHECKERS.items():
            res = {}
            for c in man:
                flagged = bool(chk(paths[c["case"]]))
                ok = flagged if c["label"] == "BUG" else not flagged
                res.setdefault(c["family"], []).append(ok)
            tot = sum(sum(v) for v in res.values())
            n = sum(len(v) for v in res.values())
            cells = " | ".join(f"{sum(res[f])}/{len(res[f])}" for f in FAMS)
            print(f"| {name} | {cells} | {tot}/{n} |")
