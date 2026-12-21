def notice(bench: Path) -> None:
    man = json.loads((bench / "manifest.json").read_text())
    by = {}
    for r in man:
        repo, rest = r["source"].split("@", 1)
        by.setdefault((repo, rest.split(":", 1)[0], r["licence"]), 0)
        by[(repo, rest.split(":", 1)[0], r["licence"])] += 1
    lines = [
        "# Third-party code in bench/wild",
        "",
        "Each case is one function copied unchanged from the repository and commit",
        "below, under that repository's licence. Labels were added by two independent",
        "reads (see LABELING.md); the code itself is the original authors'.",
        "",
    ]
    for (repo, commit, lic), n in sorted(by.items()):
        lines.append(f"- https://github.com/{repo} at {commit}, {lic}: {n} function(s)")
    (bench / "NOTICE.md").write_text("\n".join(lines) + "\n")
