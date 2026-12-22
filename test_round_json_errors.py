"""json_loads_unguarded: JSONDecodeError under any import path; `with open(...) as f`."""

import textwrap

from .failure_mode import _scan_file_json_loads_unguarded


def _scan(tmp_path, name, src):
    p = tmp_path / name
    p.write_text(textwrap.dedent(src))
    return _scan_file_json_loads_unguarded(str(p))


def test_decode_error_by_any_path_guards(tmp_path):
    src = """
    import json
    from json import JSONDecodeError
    def a(s):
        try:
            return json.loads(s)
        except JSONDecodeError:
            return None
    def b(s):
        try:
            return json.loads(s)
        except (json.decoder.JSONDecodeError, OSError):
            return None
    def c(s):
        try:
            return json.loads(s)
        except KeyError:
            return None
    """
    assert [f.line for f in _scan(tmp_path, "errors.py", src)] == [16]


def test_with_open_of_json_literal_is_own_data(tmp_path):
    src = """
    import json
    def own(d):
        cfg = d / ".meta/config.json"
        with open(cfg) as f:
            return json.loads(f.read())
    def other(path):
        with open(path) as f:
            return json.loads(f.read())
    """
    assert [f.line for f in _scan(tmp_path, "withopen.py", src)] == [9]
