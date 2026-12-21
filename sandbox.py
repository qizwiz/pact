"""Run code that isn't ours in a throwaway E2B sandbox, never on this machine.

Used for the failing tests repro.py writes: each runs in a fresh E2B micro-VM made
from the pact-sandbox template (pytest and pact preinstalled, see e2b_template.py),
with its internet access switched off, and the sandbox is killed in a finally block.
If the template can't be used, it falls back to E2B's base image and installs pytest
before cutting the internet. Needs E2B_API_KEY (from the environment or a gitignored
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
    template: str = ""


TEMPLATE = os.environ.get("PACT_E2B_TEMPLATE", "pact-sandbox")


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
    used = TEMPLATE
    try:
        box = Sandbox.create(template=TEMPLATE, timeout=timeout)
    except Exception:  # template missing or not built yet: use the base image
        used = "base"
        box = Sandbox.create(timeout=timeout)
    try:
        if used == "base":
            box.commands.run("pip install -q pytest", timeout=180)
        box.update_network({"allow_internet_access": False})
        box.files.write("/home/user/test_finding.py", test_source)
        try:
            r = box.commands.run(
                "cd /home/user && python -m pytest -q -p no:cacheprovider "
                "test_finding.py",
                timeout=timeout,
            )
            return RunResult(r.exit_code, r.stdout, r.stderr, used)
        except Exception as e:  # the SDK raises on a non-zero exit
            return RunResult(
                getattr(e, "exit_code", 1),
                getattr(e, "stdout", "") or "",
                getattr(e, "stderr", "") or str(e),
                used,
            )
    finally:
        box.kill()


def run_files(files: dict[str, str], cmd: str, timeout: int = 900) -> RunResult:
    """Write FILES under /home/user/work in one sandbox with no internet, run CMD there."""
    Sandbox = _sandbox_cls()
    used = TEMPLATE
    try:
        box = Sandbox.create(template=TEMPLATE, timeout=timeout + 60)
    except Exception:  # template missing: base image, nothing extra needed
        used = "base"
        box = Sandbox.create(timeout=timeout + 60)
    try:
        box.update_network({"allow_internet_access": False})
        for path, text in files.items():
            box.files.write(f"/home/user/work/{path}", text)
        try:
            r = box.commands.run(f"cd /home/user/work && {cmd}", timeout=timeout)
            return RunResult(r.exit_code, r.stdout, r.stderr, used)
        except Exception as e:  # the SDK raises on a non-zero exit
            return RunResult(
                getattr(e, "exit_code", 1),
                getattr(e, "stdout", "") or "",
                getattr(e, "stderr", "") or str(e),
                used,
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
