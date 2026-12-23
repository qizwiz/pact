"""Comparing against a literal is still a probe; comparing two objects is not."""

import textwrap

from .failure_mode import _scan_file_bare_except


def test_literal_comparison_is_probe(tmp_path):
    p = tmp_path / "lit.py"
    p.write_text(textwrap.dedent("""
            def kind(obj):
                try:
                    if obj.kind == "chat":
                        return True
                except Exception:
                    pass
                return False
            """))
    assert _scan_file_bare_except(str(p)) == []
