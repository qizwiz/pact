"""json_loads_unguarded: module aliases, and files the program addresses by name."""

import textwrap

from .failure_mode import _scan_file_json_loads_unguarded


def _scan(tmp_path, name, src):
    p = tmp_path / name
    p.write_text(textwrap.dedent(src))
    return _scan_file_json_loads_unguarded(str(p))


def test_alias_and_from_import_are_scanned(tmp_path):
    src = """
    import json as _json
    from json import loads
    def a(line):
        return _json.loads(line)
    def b(line):
        return loads(line)
    """
    assert len(_scan(tmp_path, "aliases.py", src)) == 2


def test_loop_over_json_glob_is_own_data(tmp_path):
    src = """
    import json
    def collect(d):
        return [json.loads(p.read_text()) for p in d.glob("*.json")]
    def one(d):
        for p in sorted(d.glob("*.json")):
            yield json.loads(p.read_bytes())
    """
    assert _scan(tmp_path, "globs.py", src) == []


def test_helper_given_json_name_is_own_data_but_url_is_not(tmp_path):
    src = """
    import json
    def local(repo):
        text = branch_file(repo, "main", "versions.json")
        return json.loads(text)
    def remote():
        text = fetch("https://example.com/versions.json")
        return json.loads(text)
    """
    found = _scan(tmp_path, "helpers.py", src)
    assert [f.line for f in found] == [8]
