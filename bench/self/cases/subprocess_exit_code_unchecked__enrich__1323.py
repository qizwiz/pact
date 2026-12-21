def _fetch_spec_branches(
    root: Path,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """
    Look for ADR / spec documents in remote branches whose names suggest
    architecture, spec, or docs work (e.g. fork/docs/*, adr/*, spec/*).
    Returns (spec_docs, adr_docs) as lists of (ref:path, content).
    """
    spec_docs: list[tuple[str, str]] = []
    adr_docs: list[tuple[str, str]] = []

    try:
        result = subprocess.run(
            ["git", "branch", "-r"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        branches = [b.strip() for b in result.stdout.splitlines() if b.strip()]
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return spec_docs, adr_docs

    _SPEC_PATTERNS = re.compile(
        r"(fork/docs|adr|spec|design|rfc|architecture|decision)", re.IGNORECASE
    )
    candidate_branches = [b for b in branches if _SPEC_PATTERNS.search(b)]

    for branch in candidate_branches[:10]:  # cap to avoid runaway
        try:
            ls = subprocess.run(
                ["git", "ls-tree", "-r", "--name-only", branch],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            for filepath in ls.stdout.splitlines():
                filepath = filepath.strip()
                if not filepath:
                    continue
                ext = Path(filepath).suffix.lower()
                if ext not in _DOC_EXTENSIONS:
                    continue
                try:
                    show = subprocess.run(
                        ["git", "show", f"{branch}:{filepath}"],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    content = show.stdout[:_MAX_DOC_CHARS]
                    if not content.strip():
                        continue
                    ref_key = f"{branch}:{filepath}"
                    stem = Path(filepath).stem.upper()
                    parts_upper = [p.upper() for p in Path(filepath).parts]
                    is_adr = (
                        "ADR" in stem
                        or "DECISION" in stem
                        or "ARCHITECTURE" in stem
                        or any(p in ("ADR", "ADRS", "DECISIONS") for p in parts_upper)
                        or "SPEC" in stem
                    )
                    if is_adr:
                        adr_docs.append((ref_key, content))
                    else:
                        spec_docs.append((ref_key, content))
                except (subprocess.TimeoutExpired, FileNotFoundError):
                    continue
        except (subprocess.TimeoutExpired, FileNotFoundError):
            continue

    return spec_docs, adr_docs
