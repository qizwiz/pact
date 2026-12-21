"""Run code that isn't ours in a throwaway E2B sandbox, never on this machine.

Used for the failing tests repro.py writes: each runs in a fresh E2B micro-VM with
its internet access switched off after pytest is installed, and the sandbox is
killed in a finally block. Needs E2B_API_KEY (from the environment or a gitignored
.env) and the `sandbox` extra: pip install "pact[sandbox]".
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class RunResult:
    exit_code: int
    stdout: str
    stderr: str


def _sandbox_cls():
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    if not os.environ.get("E2B_API_KEY", "").startswith("e2b_"):
        raise RuntimeError(
            "E2B_API_KEY is missing or not an API key (keys start with e2b_)"
        )
    from e2b import Sandbox

    return Sandbox


def run_pytest(test_source: str, timeout: int = 300) -> RunResult:
    """Run one pytest file in a fresh sandbox with no internet; kill it afterwards."""
    Sandbox = _sandbox_cls()
    box = Sandbox.create(timeout=timeout)
    try:
        box.commands.run("pip install -q pytest", timeout=180)
        box.update_network({"allow_internet_access": False})
        box.files.write("/home/user/test_finding.py", test_source)
        try:
            r = box.commands.run(
                "cd /home/user && python -m pytest -q -p no:cacheprovider "
                "test_finding.py",
                timeout=timeout,
            )
            return RunResult(r.exit_code, r.stdout, r.stderr)
        except Exception as e:  # the SDK raises on a non-zero exit
            return RunResult(
                getattr(e, "exit_code", 1),
                getattr(e, "stdout", "") or "",
                getattr(e, "stderr", "") or str(e),
            )
    finally:
        box.kill()


def verify() -> bool:
    """E2B's check: create a sandbox, echo, print stdout and exit code, kill it."""
    Sandbox = _sandbox_cls()
    box = Sandbox.create()
    ok = False
    try:
        print("sandbox:", box.sandbox_id)
        r = box.commands.run('echo "hello from e2b"')
        print("stdout:", r.stdout.strip())
        print("exit code:", r.exit_code)
        ok = r.stdout.strip() == "hello from e2b" and r.exit_code == 0
    finally:
        killed = box.kill()
        print("killed:", killed)
    return ok and killed is not False


if __name__ == "__main__":
    raise SystemExit(0 if verify() else 1)
