"""bare_except: an equality check that swallows its error in a loop is reported."""

import textwrap

from .failure_mode import _scan_file_bare_except


def _scan(tmp_path, name, src):
    p = tmp_path / name
    p.write_text(textwrap.dedent(src))
    return _scan_file_bare_except(str(p))


def test_equality_in_loop_swallowed(tmp_path):
    src = """
    def dup(items, x):
        for y in items:
            try:
                if y == x:
                    return True
            except Exception:
                continue
        return False
    """
    assert [f.line for f in _scan(tmp_path, "eq_loop.py", src)] == [7]


def test_isinstance_probe_still_quiet(tmp_path):
    src = """
    def is_model(cls, base):
        try:
            if issubclass(cls, base):
                return True
        except Exception:
            pass
        return False
    """
    assert _scan(tmp_path, "probe.py", src) == []
