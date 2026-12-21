"""Turn a `choices[0]` finding into a test that fails until the code is fixed.

usage: python -m pact.repro SOURCE.py FUNCTION --out test_file.py   write the test
       python -m pact.repro SOURCE.py FUNCTION --confirm                run it now
       python -m pact.repro SOURCE.py FUNCTION --e2b                    run it in E2B
       python -m pact.repro --bench DIR                                 confirm a bench
       python -m pact.repro --bench DIR --e2b OUT.json                  ... in E2B

Where it runs: writing a test only reads the source. --e2b writes the test and runs
it in a throwaway E2B sandbox with no internet (pact.sandbox), never on this machine. Confirming (--confirm, --bench,
or running the written test) executes the copied function, so do that only in the
customer's own test environment, on their code, during an engagement. pact's own
nightly job never runs code from a scanned repository.

A finding is confirmed when the function, called with an LLM client that returns a
response whose `choices` list is empty, raises IndexError at a `.choices[0]` read.
Everything the function touches is stood in for by `Auto`: attributes, calls,
awaits, `with` blocks and iteration all return more `Auto`, a stream yields one
chunk, and every `.choices` is `[]`. Comparisons are tried both ways (all equal,
none equal), so a branch such as `if status == OK:` is explored on both sides.

The test it writes holds the function's source as found, the stand-in, and one
test that calls the function and expects no IndexError: it fails today and passes
once the read is guarded. Nothing from the scanned repository is imported or run
except that one function, and only with stand-ins.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import sys
import textwrap
import traceback
from pathlib import Path

HARNESS = '''
class Auto:
    """Stands in for anything an LLM-calling function touches; every .choices is []."""

    EQ = False

    def __getattr__(self, name):
        if name == "choices":
            return []
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return Auto()

    def __call__(self, *a, **k):
        return Auto()

    def __getitem__(self, k):
        return Auto()

    def __iter__(self):
        return iter([Auto()])

    def __aiter__(self):
        async def gen():
            yield Auto()

        return gen()

    def __await__(self):
        if False:
            yield
        return Auto()

    def __enter__(self):
        return Auto()

    def __exit__(self, *a):
        return False

    async def __aenter__(self):
        return Auto()

    async def __aexit__(self, *a):
        return False

    def __bool__(self):
        return True

    def __len__(self):
        return 1

    def __eq__(self, other):
        return Auto.EQ

    def __ne__(self, other):
        return not Auto.EQ

    def __hash__(self):
        return 0

    def __str__(self):
        return ""

    def __format__(self, spec):
        return ""

    def __add__(self, o):
        return Auto()

    __radd__ = __add__
    __sub__ = __add__
    __mul__ = __add__
    __truediv__ = __add__

    def __lt__(self, o):
        return False

    __gt__ = __lt__
    __le__ = __lt__
    __ge__ = __lt__

    def __int__(self):
        return 0

    def __float__(self):
        return 0.0


class AutoGlobals(dict):
    def __missing__(self, name):
        import builtins

        if hasattr(builtins, name):
            return getattr(builtins, name)
        return Auto()
'''

_ns: dict = {}
exec(HARNESS, _ns)  # noqa: S102  (our own fixed source)
Auto, AutoGlobals = _ns["Auto"], _ns["AutoGlobals"]
CASE_FILE = "<finding>"


def _function(source: str, name: str | None):
    tree = ast.parse(source)
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            name is None or n.name == name
        ):
            n.decorator_list = []
            return n
    return None


def _drive(result):
    if inspect.iscoroutine(result):
        return asyncio.run(result)
    if inspect.isasyncgen(result):

        async def go():
            return [x async for x in result]

        return asyncio.run(go())
    if inspect.isgenerator(result):
        return list(result)
    return result


def _args(fn_node, fill_defaults: bool):
    a = fn_node.args
    pos = a.posonlyargs + a.args
    n_def = len(a.defaults)
    args = []
    for i, p in enumerate(pos):
        has_default = i >= len(pos) - n_def
        if has_default and not fill_defaults:
            break
        args.append(Auto())
    kwargs = {}
    for k, d in zip(a.kwonlyargs, a.kw_defaults):
        if d is None or fill_defaults:
            kwargs[k.arg] = Auto()
    return args, kwargs


def confirm(source: str, name: str | None = None):
    """(True, line) if some exploration raises IndexError at a .choices[0] read."""
    fn = _function(source, name)
    if fn is None:
        return False, None
    mod = ast.Module(body=[fn], type_ignores=[])
    code = compile(ast.fix_missing_locations(mod), CASE_FILE, "exec")
    lines = source.splitlines()  # the function keeps its original line numbers
    for eq in (False, True):
        for fill in (False, True):
            Auto.EQ = eq
            g = AutoGlobals()
            try:
                exec(code, g)  # noqa: S102  one extracted function, stand-ins only
                f = g[fn.name]
                args, kwargs = _args(fn, fill)
                _drive(f(*args, **kwargs))
            except IndexError as e:
                tb = traceback.extract_tb(e.__traceback__)
                for fr in reversed(tb):
                    if fr.filename == CASE_FILE:
                        text = fr.line or ""
                        if not text:
                            text = (
                                lines[fr.lineno - 1]
                                if 0 < fr.lineno <= len(lines)
                                else ""
                            )
                        if "choices" in text:
                            return True, fr.lineno
                        break
            except BaseException:  # noqa: BLE001  other paths prove nothing here
                pass
            finally:
                Auto.EQ = False
    return False, None


def diagnose(source: str, name: str | None = None) -> dict:
    """confirm(), plus what the other explorations raised (type and line), for reports."""
    ok, line = confirm(source, name)
    other = []
    fn = _function(source, name)
    if fn is not None and not ok:
        mod = ast.Module(body=[fn], type_ignores=[])
        code = compile(ast.fix_missing_locations(mod), CASE_FILE, "exec")
        for eq in (False, True):
            for fill in (False, True):
                Auto.EQ = eq
                g = AutoGlobals()
                try:
                    exec(code, g)  # noqa: S102  one extracted function, stand-ins only
                    args, kwargs = _args(fn, fill)
                    _drive(g[fn.name](*args, **kwargs))
                    other.append("returned")
                except BaseException as e:  # noqa: BLE001  recorded, not raised
                    tb = [
                        f.lineno
                        for f in traceback.extract_tb(e.__traceback__)
                        if f.filename == CASE_FILE
                    ]
                    other.append(f"{type(e).__name__}@{tb[-1] if tb else '-'}")
                finally:
                    Auto.EQ = False
    return {"reproduced": ok, "line": line, "other": sorted(set(other))}


DRIVER = """import json, subprocess, sys
for i in range(N):
    try:
        r = subprocess.run(
            [sys.executable, "repro_one.py", "--one", f"cases/{i}.case"],
            capture_output=True, text=True, timeout=30,
        )
        last = (r.stdout.strip().splitlines() or ["{}"])[-1]
    except subprocess.TimeoutExpired:
        last = json.dumps({"reproduced": False, "other": ["timeout"]})
    print(json.dumps({"i": i, "r": json.loads(last)}), flush=True)
