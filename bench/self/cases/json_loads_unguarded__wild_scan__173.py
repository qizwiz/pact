def merge(out: Path) -> int:
    sites = {s["case"]: s for s in json.loads((out / "sites.json").read_text())}
    a = read_triage(out / "triage_a.tsv")
    b = read_triage(out / "triage_b.tsv")
    rows, dis = [], []
    for case, s in sites.items():
        la, lb = a.get(case), b.get(case)
        if la and lb and la[0] == lb[0]:
            rows.append(
                dict(
                    case=case,
                    label=la[0],
                    family="wild-" + s["repo"].split("/")[1],
                    source=f"{s['repo']}@{s['commit'][:12]}:{s['path']}:{s['line']}",
                    licence=s["licence"],
                    reason=la[1],
                )
            )
        else:
            dis.append(f"{case}\t{la[0] if la else '-'}\t{lb[0] if lb else '-'}")
            (out / "cases" / case).unlink(missing_ok=True)
    (out / "manifest.json").write_text(json.dumps(rows, indent=1) + "\n")
    (out / "disagreed.tsv").write_text("\n".join(dis) + ("\n" if dis else ""))
    print(f"agreed {len(rows)} of {len(sites)}; dropped {len(dis)}")
    return 0
