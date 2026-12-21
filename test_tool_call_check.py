"""llm_tool_call_unvalidated: model-chosen tool calls reaching dangerous operations."""

import textwrap

from .failure_mode import _scan_file_llm_tool_call


def _flags(tmp_path, src):
    f = tmp_path / "m.py"
    f.write_text(textwrap.dedent(src))
    _scan_file_llm_tool_call.cache_clear()
    return [e.call for e in _scan_file_llm_tool_call(str(f))]


def test_path_traversal_to_import_is_flagged(tmp_path):
    src = """
    def handle(tool_call):
        name = tool_call.function.name
        path = os.path.join("tools", name, "handler.py")
        spec = importlib.util.spec_from_file_location(name, path)
        return spec
    """
    calls = _flags(tmp_path, src)
    assert "os.path.join" in calls
    assert "importlib.util.spec_from_file_location" in calls


def test_shell_and_eval_are_flagged(tmp_path):
    src = """
    def run(call):
        args = json.loads(call.function.arguments)
        subprocess.run(args["cmd"], shell=True)
        return eval(args["expr"])
    """
    assert set(_flags(tmp_path, src)) == {"subprocess.run", "eval"}


def test_allowlist_and_registry_are_quiet(tmp_path):
    src = """
    def run(call, tools):
        cmd = json.loads(call.function.arguments)["cmd"]
        if cmd not in ALLOWED:
            return None
        subprocess.run([cmd])
        fn = tools.get(call.function.name)
        return fn(**json.loads(call.function.arguments)) if fn else None
    """
    assert _flags(tmp_path, src) == []


def test_sandbox_executor_is_not_sql(tmp_path):
    src = """
    def run(call, executor):
        code = json.loads(call.function.arguments)["code"]
        return executor.execute(code=code)
    """
    assert _flags(tmp_path, src) == []