"""


def _e2b_bench(d: Path, out: Path) -> dict:
    """Run diagnose() on every case of bench DIR inside one E2B sandbox, never here."""
    from . import sandbox

    man = json.loads((d / "manifest.json").read_text())
    files = {"repro_one.py": Path(__file__).read_text()}
    for i, c in enumerate(man):
        files[f"cases/{i}.case"] = (d / "cases" / c["case"]).read_text()
    files["driver.py"] = DRIVER.replace("range(N)", f"range({len(man)})")
    r = sandbox.run_files(files, "python driver.py", timeout=1800)
    got = {}
    for line in r.stdout.splitlines():
        try:
            x = json.loads(line)
            got[x["i"]] = x["r"]
        except (ValueError, KeyError, TypeError):
            continue
    res = {"BUG": [0, 0], "SAFE": [0, 0]}
    rows = []
    for i, c in enumerate(man):
        v = got.get(i) or {"reproduced": False, "other": ["no result"]}
        res[c["label"]][0] += int(bool(v.get("reproduced")))
        res[c["label"]][1] += 1
        rows.append(dict(case=c["case"], label=c["label"], **v))
    out.write_text(json.dumps(rows, indent=1) + "\n")
    return {
        "BUG reproduced": res["BUG"],
        "SAFE raising": res["SAFE"],
        "template": r.template,
        "sandbox exit": r.exit_code,
        "stderr tail": r.stderr[-300:],
    }


TEST_TEMPLATE = '''"""Failing test for an unguarded `choices[0]` read.

