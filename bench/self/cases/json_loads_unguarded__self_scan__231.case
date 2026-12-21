def prompts(out: Path) -> int:
    intent = _intent_module()
    groups = json.loads((out / "groups.json").read_text())
    for gi, g in enumerate(groups):
        parts, seen = [], set()
        for m in g["members"]:
            path = Path(m["file"])
            body = function_source(path, m["line"])
            parts.append(
                f"### Member {path.name}:{m['line']} (its result is {m['use']} "
                f"after the call)\n```python\n{body[:4000]}\n```"
            )
            if path not in seen:
                seen.add(path)
                src = path.read_text()
                farm = intent._extract_intent_signals(src, path)
                try:
                    hist = intent._extract_git_log(path)
                except Exception:  # history is a bonus, not required
                    hist = ""
                parts.append(
                    f"### Intent farmed for {path.name}\n{farm[:3000]}\n"
                    f"Git history:\n{(hist or '(none)')[:1500]}"
                )
        d = out / "groups" / f"g{gi}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "prompt.md").write_text(
            PROMPT.format(
                check=g["check"],
                missing=g["members"][0]["missing"][:300],
                template=g["template"][:600],
                members="\n\n".join(parts),
            )
        )
    print(f"{len(groups)} prompt(s) in {out / 'groups'}")
    return 0
