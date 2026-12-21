def verdicts(out: Path) -> int:
    groups = json.loads((out / "groups.json").read_text())
    res, cases = [], out / "cases"
    cases.mkdir(parents=True, exist_ok=True)
    manifest = []
    for gi, g in enumerate(groups):
        d = out / "groups" / f"g{gi}"
        va, vb = _verdict(d / "answer_a.md"), _verdict(d / "answer_b.md")
        agreed = va[0] if va and vb and va[0] == vb[0] and va[0] != "UNSURE" else None
        res.append(
            dict(
                group=gi, check=g["check"], where=g["where"], a=va, b=vb, verdict=agreed
            )
        )
        if agreed is None:
            continue
        for m in g["members"]:
            path = Path(m["file"])
            name = re.sub(
                r"[^A-Za-z0-9_.-]+", "_", f"{g['check']}__{path.stem}__{m['line']}"
            )
            (cases / f"{name}.py").write_text(function_source(path, m["line"]) + "\n")
            manifest.append(
                dict(
                    case=f"{name}.py",
                    check=g["check"],
                    label="FLAG" if agreed == "REAL" else "QUIET",
                    reason=va[1],
                    source=f"{path.name}:{m['line']}",
                )
            )
    (out / "verdicts.json").write_text(json.dumps(res, indent=1) + "\n")
    (cases / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    n = sum(1 for r in res if r["verdict"])
    print(f"{n} of {len(res)} group(s) settled; {len(manifest)} labelled case(s)")
    return 0