Source: {where}
The function below is copied unchanged. It is called with stand-ins for everything
it touches, and every response's `choices` list is empty, as an LLM API can return.
Today it raises IndexError at the `choices[0]` read; it passes once that read is
guarded.
"""

import asyncio
import inspect
{harness}

{source}


def _drive(result):
    if inspect.iscoroutine(result):
        return asyncio.run(result)
    if inspect.isasyncgen(result):

        async def go():
            return [x async for x in result]

        return asyncio.run(go())
    if inspect.isgenerator(result):
        return list(result)
    return result


def test_{name}_handles_empty_choices():
    for eq in (False, True):
        Auto.EQ = eq
        try:
            _drive({name}({args}))
        except IndexError as e:
            raise AssertionError(
                "IndexError on an empty choices list: {where}"
            ) from e
        except Exception:  # other failures of the stand-ins say nothing here
            pass
        finally:
            Auto.EQ = False
'''


def write_test(source: str, name: str, where: str, out: Path) -> bool:
    """Write the test without running anything; it explores both comparison modes."""
    fn = _function(source, name)
    if fn is None:
        return False
    fn_src = ast.unparse(fn)
    n_args = len(fn.args.posonlyargs + fn.args.args) - len(fn.args.defaults)
    call_args = ", ".join(["Auto()"] * n_args)
    out.write_text(
        TEST_TEMPLATE.format(
            where=where,
            harness=textwrap.dedent(HARNESS),
            source=fn_src.replace("\n", "\n"),
            name=fn.name,
            args=call_args,
        )
    )
    return True


def bench(d: Path) -> dict:
    man = json.loads((d / "manifest.json").read_text())
    res = {"BUG": [0, 0], "SAFE": [0, 0]}
    rows = []
    for c in man:
        src = (d / "cases" / c["case"]).read_text()
        ok, line = confirm(src)
        res[c["label"]][0] += int(ok)
        res[c["label"]][1] += 1
        rows.append(dict(case=c["case"], label=c["label"], confirmed=ok, line=line))
    return {"BUG confirmed": res["BUG"], "SAFE raising": res["SAFE"], "rows": rows}


def main(argv=None):
    a = argv or sys.argv[1:]
    if a[:1] == ["--one"]:  # inside the sandbox: one case, one JSON line
        print(json.dumps(diagnose(Path(a[1]).read_text())))
        return 0
    if a[:1] == ["--bench"] and "--e2b" in a:
        out = Path(a[a.index("--e2b") + 1])
        print(json.dumps(_e2b_bench(Path(a[1]), out)))
        return 0
    if a and a[0] == "--bench":
        r = bench(Path(a[1]))
        print(json.dumps({k: v for k, v in r.items() if k != "rows"}))
        if len(a) > 2:
            Path(a[2]).write_text(json.dumps(r["rows"], indent=1) + "\n")
        return 0
    src = Path(a[0]).read_text()
    name = a[1] if len(a) > 1 else None
    out = Path(a[a.index("--out") + 1]) if "--out" in a else None
    if out:
        ok = write_test(src, name, f"{a[0]}:{name}", out)
        print("written" if ok else "function not found; no test written")
        return 0 if ok else 1
    if "--e2b" in a:
        from . import sandbox

        import tempfile

        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "test_finding.py"
            if not write_test(src, name, f"{a[0]}:{name}", t):
                print("function not found; nothing run")
                return 1
            r = sandbox.run_pytest(t.read_text())
        print(r.stdout[-2000:])
        print("reproduced" if r.exit_code != 0 else "not reproduced")
        return 0
    if "--confirm" in a:
        print(confirm(src, name))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
