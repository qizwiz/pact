def run_pact(root: Path) -> list[dict]:
    out = subprocess.run(
        [sys.executable, "-m", root.name, "--json", root.name],
        cwd=root.parent,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if out.returncode not in (0, 1) or not out.stdout.strip():
        raise SystemExit(f"pact failed: {out.stderr[-500:]}")
    return json.loads(out.stdout)
