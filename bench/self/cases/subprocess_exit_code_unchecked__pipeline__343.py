def _run_tlc(tla_path: Path, cfg_path: Path, timeout: int = 60) -> dict:
    import subprocess

    jar = _find_tlc_jar()
    if jar is None:
        return {
            "status": "unknown",
            "output": "tla2tools.jar not found — download to docs/tla/",
        }
    try:
        proc = subprocess.run(
            [
                "java",
                "-jar",
                str(jar),
                "-config",
                str(cfg_path),
                "-workers",
                "1",
                str(tla_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        output = proc.stdout + proc.stderr
        if "Model checking completed. No error has been found." in output:
            return {"status": "verified", "output": output}
        error_lines = [
            ln for ln in output.splitlines() if "violated" in ln or "Error:" in ln
        ]
        if error_lines:
            return {"status": "violated", "output": "\n".join(error_lines[:5])}
        return {"status": "unknown", "output": output[-500:]}
    except subprocess.TimeoutExpired:
        return {"status": "unknown", "output": "TLC timed out after 60s"}
    except FileNotFoundError:
        return {"status": "unknown", "output": "java not found in PATH"}
