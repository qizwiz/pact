def _run_hypothesis_test(test_src: str) -> dict:
    """Execute Hypothesis test in a subprocess, parse JSON output."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", delete=False, encoding="utf-8"
    ) as f:
        f.write(test_src)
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
        stderr = result.stderr.strip()

        if not stdout:
            return {
                "status": "error",
                "counterexample": None,
                "explanation": f"Hypothesis test produced no output. stderr: {stderr[:300]}",
            }

        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    pass

        return {
            "status": "error",
            "counterexample": None,
            "explanation": f"Could not parse Hypothesis output: {stdout[:200]}",
        }
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "counterexample": None,
            "explanation": f"Hypothesis test timed out after {_SUBPROCESS_TIMEOUT}s",
        }
    except Exception as exc:
        return {
            "status": "error",
            "counterexample": None,
            "explanation": f"Subprocess error: {exc}",
        }
    finally:
        Path(script_path).unlink(missing_ok=True)
