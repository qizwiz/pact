def _run(self, script: str) -> dict:
        """Run a Z3 script string and return the parsed JSON result."""
        import json
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False, encoding="utf-8"
        ) as f:
            f.write(script)
            path = f.name
        try:
            result = subprocess.run(
                [sys.executable, path],
                capture_output=True,
                text=True,
                timeout=15,
            )
            for line in reversed(result.stdout.strip().splitlines()):
                if line.strip().startswith("{"):
                    return json.loads(line.strip())
            raise AssertionError(
                f"No JSON output from Z3 script.\nstdout: {result.stdout}\nstderr: {result.stderr}"
            )
        finally:
            Path(path).unlink(missing_ok=True)
