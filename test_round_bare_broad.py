"""bare_except: BaseException and `continue` swallow errors as `pass` does."""

import textwrap

from .failure_mode import _scan_file_bare_except


def _scan(tmp_path, name, src):
    p = tmp_path / name
    p.write_text(textwrap.dedent(src))
    return _scan_file_bare_except(str(p))


def test_base_exception_pass_and_continue_reported(tmp_path):
    src = """
    def close(items):
        try:
            items.close()
        except BaseException:
            pass
    def load(paths):
        for p in paths:
            try:
                p.read_text()
            except Exception:
                continue
    """
    assert [f.line for f in _scan(tmp_path, "swallow.py", src)] == [5, 11]


def test_handled_and_last_resort_not_reported(tmp_path):
    src = """
    import logging
    def a(items):
        for x in items:
            try:
                x.run()
            except BaseException:
                logging.exception("run failed")
                continue
    def b(conn):
        try:
            conn.send()
        except OSError:
            try:
                conn.close()
            except BaseException:
                pass
            raise
    """
    assert _scan(tmp_path, "handled.py", src) == []
