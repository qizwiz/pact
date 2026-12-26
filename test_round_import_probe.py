"""bare_except: an import under a catch-all handler is not a probe."""

import textwrap

from .failure_mode import _scan_file_bare_except


def test_import_under_catch_all_reported(tmp_path):
    p = tmp_path / "imp.py"
    p.write_text(textwrap.dedent("""
            def load_plugins():
                try:
                    import app.plugins.builtin
                except Exception:
                    pass
            def optional():
                try:
                    import yaml
                except ImportError:
                    pass
            """))
    assert [f.line for f in _scan_file_bare_except(str(p))] == [5]
