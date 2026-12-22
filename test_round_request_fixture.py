"""A `request` argument marks pytest's fixture only where its fixture parts are used."""

import textwrap

from .failure_mode import _scan_file_json_loads_unguarded


def _scan(tmp_path, name, src):
    p = tmp_path / name
    p.write_text(textwrap.dedent(src))
    return _scan_file_json_loads_unguarded(str(p))


def test_handler_request_argument_is_not_a_fixture(tmp_path):
    src = """
    import json
    def handle(request, raw):
        return json.loads(raw)
    """
    assert len(_scan(tmp_path, "handler.py", src)) == 1


def test_request_fixture_still_exempt(tmp_path):
    src = """
    import json
    def check_param(request):
        return json.loads(request.param)
    """
    assert _scan(tmp_path, "fixture_use.py", src) == []
