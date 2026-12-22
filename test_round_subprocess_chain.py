"""subprocess_exit_code_unchecked: output chained off the call and then tested."""

import textwrap

from .failure_mode import _scan_file_subprocess_exit_code


def test_chained_stdout_tested_is_read(tmp_path):
    p = tmp_path / "chain.py"
    p.write_text(textwrap.dedent("""
            import subprocess
            def branch_ok():
                branch = subprocess.run(
                    ["git", "branch"], capture_output=True, text=True
                ).stdout.strip()
                if branch != "main":
                    raise SystemExit(1)
            def unused():
                out = subprocess.run(["git", "status"], capture_output=True).stdout
                return out
            """))
    assert [f.line for f in _scan_file_subprocess_exit_code(str(p))] == [10]
