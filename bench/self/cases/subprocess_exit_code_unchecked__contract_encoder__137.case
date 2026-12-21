def _run_z3_script(script: str) -> dict:
    """Execute Z3 script in a subprocess, return parsed JSON output."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", delete=False, encoding="utf-8"
    ) as f:
        f.write(script)
        script_path = f.name

    try:
        result = subprocess.run(
            [sys.executable, script_path],
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT,
            check=False,
        )
        stdout = result.stdout.strip()
        if not stdout:
            stderr = result.stderr.strip()[:500]
            return {
                "status": "unknown",
                "counterexample": None,
                "explanation": f"Z3 script produced no output. stderr: {stderr}",
            }
        # Find the JSON line (last non-empty line)
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    pass
        return {
            "status": "unknown",
            "counterexample": None,
            "explanation": f"Z3 script output not parseable: {stdout[:200]}",
        }
    except subprocess.TimeoutExpired:
        return {
            "status": "unknown",
            "counterexample": None,
            "explanation": f"Z3 script timed out after {_SUBPROCESS_TIMEOUT}s",
        }
    except Exception as exc:
        return {
            "status": "unknown",
            "counterexample": None,
            "explanation": f"Z3 subprocess error: {exc}",
        }
    finally:
        Path(script_path).unlink(missing_ok=True)
