def main(argv=None):
    a = argv or sys.argv[1:]
    cands, result = Path(a[0]), Path(a[1])
    today = datetime.date.today().strftime("%Y%m%d")
    night = a[a.index("--night") + 1] if "--night" in a else today
    tests = "--no-tests" not in a
    result.mkdir(parents=True, exist_ok=True)

    nxt = datetime.datetime.strptime(night, "%Y%m%d") + datetime.timedelta(days=1)
    held = Path(tempfile.mkdtemp()) / "held"
    sys.path.insert(0, str(HERE))
    import grow  # noqa: E402

    grow.nightly(held, nxt.strftime("%Y%m%d"), 24)

    cur = _load(REPO / "flow_guard.py")
    rat_path = GROWN / "ratchet.json"
    rat = json.loads(rat_path.read_text()) if rat_path.exists() else {}
    now = {
        "base": score(REPO, HERE / "llm_choices"),
        "grown": right_cases(cur, GROWN),
        "wild": right_cases(cur, WILD),
        "held": right_cases(cur, held),
        "ratchet": set(rat.get("right", [])),
        "wild_ratchet": set(rat.get("wild_right", [])),
    }
    lines = [
        f"# Nightly self-improvement {night}",
        "",
        f"current: bench {now['base'].correct}/{now['base'].total}, "
        f"grown right {len(now['grown'])}, wild right {len(now['wild'])}, "
        f"held-out right {len(now['held'])}",
        "",
    ]
    winners = []
    work = Path(tempfile.mkdtemp())
    for d in sorted(p for p in cands.glob("cand_*") if p.is_dir()):
        files = candidate_files(d)
        if not files:
            notes = [f for f in (d / "rejected.txt", d / "error.txt") if f.exists()]
            why = notes[0].read_text().strip() if notes else "no unprotected changes"
            lines.append(f"- {d.name}: skipped ({why[:200]})")
            continue
        code = {rel: f for rel, f in files.items() if not protected(rel)}
        tree = build_tree(work / d.name / "graded", code)
        reasons, m = judge_one(tree, held, now, tests)
        if not reasons and tests and len(code) < len(files):
            own = build_tree(work / d.name / "own", files)
            r = run_tests(own)
            if r:
                reasons.append("with its own tests and cases: " + r)
        if reasons:
            lines.append(f"- {d.name}: rejected ({'; '.join(reasons)})")
        else:
            lines.append(
                f"- {d.name}: passes (grown right {m['grown']}, wild right {m['wild']}, "
                f"held-out {m['held']}; "
                f"files {sorted(files)})"
            )
            winners.append((m["grown"] + m["wild"], m["held"], d.name, files, m))
    keep, keep_wild = now["grown"], now["wild"]
    if winners:
        winners.sort(key=lambda w: (w[0], w[1]), reverse=True)
        _, _, name, files, m = winners[0]
        keep, keep_wild = m["right"], m["wild_right"]
        for rel, f in files.items():
            dst = result / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dst)
        lines += [
            "",
            f"Kept {name}: grown right {len(now['grown'])} -> {m['grown']}, "
            f"wild right {len(now['wild'])} -> {m['wild']}.",
        ]
    else:
        lines += ["", "No candidate passed; pact stays as it is."]
    (result / "ratchet.json").write_text(
        json.dumps(
            {"night": night, "right": sorted(keep), "wild_right": sorted(keep_wild)},
            indent=1,
        )
        + "\n"
    )
    (result / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0
