"""The E2B sandbox template for pact: E2B's base image with pytest and pact preinstalled.

A sandbox made from it starts ready, so sandbox.run_pytest needs no pip install and can
cut the internet the moment the sandbox exists. Built on GitHub by the "E2B template"
workflow with the E2B_API_KEY secret:

    python e2b_template.py build   # build (or rebuild) the template
    python e2b_template.py smoke   # make a sandbox from it and run a passing and a failing test
"""

from __future__ import annotations

import sys

NAME = "pact-sandbox"
PACT_SOURCE = "git+https://github.com/qizwiz/pact@main"
PACKAGES = ["pytest", PACT_SOURCE]


def template():
    from e2b import Template

    return Template().from_base_image().pip_install(PACKAGES)


def build() -> None:
    from e2b import Template, default_build_logger

    from sandbox import _sandbox_cls

    _sandbox_cls()  # loads .env and checks the key before a build starts
    info = Template.build(
        template(),
        NAME,
        cpu_count=2,
        memory_mb=2048,
        on_build_logs=default_build_logger(),
    )
    print("built:", NAME, getattr(info, "template_id", ""))


def smoke() -> bool:
    from sandbox import run_pytest

    passing = run_pytest(
        "import pact, pytest\n\ndef test_ready():\n    assert pact and pytest\n"
    )
    failing = run_pytest("def test_fails():\n    assert 1 == 2\n")
    print("template:", passing.template)
    print("passing test exit code:", passing.exit_code)
    print("failing test exit code:", failing.exit_code)
    return (
        passing.template == NAME and passing.exit_code == 0 and failing.exit_code != 0
    )


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "smoke"
    if cmd == "build":
        build()
        raise SystemExit(0)
    raise SystemExit(0 if smoke() else 1)
