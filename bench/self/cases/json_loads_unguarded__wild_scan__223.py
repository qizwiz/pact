def add(out: Path, bench: Path) -> int:
    rows = json.loads((out / "manifest.json").read_text())
    (bench / "cases").mkdir(parents=True, exist_ok=True)
    man_path = bench / "manifest.json"
    man = json.loads(man_path.read_text()) if man_path.exists() else []
    have = {r["case"] for r in man}
    added = 0
    for r in rows:
        if r["case"] in have or r["label"] not in ("SAFE", "BUG"):
            continue
        src = out / "cases" / r["case"]
        try:
            ast.parse(src.read_text())
        except (SyntaxError, ValueError, OSError):
            continue
        if "/" in r["case"] or ".." in r["case"]:
            continue
        shutil.copy(src, bench / "cases" / r["case"])
        man.append(r)
        added += 1
    man_path.write_text(json.dumps(man, indent=1) + "\n")
    sites = json.loads((out / "sites.json").read_text())
    repos = {s["repo"] for s in sites}
    if (out / "skipped.txt").exists():
        repos |= set((out / "skipped.txt").read_text().split())
    done = bench / "done.txt"
    prev = set(done.read_text().split()) if done.exists() else set()
    done.write_text("\n".join(sorted(prev | repos)) + "\n")
    extra = out / "queue_add.txt"
    if extra.exists():
        q = bench / "queue.txt"
        queued = set(q.read_text().split()) if q.exists() else set()
        new = [
            r.strip()
            for r in extra.read_text().splitlines()
            if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", r.strip())
            and r.strip() not in queued | prev | repos
        ]
        if new:
            with q.open("a") as fh:
                fh.write("\n".join(new) + "\n")
    notice(bench)
    print(f"added {added} case(s) to {bench}")
    return 0
