bare_except: importing a top-level name (`import yaml`) stays a probe for an optional package, but a dotted path (`import app.plugins.builtin`) names the project's own module, whose import errors are bugs, so it is reported.

=== FILE: failure_mode.py ===
```python
"""
FailureMode — declarative constraint objects for pact.

A FailureMode defines a class of bug: what facts trigger it, what Z3 asserts
about those facts, and what message to show when violated.

This is the plugin layer. New constraint classes are new FailureMode instances —
no code changes to the checker. The LLM authors FailureModes; Z3 verifies them.

Inspired by ~/src/z3_spelunking/formal_failure_analysis.py.
"""

from __future__ import annotations

import ast as pyast
import functools
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

try:
    from z3 import (  # noqa: F401
        BoolVal,
        Solver,
        sat,
        unsat,
        Bool,
        And,
        Or,
        Not,
        Implies,
    )

    _HAS_Z3 = True
except ImportError:
    _HAS_Z3 = False

from .encoder import check_model_create
from .extractor import CallSite, FunctionManifest, ModelManifest


@dataclass
class FailureEvidence:
    """Concrete evidence of a FailureMode violation at a specific site."""

    mode_name: str
    file: str
    line: int
    call: str
    message: str
    missing: list[str] = field(default_factory=list)
    context: str = "failure_mode"
    spec_id: str | None = None

    def __str__(self) -> str:
        spec = f"  [spec: {self.spec_id}]" if self.spec_id else ""
        return f"{self.file}:{self.line}  [{self.mode_name}]  {self.call}  — {self.message}{spec}"


# ---------------------------------------------------------------------------
# The FailureMode type
# ---------------------------------------------------------------------------


@dataclass
class FailureMode:
    """
    Declarative specification of a constraint class.

    Parameters
    ----------
    name:
        Short identifier, e.g. "required_field_missing".
    description:
        Human-readable explanation of what this catches.
    check:
        Callable(call_site, models, functions) → list[FailureEvidence].
        Pure function — no side effects. Called once per call site.
    file_check:
        Optional Callable(file_path) → list[FailureEvidence].
        File-level scan independent of call sites. Used for modes that need
        to catch patterns in files that may have no outgoing calls (e.g. a
        module that only defines functions with mutable defaults).
        Results are deduplicated with `check` results in check_codebase().
    """

    name: str
    description: str
    check: Callable[
        [CallSite, dict[str, ModelManifest], dict[str, FunctionManifest]],
        list[FailureEvidence],
    ]
    file_check: Optional[Callable[[str], list[FailureEvidence]]] = None


# ---------------------------------------------------------------------------
# Built-in FailureModes
# (these replace the hardcoded checks in encoder.py — encoder.py stays for
#  direct use; failure_mode.py is the extensible plugin layer on top)
# ---------------------------------------------------------------------------


def _z3_missing(required: list[str], provided: set[str]) -> list[str]:
    return [f for f in required if f not in provided]


# --- 1. Universal model constraint check (presence + range + choices + max_length) ---


def _check_model_constraints(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    if not call.is_create_call or not call.model_name:
        return []
    model = models.get(call.model_name)
    if not model:
        return []
    violations = check_model_create(call, model)
    return [
        FailureEvidence(
            mode_name="model_constraint",
            file=v.file,
            line=v.line,
            call=v.call,
            message="; ".join(v.missing),
            missing=v.missing,
        )
        for v in violations
    ]


REQUIRED_FIELD_MISSING = FailureMode(
    name="model_constraint",
    description=(
        "Model.objects.create() violates one or more field constraints: "
        "presence, choices, max_length, integer range."
    ),
    check=_check_model_constraints,
)


# --- 2. Optional dereference — x.attr where x may be None -----------------
# Extracted from the AST: detects `x.something` where x is assigned from a
# call that returns Optional (common Django patterns: .first(), .get_or_none(),
# dict.get(), os.environ.get()).

_OPTIONAL_SOURCES = frozenset(
    {
        "first",
        "last",
        "get_or_none",
        "filter().first",
        "get",
        "environ.get",
        "os.environ.get",
    }
)


_OPTIONAL_RETURNING = frozenset({"first", "last", "get_or_none", "one_or_none", "get"})
_SAFE_CHECKS = frozenset({"is None", "is not None", "if not", "if "})


def _chain_has_objects(node) -> bool:
    """Return True if 'objects' appears anywhere in a method-call chain.

    Django ORM querysets always flow through Model.objects; pandas groupby
    chains and SQLAlchemy queries don't. Used to distinguish .first()/.last()
    that may return None (Django ORM) from ones that can't (pandas, etc.).
    """
    import ast as _ast_inner

    while True:
        if isinstance(node, _ast_inner.Attribute):
            if node.attr == "objects":
                return True
            node = node.value
        elif isinstance(node, _ast_inner.Call):
            node = node.func
        else:
            return False


def _body_has_early_exit(body: list) -> bool:
    """Return True if body's last statement (or any top-level statement) is an early exit."""
    import ast as _ast

    _exits = (_ast.Return, _ast.Raise, _ast.Continue, _ast.Break)
    return any(isinstance(stmt, _exits) for stmt in body)


def _ast_name_ids(node) -> set[str]:
    """Return the set of Name.id values that appear anywhere in node's AST subtree.

    Used by guard-detection visitors instead of substring matching on unparsed
    source, which can produce false positives for short variable names (e.g.
    ``"r" in "response.choices"`` is True even though ``r`` is not guarded).
    """
    import ast as _ast

    return {n.id for n in _ast.walk(node) if isinstance(n, _ast.Name)}


def _vars_none_tested(test, optional_vars: dict) -> list:
    """Extract variable names from an if-test that are checked for None-ness.

    Handles: `x is None`, `not x`, and Or chains like `x is None or y is None`.
    Returns names that are in optional_vars.
    """
    import ast as _ast

    found = []

    def _check_node(node):
        if (
            isinstance(node, _ast.Compare)
            and isinstance(node.left, _ast.Name)
            and node.left.id in optional_vars
            and len(node.ops) == 1
            and isinstance(node.ops[0], (_ast.Is, _ast.IsNot))
            and len(node.comparators) == 1
            and isinstance(node.comparators[0], _ast.Constant)
            and node.comparators[0].value is None
        ):
            found.append(node.left.id)
        elif (
            isinstance(node, _ast.UnaryOp)
            and isinstance(node.op, _ast.Not)
            and isinstance(node.operand, _ast.Name)
            and node.operand.id in optional_vars
        ):
            found.append(node.operand.id)
        elif isinstance(node, _ast.BoolOp) and isinstance(node.op, (_ast.Or, _ast.And)):
            for value in node.values:
                _check_node(value)

    _check_node(test)
    return found


@functools.lru_cache(maxsize=None)
def _scan_file_optional_deref(path: str) -> list[FailureEvidence]:
    """
    File-level scan: find variables assigned from .first()/.last() etc
    that are then attribute-accessed without a None guard in between.
    Uses the AST control flow visitor from ast_z3_analysis lineage.
    """
    import ast as _ast
    from pathlib import Path as _Path

    try:
        source = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    evidence = []

    class _Visitor(_ast.NodeVisitor):
        def __init__(self):
            # var_name -> line where it was assigned from optional source
            self.optional_vars: dict[str, int] = {}
            self.guarded: set[str] = set()
            # (key_name, container_name) pairs where `key in container` was tested
            # — inside such blocks, container.get(key) is non-optional
            self._membership_checked: set[tuple[str, str]] = set()

        def _enter_scope(self):
            """Save and reset optional_vars at function/class boundaries."""
            saved = (
                dict(self.optional_vars),
                set(self.guarded),
                set(self._membership_checked),
            )
            self.optional_vars = {}
            self.guarded = set()
            self._membership_checked = set()
            return saved

        def _exit_scope(self, saved):
            self.optional_vars, self.guarded, self._membership_checked = saved

        def visit_FunctionDef(self, node):
            saved = self._enter_scope()
            self.generic_visit(node)
            self._exit_scope(saved)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node):
            saved = self._enter_scope()
            self.generic_visit(node)
            self._exit_scope(saved)

        def visit_Assign(self, node):
            # Visit the RHS *before* updating optional_vars so that uses of
            # the variable inside its own assignment expression (e.g.
            # `x = d.get(x.split(".")[-1], x)`) are not mis-flagged.
            self.generic_visit(node)
            # A reassignment to ANY source clears the optional tracking for
            # this variable. If the new source turns out to be optional, the
            # checks below will re-add it. This prevents stale optional_vars
            # entries after patterns like `data = await fetch_one_video(...)`.
            if (
                len(node.targets) == 1
                and isinstance(node.targets[0], _ast.Name)
                and node.targets[0].id in self.optional_vars
            ):
                del self.optional_vars[node.targets[0].id]
                self.guarded.discard(node.targets[0].id)
            if (
                len(node.targets) == 1
                and isinstance(node.targets[0], _ast.Name)
                and isinstance(node.value, _ast.Call)
                and isinstance(node.value.func, _ast.Attribute)
                and node.value.func.attr in _OPTIONAL_RETURNING
            ):
                call_args = node.value.args
                if node.value.func.attr in (
                    "first",
                    "last",
                    "get_or_none",
                    "one_or_none",
                ):
                    recv = node.value.func.value
                    # Django ORM .first()/.last() on plain queryset: Model.objects.first()
                    # — the only case that legitimately returns None. Everything else
                    # (pandas groupby.first(), SQLAlchemy .first(), etc.) does not.
                    if not _chain_has_objects(recv):
                        return
                if node.value.func.attr == "get":
                    # Django ORM: raises DoesNotExist, never returns None.
                    recv = node.value.func.value
                    # Direct: Model.objects.get(...)
                    if isinstance(recv, _ast.Attribute) and recv.attr == "objects":
                        return
                    # Chained queryset: Model.objects.select_related(...).get(...),
                    # .filter().get(), .prefetch_related(...).get(), etc.
                    # dict.get() is never called on a chained method result.
                    if isinstance(recv, _ast.Call):
                        return
                    # Zero-arg .get() — dict.get() requires at least one positional
                    # arg (the key); a bare .get() call is a custom class method
                    # (e.g. Twisted DeferredQueue.get(), stats collector .get()).
                    if not call_args and not node.value.keywords:
                        return
                    # Django ORM queryset.get(**kwargs) — no positional args, only
                    # keyword field lookups like .get(pk=1) or .get(user=user).
                    # dict.get() ALWAYS takes a positional key; kwargs-only means ORM.
                    if not call_args and node.value.keywords:
                        return
                    # .get(key, non-None-default) — return type is str, not Optional
                    if len(call_args) >= 2 and not (
                        isinstance(call_args[1], _ast.Constant)
                        and call_args[1].value is None
                    ):
                        return
                    # .get(key, default=non-None-value) — keyword default (e.g.
                    # xml_element.get("attr", default="fallback")) is also non-Optional
                    for kw in node.value.keywords:
                        if kw.arg == "default" and not (
                            isinstance(kw.value, _ast.Constant)
                            and kw.value.value is None
                        ):
                            return
                    # HTTP client .get(url, headers=..., timeout=...) — kwargs that
                    # dict.get() never has are a definitive indicator of an HTTP call.
                    _HTTP_KWARGS = frozenset(
                        {
                            "headers",
                            "params",
                            "timeout",
                            "verify",
                            "auth",
                            "json",
                            "data",
                            "cookies",
                            "stream",
                            "proxies",
                            "cert",
                            "allow_redirects",
                            "follow_redirects",
                        }
                    )
                    kw_names = {kw.arg for kw in node.value.keywords}
                    if kw_names & _HTTP_KWARGS:
                        return
                    # HTTP client .get(url_var) — first arg named like a URL
                    _URL_VAR_NAMES = frozenset(
                        {
                            "url",
                            "URL",
                            "uri",
                            "URI",
                            "endpoint",
                            "base_url",
                            "href",
                            "path",
                            "route",
                        }
                    )
                    if (
                        len(call_args) >= 1
                        and isinstance(call_args[0], _ast.Name)
                        and call_args[0].id in _URL_VAR_NAMES
                    ):
                        return
                    # HTTP client .get("http(s)://...") or .get("/url/...")
                    if (
                        len(call_args) >= 1
                        and isinstance(call_args[0], _ast.Constant)
                        and isinstance(call_args[0].value, str)
                        and (
                            call_args[0].value.startswith("/")
                            or "://" in call_args[0].value
                        )
                    ):
                        return
                    # HTTP client .get(f"/{path}") or .get(f"https://...") — f-string URL
                    if len(call_args) >= 1 and isinstance(call_args[0], _ast.JoinedStr):
                        first_part = (
                            call_args[0].values[0] if call_args[0].values else None
                        )
                        if (
                            isinstance(first_part, _ast.Constant)
                            and isinstance(first_part.value, str)
                            and (
                                first_part.value.startswith("/")
                                or "://" in first_part.value
                            )
                        ):
                            return
                    # HTTP client .get("/path?" + params) — string concat where
                    # the leftmost literal looks like a URL path or absolute URL.
                    if len(call_args) >= 1 and isinstance(call_args[0], _ast.BinOp):
                        left = call_args[0].left
                        while isinstance(left, _ast.BinOp):
                            left = left.left
                        if (
                            isinstance(left, _ast.Constant)
                            and isinstance(left.value, str)
                            and (left.value.startswith("/") or "://" in left.value)
                        ):
                            return
                        # self.url_prefix + '/workers' — rightmost component is a
                        # URL path segment even when leftmost is a variable (e.g.
                        # Tornado AsyncHTTPTestCase.get(self.url_prefix + '/path')).
                        right = call_args[0].right
                        while isinstance(right, _ast.BinOp):
                            right = right.right
                        if (
                            isinstance(right, _ast.Constant)
                            and isinstance(right.value, str)
                            and right.value.startswith("/")
                        ):
                            return
                    # Known HTTP client receiver names: requests.get(), session.get(),
                    # self.client.get() (Django test client), async_client.get(), etc.
                    _HTTP_CLIENTS = frozenset(
                        {
                            "requests",
                            "httpx",
                            "session",
                            "_session",
                            "client",
                            "http_client",
                            "http_session",
                            "req_session",
                            "async_client",
                            "r",
                            "s",
                            # `self.get(url)` is always a method call (e.g. Tornado
                            # test case), never a plain dict lookup.
                            "self",
                        }
                    )
                    recv = node.value.func.value
                    if (
                        isinstance(recv, _ast.Name)
                        and recv.id.lstrip("_") in _HTTP_CLIENTS
                    ):
                        return
                    # self.client.get(), self.async_client.get(), self.__session.get()
                    # — attribute chain; strip leading underscores for private attrs.
                    if (
                        isinstance(recv, _ast.Attribute)
                        and recv.attr.lstrip("_") in _HTTP_CLIENTS
                    ):
                        return
                    # self.client.collections.get() — grandparent is a known HTTP/API
                    # client (e.g. Weaviate client.collections.get(), FastAPI test
                    # client.app.get()).  Two-level chains on a client namespace are
                    # never plain dict lookups.
                    if (
                        isinstance(recv, _ast.Attribute)
                        and isinstance(recv.value, _ast.Attribute)
                        and recv.value.attr.lstrip("_") in _HTTP_CLIENTS
                    ):
                        return
                    # client.containers.get() — Docker SDK / plain client variable
                    # at the root: recv is Attribute(value=Name('client'), attr='containers')
                    # so recv.value is a bare Name, not an Attribute.
                    if (
                        isinstance(recv, _ast.Attribute)
                        and isinstance(recv.value, _ast.Name)
                        and recv.value.id.lstrip("_") in _HTTP_CLIENTS
                    ):
                        return
                    # PascalCase bare receiver — class method, not a dict lookup.
                    # e.g. Moon.get(observer), RouterConfig.get(key), KernelRegistry.get(k)
                    # ALL_CAPS constants (MODELS, DB_POOL) are excluded since they may be dicts.
                    if (
                        isinstance(recv, _ast.Name)
                        and len(recv.id) >= 2
                        and recv.id[0].isupper()
                        and not recv.id.isupper()
                    ):
                        return
                    # Custom class .get(non_string_key) — not a dict lookup; skip.
                    # dict.get() keys are almost always string literals or string
                    # variables (name, key, attr_name, etc.). A non-string constant
                    # key (int, bool) or a variable whose name doesn't suggest a
                    # string key (e.g. ctx, id, idx, num) indicates a custom class
                    # .get() method and should not be treated as nullable.
                    if len(call_args) >= 1:
                        key_arg = call_args[0]
                        if isinstance(key_arg, _ast.Constant) and not isinstance(
                            key_arg.value, str
                        ):
                            return  # non-string constant key → custom class
                        if isinstance(key_arg, _ast.Name) and key_arg.id in (
                            "ctx",
                            "context",
                            "id",
                            "idx",
                            "num",
                            "index",
                            "i",
                            "n",
                            "node",
                            "obj",
                            "ref",
                            "ptr",
                            "handle",
                            "fd",
                        ):
                            return  # integer-semantics variable name → custom class
                # `if key in container: val = container.get(key)` — the membership
                # check guarantees the key exists, so .get() returns non-None.
                if node.value.func.attr == "get" and len(call_args) >= 1:
                    recv = node.value.func.value
                    key_arg = call_args[0]
                    if (
                        isinstance(recv, _ast.Name)
                        and isinstance(key_arg, _ast.Name)
                        and (key_arg.id, recv.id) in self._membership_checked
                    ):
                        return
                self.optional_vars[node.targets[0].id] = node.lineno
                self.guarded.discard(node.targets[0].id)

        def visit_If(self, node):
            # If the test references an optional var, mark it guarded
            _test_names = _ast_name_ids(node.test)
            for var in list(self.optional_vars):
                if var in _test_names:
                    self.guarded.add(var)
            # Detect `if key in container:` — inside the body, container.get(key)
            # is non-optional because the membership check guarantees the key exists.
            _in_check: tuple[str, str] | None = None
            _test = node.test
            if (
                isinstance(_test, _ast.Compare)
                and len(_test.ops) == 1
                and isinstance(_test.ops[0], _ast.In)
                and len(_test.comparators) == 1
                and isinstance(_test.left, _ast.Name)
                and isinstance(_test.comparators[0], _ast.Name)
            ):
                _in_check = (_test.left.id, _test.comparators[0].id)
                self._membership_checked.add(_in_check)
            self.generic_visit(node)
            if _in_check is not None:
                self._membership_checked.discard(_in_check)
            # Early-exit guard: if the if body always exits (return/raise/continue/break),
            # variables checked for None in the condition are permanently non-None afterward.
            # e.g. `if x is None or x.get(...) is None: continue` — x is guarded after.
            if _body_has_early_exit(node.body):
                for var in _vars_none_tested(node.test, self.optional_vars):
                    self.guarded.add(var)

        def visit_Assert(self, node):
            # `assert x is not None` — permanently guards x in this scope.
            _test_names = _ast_name_ids(node.test)
            for var in list(self.optional_vars):
                if var in _test_names:
                    self.guarded.add(var)
            self.generic_visit(node)

        def visit_BoolOp(self, node):
            if isinstance(node.op, _ast.Or):
                # `x is None or x.attr` — left side is a null guard; right side
                # is only evaluated when left is False (x is not None).
                # Also handles `not x or x.attr` (not x → x is falsy/None).
                first = node.values[0]
                or_guarded: set[str] = set()
                if (
                    isinstance(first, _ast.Compare)
                    and isinstance(first.left, _ast.Name)
                    and len(first.ops) == 1
                    and isinstance(first.ops[0], _ast.Is)
                    and len(first.comparators) == 1
                    and isinstance(first.comparators[0], _ast.Constant)
                    and first.comparators[0].value is None
                    and first.left.id in self.optional_vars
                ):
                    or_guarded.add(first.left.id)
                elif (
                    isinstance(first, _ast.UnaryOp)
                    and isinstance(first.op, _ast.Not)
                    and isinstance(first.operand, _ast.Name)
                    and first.operand.id in self.optional_vars
                ):
                    or_guarded.add(first.operand.id)
                self.visit(first)
                for var in or_guarded:
                    self.guarded.add(var)
                for value in node.values[1:]:
                    self.visit(value)
                self.guarded -= or_guarded
                return
            if not isinstance(node.op, _ast.And):
                self.generic_visit(node)
                return
            # `x and x.attr` — each value is evaluated only when all preceding
            # values are truthy. If an optional_var appears as a bare Name, it's
            # guarded within subsequent values of the same And chain.
            # `isinstance(x, T) and x.attr` — isinstance acts as a type guard,
            # guaranteeing x is non-None (and of type T) in subsequent operands.
            newly_guarded: set[str] = set()
            for value in node.values:
                self.visit(value)
                if (
                    isinstance(value, _ast.Name)
                    and value.id in self.optional_vars
                    and value.id not in self.guarded
                ):
                    self.guarded.add(value.id)
                    newly_guarded.add(value.id)
                elif (
                    isinstance(value, _ast.Call)
                    and isinstance(value.func, _ast.Name)
                    and value.func.id == "isinstance"
                    and value.args
                    and isinstance(value.args[0], _ast.Name)
                    and value.args[0].id in self.optional_vars
                    and value.args[0].id not in self.guarded
                ):
                    # isinstance(x, T) implies x is not None
                    self.guarded.add(value.args[0].id)
                    newly_guarded.add(value.args[0].id)
            self.guarded -= newly_guarded

        def visit_IfExp(self, node):
            # Ternary: body if test else orelse.
            # Variables referenced in the test are guarded within the body branch.
            # E.g. `request.user if request else None` — `request` is safe in body.
            self.visit(node.test)
            test_src = _ast.unparse(node.test) if hasattr(_ast, "unparse") else ""
            newly_guarded: set[str] = set()
            for var in list(self.optional_vars):
                if var in test_src and var not in self.guarded:
                    self.guarded.add(var)
                    newly_guarded.add(var)
            self.visit(node.body)
            self.guarded -= newly_guarded
            self.visit(node.orelse)
            # Do NOT call generic_visit — all children handled above.

        def visit_Attribute(self, node):
            # var.something — flag if var is unguarded optional
            if (
                isinstance(node.value, _ast.Name)
                and node.value.id in self.optional_vars
                and node.value.id not in self.guarded
            ):
                var = node.value.id
                assign_line = self.optional_vars[var]
                evidence.append(
                    FailureEvidence(
                        mode_name="optional_dereference",
                        file=path,
                        line=node.lineno,
                        call=f"{var}.{node.attr}",
                        message=(
                            f"'{var}' assigned from optional source at line {assign_line} "
                            f"but used without None check"
                        ),
                    )
                )
            self.generic_visit(node)

    _Visitor().visit(tree)
    return evidence


def _check_optional_deref(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    # Test files: .first()/.get() without null checks is normal test-assertion
    # style; failures are caught by the test runner, not silent production crashes.
    if _is_test_file(call.file):
        return []
    return _scan_file_optional_deref(call.file)


OPTIONAL_DEREF = FailureMode(
    name="optional_dereference",
    description=(
        "Attribute access on a value that may be None (e.g. from .first(), "
        "dict.get(), os.environ.get()). Will raise AttributeError at runtime."
    ),
    check=_check_optional_deref,
)


# --- 3. Missing required function argument ---------------------------------


def _check_required_arg(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    if call.is_create_call:
        return []
    # *args or **kwargs spreads mean we cannot statically determine coverage.
    if call.has_var_args or call.has_var_kwargs:
        return []
    # If the callee name is locally reassigned (e.g. run = lambda: ...) the
    # function index holds a different definition — skip to avoid FPs.
    if call.callee_is_local:
        return []
    func = functions.get(call.callee_name)
    if not func or not func.required_args:
        return []
    # pytest fixtures are called by the framework with injected dependencies.
    # Calling a fixture name in test code invokes the fixture's return value
    # (often a factory), not the fixture function itself.
    if func.is_pytest_fixture:
        return []
    # Click/Typer CLI commands: the decorator replaces the function so that
    # calling main() with no args reads from sys.argv. Not a missing-arg bug.
    if func.is_click_command:
        return []
    # Session-injection decorators (@with_session, @db_session, etc.): the
    # decorator prepends the DB session at runtime; callers correctly omit it.
    if func.is_session_injected:
        return []
    # `if __name__ == "__main__": main()` — entry point call, args come from
    # the runtime / argparse inside the function body, not the call site.
    if call.is_in_main_block:
        return []
    # Only non-kwonly required args can be covered by positional args.
    # Enumerate positional-only required args separately so a kwonly arg at
    # index i is never falsely marked covered because positional_count > i.
    positional_required = [a for a in func.required_args if not a.kwonly]
    # For method calls (obj.foo(args)), the receiver is implicit and not
    # counted in positional_count, but a module-level function with the same
    # name has 'self' (or equivalent first param) as an explicit required arg.
    # Add 1 so the receiver is treated as positionally covered.
    #
    # Numba/Bodo @intrinsic functions follow the same pattern: their first
    # parameter is `typingctx` (or `cgctx` / `ctx`), auto-injected by the
    # framework.  Callers within JIT impl() bodies never pass it explicitly.
    # Bodo uses "ctx" and "typingcontext" as aliases for the same parameter.
    _NUMBA_CTX_PARAMS = frozenset(
        {"typingctx", "typingcontext", "cgctx", "context", "ctx"}
    )
    is_numba_intrinsic = bool(
        positional_required
        and positional_required[0].name in _NUMBA_CTX_PARAMS
        and not call.is_method_call
    )
    effective_positional = call.positional_count + (
        1 if (call.is_method_call or is_numba_intrinsic) else 0
    )
    positional_covered = {
        arg.name
        for i, arg in enumerate(positional_required)
        if i < effective_positional
    }
    provided = call.provided_kwargs | positional_covered
    missing = _z3_missing([a.name for a in func.required_args], provided)
    if missing:
        return [
            FailureEvidence(
                mode_name="required_arg_missing",
                file=call.file,
                line=call.line,
                call=call.callee_name,
                message=f"missing required arg(s): {', '.join(missing)}",
                missing=missing,
            )
        ]
    return []


REQUIRED_ARG_MISSING = FailureMode(
    name="required_arg_missing",
    description=(
        "Function called without all required positional arguments. "
        "Will raise TypeError at runtime."
    ),
    check=_check_required_arg,
)


# --- 4. Bare except that swallows all exceptions ---------------------------
# Detects `except:` or `except Exception: pass` — silent failure patterns.


_PROBE_BUILTINS: frozenset[str] = frozenset(
    {"issubclass", "isinstance", "getattr", "hasattr", "type", "vars", "dir"}
)
_PROBE_INSPECT_ATTRS: frozenset[str] = frozenset(
    {
        "getdoc",
        "isfunction",
        "ismethod",
        "isclass",
        "ismodule",
        "isbuiltin",
        "signature",
        "getmembers",
    }
)


def _is_probe_expr(expr: object) -> bool:
    """Return True if expr is a pure introspection expression (no side effects)."""
    import ast as _ast

    if expr is None or isinstance(expr, (_ast.Name, _ast.Attribute, _ast.Constant)):
        return True
    if isinstance(expr, _ast.Call):
        func = expr.func
        if isinstance(func, _ast.Name) and func.id in _PROBE_BUILTINS:
            return True
        if isinstance(func, _ast.Attribute) and func.attr in _PROBE_INSPECT_ATTRS:
            return True
        return False
    if isinstance(expr, _ast.Compare):
        # `a is b` can't raise; `a == b` runs a.__eq__, which can, unless one side
        # is a literal the comparison is against.
        sides = [expr.left, *expr.comparators]
        if not all(_is_probe_expr(c) for c in sides):
            return False
        return all(isinstance(op, (_ast.Is, _ast.IsNot)) for op in expr.ops) or any(
            isinstance(c, _ast.Constant) for c in sides
        )
    if isinstance(expr, _ast.BoolOp):
        return all(_is_probe_expr(v) for v in expr.values)
    return False


def _is_probe_stmt(stmt: object) -> bool:
    """Return True if stmt is a pure introspection statement — no observable mutations."""
    import ast as _ast

    if isinstance(stmt, _ast.Return):
        # Only constant returns (True/False/None) are probe stmts — returning
        # obj.attr or a computed value may fail and would be swallowed.
        return stmt.value is None or isinstance(stmt.value, _ast.Constant)
    if isinstance(stmt, _ast.If):
        return (
            _is_probe_expr(stmt.test)
            and all(_is_probe_stmt(s) for s in stmt.body)
            and all(_is_probe_stmt(s) for s in stmt.orelse)
        )
    if isinstance(stmt, _ast.Import):
        # `import yaml`: a defensive check for an optional top-level package. A dotted
        # path (`import app.plugins.builtin`) names the project's own module, whose
        # import errors are bugs, so it is not a probe.
        return all("." not in a.name for a in stmt.names)
    if isinstance(stmt, _ast.ImportFrom):
        return stmt.level == 0 and stmt.module is not None and "." not in stmt.module
    return False


# ---------------------------------------------------------------------------
# Shared context for the "unchecked" checks: what a finding's own function does
# with the value afterwards. Learned from pact's findings on its own code, settled
# against each module's stated intent (bench/self).
# ---------------------------------------------------------------------------


def _parent_map(tree: pyast.AST) -> dict:
    parents: dict = {}
    for node in pyast.walk(tree):
        for child in pyast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _enclosing_function(node, parents):
    cur = node
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, (pyast.FunctionDef, pyast.AsyncFunctionDef)):
            return cur
    return None


def _in_test_function(node, parents) -> bool:
    """A test expects to crash on bad data: that is how it fails."""
    fn = _enclosing_function(node, parents)
    while fn is not None:
        if fn.name.startswith("test_"):
            return True
        fn = _enclosing_function(fn, parents)
    return False


def _names_in(expr) -> set:
    return {n.id for n in pyast.walk(expr) if isinstance(n, pyast.Name)}


def _assigned_values(fn) -> dict:
    """name -> list of expressions assigned to it in fn (simple `x = ...` only)."""
    out: dict = {}
    for n in pyast.walk(fn):
        if isinstance(n, pyast.Assign):
            for t in n.targets:
                if isinstance(t, pyast.Name):
                    out.setdefault(t.id, []).append(n.value)
        elif isinstance(n, pyast.AnnAssign) and isinstance(n.target, pyast.Name):
            if n.value is not None:
                out.setdefault(n.target.id, []).append(n.value)
    return out


def _reads_outcome_after(fn, name: str, line: int) -> bool:
    """After `line`, fn reads name.returncode (or .poll()), or tests the command's
    output (name.stdout / .stderr, or a value built from them) in a condition:
    an if, while, assert or conditional expression. Only returning or printing the
    output is not a test of it."""
    derived = {name}
    changed = True
    while changed:
        changed = False
        for n in pyast.walk(fn):
            if isinstance(n, pyast.Assign) and getattr(n, "lineno", 0) > line:
                if _mentions_output(n.value, derived) or (
                    _names_in(n.value) & (derived - {name})
                ):
                    for t in n.targets:
                        if isinstance(t, pyast.Name) and t.id not in derived:
                            derived.add(t.id)
                            changed = True
    for n in pyast.walk(fn):
        if getattr(n, "lineno", 0) <= line:
            continue
        if (
            isinstance(n, pyast.Attribute)
            and n.attr in ("returncode", "poll")
            and isinstance(n.value, pyast.Name)
            and n.value.id == name
        ):
            return True
        test = None
        if isinstance(n, (pyast.If, pyast.While, pyast.IfExp)):
            test = n.test
        elif isinstance(n, pyast.Assert):
            test = n.test
        if test is not None and (
            _mentions_output(test, derived) or (_names_in(test) & (derived - {name}))
        ):
            return True
    return False


def _mentions_output(expr, names) -> bool:
    return any(
        isinstance(n, pyast.Attribute)
        and n.attr in ("stdout", "stderr")
        and isinstance(n.value, pyast.Name)
        and n.value.id in names
        for n in pyast.walk(expr)
    )


def _chained_output_tested(fn, call, parents) -> bool:
    """`x = subprocess.run(...).stdout.strip()` and x (or a value built from it) is
    then tested in a condition: the outcome is read from the output."""
    up = parents.get(call)
    if not (isinstance(up, pyast.Attribute) and up.attr in ("stdout", "stderr")):
        return False
    node = up
    while isinstance(parents.get(node), (pyast.Attribute, pyast.Call)):
        node = parents[node]
    owner = parents.get(node)
    if not (isinstance(owner, pyast.Assign) and owner.value is node):
        return False
    derived = {t.id for t in owner.targets if isinstance(t, pyast.Name)}
    line = call.lineno
    changed = True
    while changed:
        changed = False
        for n in pyast.walk(fn):
            if (
                isinstance(n, pyast.Assign)
                and getattr(n, "lineno", 0) > line
                and _names_in(n.value) & derived
            ):
                for t in n.targets:
                    if isinstance(t, pyast.Name) and t.id not in derived:
                        derived.add(t.id)
                        changed = True
    for n in pyast.walk(fn):
        if getattr(n, "lineno", 0) <= line:
            continue
        if isinstance(n, (pyast.If, pyast.While, pyast.IfExp, pyast.Assert)):
            if _names_in(n.test) & derived:
                return True
    return False


def _exit_code_read(fn, call, stmt, parents) -> bool:
    """The call's exit code is read: subprocess.run(...).returncode directly, a
    result stored on an attribute (self.proc = ...) whose .returncode/.poll()/.wait()
    the function reads later, or Popen objects built in a comprehension that a later
    loop waits on with the value used."""
    up = parents.get(call)
    if isinstance(up, pyast.Attribute) and up.attr in ("returncode", "poll", "wait"):
        return True
    line = call.lineno
    if (
        isinstance(stmt, pyast.Assign)
        and stmt.value is call
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], pyast.Attribute)
    ):
        key = pyast.unparse(stmt.targets[0])
        for n in pyast.walk(fn):
            if (
                getattr(n, "lineno", 0) > line
                and isinstance(n, pyast.Attribute)
                and n.attr in ("returncode", "poll", "wait")
                and pyast.unparse(n.value) == key
            ):
                return True
    comp = up
    if isinstance(comp, (pyast.ListComp, pyast.GeneratorExp)) and comp.elt is call:
        owner = parents.get(comp)
        if isinstance(owner, pyast.Assign) and owner.value is comp:
            held = {t.id for t in owner.targets if isinstance(t, pyast.Name)}
            for loop in pyast.walk(fn):
                if not isinstance(loop, pyast.For) or loop.lineno <= line:
                    continue
                if not (_names_in(loop.iter) & held):
                    continue
                each = {
                    t.id for t in pyast.walk(loop.target) if isinstance(t, pyast.Name)
                }
                for n in pyast.walk(loop):
                    if (
                        isinstance(n, pyast.Call)
                        and isinstance(n.func, pyast.Attribute)
                        and n.func.attr in ("wait", "poll")
                        and isinstance(n.func.value, pyast.Name)
                        and n.func.value.id in each
                        and not isinstance(parents.get(n), pyast.Expr)
                    ):
                        return True
    return False


def _checks_output_file_after(fn, call, line: int) -> bool:
    """The command is told about a path (directly or through a value built from it)
    and the function tests that path with .exists() afterwards: success is read
    from the file the command writes, not from its exit code."""
    values = _assigned_values(fn)
    reach = _names_in(call)
    for name in list(reach):
        for v in values.get(name, []):
            reach |= _names_in(v)
    for n in pyast.walk(fn):
        if getattr(n, "lineno", 0) <= line or not isinstance(n, pyast.Call):
            continue
        f = n.func
        if (
            isinstance(f, pyast.Attribute)
            and f.attr == "exists"
            and isinstance(f.value, pyast.Name)
            and f.value.id in reach
        ):
            return True
        if (
            isinstance(f, pyast.Attribute)
            and f.attr == "exists"
            and pyast.unparse(f.value) == "os.path"
            and n.args
            and isinstance(n.args[0], pyast.Name)
            and n.args[0].id in reach
        ):
            return True
    return False


def _loop_sources(fn) -> dict:
    """name -> iterables it is bound to by a for loop or comprehension in fn, and
    `with open(path) as f`: f -> open(path)."""
    out: dict = {}
    for n in pyast.walk(fn):
        if isinstance(n, (pyast.For, pyast.AsyncFor, pyast.comprehension)):
            for t in pyast.walk(n.target):
                if isinstance(t, pyast.Name):
                    out.setdefault(t.id, []).append(n.iter)
        elif isinstance(n, (pyast.With, pyast.AsyncWith)):
            for item in n.items:
                if isinstance(item.optional_vars, pyast.Name):
                    out.setdefault(item.optional_vars.id, []).append(item.context_expr)
    return out


def _json_literal_arg(call) -> bool:
    """A call given a local .json file name literally (not a URL)."""
    return any(
        isinstance(a, pyast.Constant)
        and isinstance(a.value, str)
        and a.value.endswith((".json", ".jsonl"))
        and "://" not in a.value
        for a in call.args
    )


def _json_literal_path(expr, values) -> bool:
    """expr (or what its names were assigned) names a .json/.jsonl file literally."""
    todo, seen = [expr], set()
    while todo:
        e = todo.pop()
        for n in pyast.walk(e):
            if (
                isinstance(n, pyast.Constant)
                and isinstance(n.value, str)
                and n.value.endswith((".json", ".jsonl"))
            ):
                return True
            if isinstance(n, pyast.Name) and n.id not in seen:
                seen.add(n.id)
                todo.extend(values.get(n.id, []))
    return False


def _json_source_is_own(arg, fn, line: int) -> bool:
    """The text json.loads parses is the program's own data: a .json file it
    addresses by name, or the stdout of a command whose exit code it checked
    before parsing."""
    if fn is None:
        return False
    values = _assigned_values(fn)
    for k, v in _loop_sources(fn).items():
        values.setdefault(k, []).extend(v)
    if (
        isinstance(arg, pyast.Call)
        and isinstance(arg.func, pyast.Attribute)
        and arg.func.attr in ("read_text", "read", "read_bytes")
        and _json_literal_path(arg.func.value, values)
    ):
        return True
    # text = helper(..., "versions.json"): a helper that reads the named file
    if isinstance(arg, pyast.Name) and values.get(arg.id):
        if all(
            isinstance(v, pyast.Call)
            and not isinstance(v.func, pyast.Attribute)
            and _json_literal_arg(v)
            for v in values[arg.id]
        ):
            return True
    if (
        isinstance(arg, pyast.Attribute)
        and arg.attr == "stdout"
        and isinstance(arg.value, pyast.Name)
    ):
        name = arg.value.id
        for n in pyast.walk(fn):
            if (
                isinstance(n, pyast.Attribute)
                and n.attr == "returncode"
                and isinstance(n.value, pyast.Name)
                and n.value.id == name
                and getattr(n, "lineno", 10**9) < line
            ):
                return True
    return False


_BROAD_EXCEPTIONS = frozenset({"Exception", "BaseException"})


def _catches_everything(t) -> bool:
    """`Exception` or `BaseException`."""
    if isinstance(t, pyast.Name):
        return t.id in _BROAD_EXCEPTIONS
    return False


@functools.lru_cache(maxsize=None)
def _scan_file_bare_except(path: str) -> list[FailureEvidence]:
    """File-level scan for bare except: and silent except Exception: pass."""
    import ast as _ast
    from pathlib import Path as _Path

    try:
        source = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    # Build parent map for context-aware exclusions
    parent_map: dict[int, object] = {}
    for node in _ast.walk(tree):
        for child in _ast.iter_child_nodes(node):  # type: ignore[arg-type]
            parent_map[id(child)] = node

    node_parents = _parent_map(tree)
    source_lines = source.splitlines()
    evidence = []
    for node in _ast.walk(tree):
        if not isinstance(node, _ast.ExceptHandler):
            continue
        # Respect # noqa / # pragma: no cover — developer has explicitly suppressed
        line_idx = node.lineno - 1
        if 0 <= line_idx < len(source_lines) and (
            "# noqa" in source_lines[line_idx]
            or "# pragma: no cover" in source_lines[line_idx]
        ):
            continue
        if node.type is None:
            # bare `except:` — catches KeyboardInterrupt, SystemExit, everything
            # Exception: `except: raise` is a pure re-raise — nothing is swallowed
            body = node.body
            if (
                len(body) == 1
                and isinstance(body[0], _ast.Raise)
                and body[0].exc is None
            ):
                continue
            evidence.append(
                FailureEvidence(
                    mode_name="bare_except",
                    file=path,
                    line=node.lineno,
                    call="except:",
                    message="bare `except:` catches all exceptions including KeyboardInterrupt",
                )
            )
        elif _catches_everything(node.type):
            # `except Exception: pass`, `except BaseException: ...` or, in a loop,
            # `except Exception: continue`: the error is dropped and nothing is done
            body = node.body
            is_silent = len(body) == 1 and (
                isinstance(body[0], (_ast.Pass, _ast.Continue))
                or (
                    isinstance(body[0], _ast.Expr)
                    and isinstance(body[0].value, _ast.Constant)
                    and body[0].value.value is ...
                )
            )
            if not is_silent:
                continue
            # A test that swallows an exception and then asserts is checking a
            # fallback on purpose.
            if _in_test_function(node, node_parents):
                continue
            # ADR-011 exclusion 1: nested last-resort handler.
            # `except Exception: pass` inside another except body is an intentional
            # "last-resort" fallback — the outer handler already guards the error path.
            try_node = parent_map.get(id(node))
            try_parent = parent_map.get(id(try_node)) if try_node is not None else None
            if isinstance(try_parent, _ast.ExceptHandler):
                continue
            # ADR-011 exclusion 2: probing try/except-as-control-flow.
            # Short try blocks (≤3 stmts) that only contain pure introspection
            # expressions (issubclass, isinstance, getattr, hasattr, inspect.*)
            # use exceptions as flow control — not as error suppression.
            if isinstance(try_node, _ast.Try):
                try_body = try_node.body
                if len(try_body) <= 3 and all(_is_probe_stmt(s) for s in try_body):
                    continue
            evidence.append(
                FailureEvidence(
                    mode_name="bare_except",
                    file=path,
                    line=node.lineno,
                    call="except Exception: pass",
                    message="`except Exception: pass` silently swallows all errors",
                )
            )
    return evidence


def _check_bare_except(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_bare_except(call.file)


BARE_EXCEPT = FailureMode(
    name="bare_except",
    description=(
        "Bare `except:` or `except Exception: pass` silently swallows all errors. "
        "Makes bugs invisible."
    ),
    check=_check_bare_except,
    file_check=_scan_file_bare_except,
)


# --- 5. save() without update_fields ---------------------------------------
# Django model .save() without update_fields re-writes every column,
# clobbering concurrent partial updates.

_SAFE_SAVE_RECEIVER_KINDS = frozenset(
    {
        "form",  # Django ModelForm.save() — intentional full save
        "serializer",  # DRF serializer.save()
        "fs",  # FileSystemStorage
        "storage",  # Django storage backend
        "file",  # file-like object
        "input",  # allauth pattern: self.input is always a form
        "store",  # Django session/cache store (SessionBase subclass) — not an ORM model
    }
)


@functools.lru_cache(maxsize=None)
def _file_imports_django(path: str) -> bool:
    """Return True if the file contains a Django import."""
    try:
        from pathlib import Path as _Path

        src = _Path(path).read_text(encoding="utf-8", errors="replace")
        return "from django" in src or "import django" in src
    except OSError:
        return False


@functools.lru_cache(maxsize=None)
def _new_object_save_lines(path: str) -> frozenset:
    """Return set of line numbers where .save() is on a freshly-constructed object.

    A name is "freshly constructed" when it was last assigned via a constructor
    call — `x = SomeModel(...)` — not fetched from the DB (.get, .first, etc).
    These are INSERT operations; update_fields does not apply.
    """
    import ast as _ast
    from pathlib import Path as _Path

    try:
        src = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(src, filename=path)
    except (OSError, SyntaxError):
        return frozenset()

    # ORM fetch call names — result is an existing DB row, not a new object
    _ORM_FETCH = frozenset(
        {
            "get",
            "first",
            "last",
            "latest",
            "earliest",
            "create",
            "get_or_create",
            "update_or_create",
            "bulk_create",
            "all",
            "filter",
            "exclude",
            "select_related",
            "prefetch_related",
        }
    )

    def _is_constructor_call(node: _ast.expr) -> bool:
        """True if node is a Call whose function looks like a class constructor."""
        if not isinstance(node, _ast.Call):
            return False
        func = node.func
        # SomeClass(...) — bare name starting with uppercase
        if isinstance(func, _ast.Name):
            return func.id[:1].isupper()
        # module.SomeClass(...) or self.SomeClass(...)
        if isinstance(func, _ast.Attribute):
            # Exclude ORM chained calls: Model.objects.get(), qs.filter().first()
            if func.attr in _ORM_FETCH:
                return False
            return func.attr[:1].isupper()
        return False

    new_obj_save_lines: set[int] = set()

    for func_node in _ast.walk(tree):
        if not isinstance(func_node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            continue
        # Map name → True if last assignment was a constructor call
        constructed: dict[str, bool] = {}
        for stmt in _ast.walk(func_node):
            # Track assignments: x = SomeModel(...)
            if isinstance(stmt, _ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, _ast.Name):
                        constructed[target.id] = _is_constructor_call(stmt.value)
            elif isinstance(stmt, (_ast.AnnAssign,)):
                if isinstance(stmt.target, _ast.Name) and stmt.value is not None:
                    constructed[stmt.target.id] = _is_constructor_call(stmt.value)
            # Detect name.save() or self.name.save()
            elif isinstance(stmt, _ast.Expr) and isinstance(stmt.value, _ast.Call):
                call_node = stmt.value
                if (
                    isinstance(call_node.func, _ast.Attribute)
                    and call_node.func.attr == "save"
                ):
                    recv = call_node.func.value
                    recv_name: str | None = None
                    if isinstance(recv, _ast.Name):
                        recv_name = recv.id
                    elif isinstance(recv, _ast.Attribute) and isinstance(
                        recv.value, _ast.Name
                    ):
                        # self.something.save() — track on "something"
                        recv_name = recv.attr
                    if recv_name and constructed.get(recv_name):
                        new_obj_save_lines.add(call_node.lineno)

    return frozenset(new_obj_save_lines)


def _is_test_file(path: str) -> bool:
    """Return True if path looks like a test file (test_*.py, *_test.py, tests/ dir)."""
    import os as _os

    basename = _os.path.basename(path)
    return (
        basename.startswith("test_")
        or basename.endswith("_test.py")
        or basename
        == "test.py"  # base test-helper class (e.g. healthchecks/hc/test.py)
        or basename
        == "conftest.py"  # pytest fixture file — fixture setup, not production
        or "/test/" in path
        or "/tests/" in path
        or "/testing/" in path
        or "/unittest/" in path
    )


def _check_save_without_update_fields(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    if not call.callee_name.endswith(".save"):
        return []
    if "update_fields" in call.provided_kwargs:
        return []
    # Non-Django files cannot have Django model .save() calls.
    if not _file_imports_django(call.file):
        return []
    # Test files: .save() calls are fixture setup, not concurrent-update races.
    if _is_test_file(call.file):
        return []
    # Positional args mean this is PIL/file/custom .save(path, format, ...) not Django.
    if call.positional_count >= 1 or call.has_var_args:
        return []
    # Django session backend: request.session is never an ORM model.
    # SessionBase.save() does not accept update_fields.
    if call.callee_name == "request.session.save":
        return []
    # Split on `_` and check the last component: `user_form` → `form`, `serializer` → `serializer`.
    # This correctly skips form/serializer/storage saves (intentional full saves)
    # but `profile.save()` is not misclassified as a file save
    # (the old `.endswith("file")` check had `'profile'.endswith('file')` == True).
    receiver = call.callee_name.rsplit(".", 1)[0].split(".")[-1].lower()
    if receiver.rsplit("_", 1)[-1] in _SAFE_SAVE_RECEIVER_KINDS:
        return []
    # New-object INSERT: if the receiver was assigned from a constructor (Model(...)),
    # this is an INSERT operation — update_fields is invalid here (raises ValueError).
    if call.line in _new_object_save_lines(call.file):
        return []
    return [
        FailureEvidence(
            mode_name="save_without_update_fields",
            file=call.file,
            line=call.line,
            call=call.callee_name,
            message=(
                ".save() without update_fields re-writes every column; "
                "use save(update_fields=[...]) to prevent clobbering concurrent writes"
            ),
        )
    ]


SAVE_WITHOUT_UPDATE_FIELDS = FailureMode(
    name="save_without_update_fields",
    description=(
        "Django model .save() called without update_fields. "
        "Re-writes every column, clobbering concurrent partial updates."
    ),
    check=_check_save_without_update_fields,
)


# --- 6. Mutable default argument -------------------------------------------
# def f(x=[]) — the list is shared across every call. Mutations persist silently.


@functools.lru_cache(maxsize=None)
def _scan_file_mutable_defaults(path: str) -> list[FailureEvidence]:
    """File-level scan for mutable (list/dict/set) default arguments."""
    import ast as _ast
    from pathlib import Path as _Path

    try:
        source = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    evidence = []
    _MUTABLE = (_ast.List, _ast.Dict, _ast.Set)
    _MUTABLE_CALL_NAMES = frozenset({"list", "dict", "set", "List", "Dict", "Set"})

    def _is_mutable_default(node: _ast.expr) -> bool:
        """Return True for mutable default args including constructor calls.

        Covers both literals ({}, [], {1,2}) and constructor calls (list(), dict(), set()).
        set() cannot be expressed as a literal (bare {} is a dict), so without this
        check `def f(x=set())` silently escapes detection.
        """
        if isinstance(node, _MUTABLE):
            return True
        return (
            isinstance(node, _ast.Call)
            and isinstance(node.func, _ast.Name)
            and node.func.id in _MUTABLE_CALL_NAMES
        )

    def _mutable_kind(node: _ast.expr) -> str:
        if isinstance(node, _ast.List):
            return "list"
        if isinstance(node, _ast.Dict):
            return "dict"
        if isinstance(node, _ast.Set):
            return "set"
        # _ast.Call case: list(), dict(), set()
        assert isinstance(node, _ast.Call) and isinstance(node.func, _ast.Name)
        return node.func.id.lower()

    # Methods that mutate their receiver in place.
    _MUTATING_METHODS = frozenset(
        {
            "append",
            "extend",
            "update",
            "add",
            "remove",
            "discard",
            "pop",
            "clear",
            "insert",
            "reverse",
            "sort",
            "setdefault",
            "popitem",
            "__setitem__",
            "__delitem__",
        }
    )

    def _is_overload(func_node: _ast.FunctionDef | _ast.AsyncFunctionDef) -> bool:
        for dec in func_node.decorator_list:
            if isinstance(dec, _ast.Name) and dec.id == "overload":
                return True
            if isinstance(dec, _ast.Attribute) and dec.attr == "overload":
                return True
        return False

    def _param_is_mutated(
        func_node: _ast.FunctionDef | _ast.AsyncFunctionDef, param: str
    ) -> bool:
        """Return True if `param` is mutated anywhere in func_node's body.

        Checks subscript assignment (d[k]=v), mutating method calls
        (d.update(...)), augmented assignment (d |= x), and del d[k].
        Pure reads (if param: / return param) are not mutations.
        """
        for n in _ast.walk(func_node):
            # param.mutating_method(...)
            if (
                isinstance(n, _ast.Call)
                and isinstance(n.func, _ast.Attribute)
                and n.func.attr in _MUTATING_METHODS
                and isinstance(n.func.value, _ast.Name)
                and n.func.value.id == param
            ):
                return True
            # param[key] = value
            if isinstance(n, _ast.Assign):
                for t in n.targets:
                    if (
                        isinstance(t, _ast.Subscript)
                        and isinstance(t.value, _ast.Name)
                        and t.value.id == param
                    ):
                        return True
            # param[key] += value  or  param |= {k: v}
            if isinstance(n, _ast.AugAssign):
                t = n.target
                if isinstance(t, _ast.Name) and t.id == param:
                    return True
                if (
                    isinstance(t, _ast.Subscript)
                    and isinstance(t.value, _ast.Name)
                    and t.value.id == param
                ):
                    return True
            # del param[key]
            if isinstance(n, _ast.Delete):
                for t in n.targets:
                    if (
                        isinstance(t, _ast.Subscript)
                        and isinstance(t.value, _ast.Name)
                        and t.value.id == param
                    ):
                        return True
        return False

    for node in _ast.walk(tree):
        if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            continue
        if _is_overload(node):
            continue

        # Positional defaults map to the last N args (N = len(defaults)).
        args = node.args.args
        n_defaults = len(node.args.defaults)
        n_args = len(args)
        for i, default in enumerate(node.args.defaults):
            if not _is_mutable_default(default):
                continue
            param_name = args[n_args - n_defaults + i].arg
            if not _param_is_mutated(node, param_name):
                continue
            kind = _mutable_kind(default)
            msg = (
                f"mutable {kind} default in '{node.name}' — "
                "shared across all calls; use None and allocate inside the function"
            )
            evidence.append(
                FailureEvidence(
                    mode_name="mutable_default_arg",
                    file=path,
                    line=default.lineno,
                    call=f"def {node.name}",
                    message=msg,
                    missing=[msg],
                )
            )

        # Keyword-only defaults are one-to-one with kwonlyargs.
        for kwarg, kw_default in zip(node.args.kwonlyargs, node.args.kw_defaults):
            if kw_default is None or not _is_mutable_default(kw_default):
                continue
            if not _param_is_mutated(node, kwarg.arg):
                continue
            kind = _mutable_kind(kw_default)
            msg = (
                f"mutable {kind} keyword default in '{node.name}' — "
                "shared across all calls; use None and allocate inside the function"
            )
            evidence.append(
                FailureEvidence(
                    mode_name="mutable_default_arg",
                    file=path,
                    line=kw_default.lineno,
                    call=f"def {node.name}",
                    message=msg,
                    missing=[msg],
                )
            )
    return evidence


def _check_mutable_defaults(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_mutable_defaults(call.file)


MUTABLE_DEFAULT_ARG = FailureMode(
    name="mutable_default_arg",
    description=(
        "Function defined with a mutable default argument (list, dict, or set). "
        "The same object is shared across all calls — mutations persist between invocations."
    ),
    check=_check_mutable_defaults,
    file_check=_scan_file_mutable_defaults,
)


# --- 7. Missing await -------------------------------------------------------
# async def fetch(): ...
# result = fetch()     # creates a coroutine object; never runs


@functools.lru_cache(maxsize=None)
def _scan_file_missing_await(path: str) -> list[FailureEvidence]:
    """File-level scan for calls to async functions missing `await`."""
    import ast as _ast
    from pathlib import Path as _Path

    try:
        source = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    # Collect async function names, partitioned by scope:
    # - module_async: bare-name calls must be awaited
    # - method_async: self.name() / cls.name() calls must be awaited
    #
    # Names that appear as BOTH sync def and async def in the same file are
    # ambiguous (e.g. two closures with the same name inside different outer
    # functions). Skip them to avoid flagging calls to the sync version.
    sync_defined: set[str] = {
        node.name for node in _ast.walk(tree) if isinstance(node, _ast.FunctionDef)
    }
    # Sync method names: same-named sync def with self/cls — dual sync/async
    # client pattern (e.g. SyncClient.close + AsyncClient.close in one file).
    sync_method_names: set[str] = {
        node.name
        for node in _ast.walk(tree)
        if isinstance(node, _ast.FunctionDef)
        and node.args.args
        and node.args.args[0].arg in ("self", "cls")
    }

    def _has_work_decorator(func_node: _ast.AsyncFunctionDef) -> bool:
        """Return True if func_node is decorated with @work or @work(...).

        Textual's @work decorator wraps async methods into synchronous worker
        dispatch — callers call them without await.
        """
        for dec in func_node.decorator_list:
            name = None
            if isinstance(dec, _ast.Name):
                name = dec.id
            elif isinstance(dec, _ast.Attribute):
                name = dec.attr
            elif isinstance(dec, _ast.Call):
                if isinstance(dec.func, _ast.Name):
                    name = dec.func.id
                elif isinstance(dec, _ast.Call) and isinstance(
                    dec.func, _ast.Attribute
                ):
                    name = dec.func.attr
            if name == "work":
                return True
        return False

    # First pass: collect ids of AsyncFunctionDef nodes that are nested inside
    # another function or method body.  Nested async closures are not callable
    # by bare name from outside their enclosing scope, so adding them to
    # module_async causes FPs when the same name is used as a loop variable,
    # import alias, or is intentionally returned as an awaitable.
    nested_async_ids: set[int] = set()
    for outer in _ast.walk(tree):
        if isinstance(outer, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            for inner in _ast.walk(outer):
                if inner is not outer and isinstance(
                    inner, (_ast.FunctionDef, _ast.AsyncFunctionDef)
                ):
                    nested_async_ids.add(id(inner))

    # Second pass: collect async generator names (contain yield/yield from) at
    # any scope — used to exclude names that are reused as both generator and
    # coroutine from module_async.
    async_generator_names: set[str] = {
        node.name
        for node in _ast.walk(tree)
        if isinstance(node, _ast.AsyncFunctionDef)
        and any(isinstance(n, (_ast.Yield, _ast.YieldFrom)) for n in _ast.walk(node))
    }
    module_async: set[str] = set()
    method_async: set[str] = set()
    for node in _ast.walk(tree):
        if isinstance(node, _ast.AsyncFunctionDef):
            # Skip closures — their names are only valid in the enclosing scope.
            if id(node) in nested_async_ids:
                continue
            # Async generators (contain yield) return AsyncGenerator, not a coroutine.
            # Calling them without await is correct; they're consumed via `async for`.
            if any(
                isinstance(n, (_ast.Yield, _ast.YieldFrom)) for n in _ast.walk(node)
            ):
                continue
            # Heuristic: if the first argument is self/cls, it's a method
            args = node.args.args
            if args and args[0].arg in ("self", "cls"):
                # Skip if the same method name also exists as a sync def —
                # dual sync/async client pattern; pact can't resolve which class
                # self refers to and would cross-contaminate (e.g. openai-python).
                # Also skip methods decorated with @work / @work(...) —
                # Textual's @work wraps async methods into synchronous worker
                # dispatch; callers invoke them without await intentionally.
                if node.name not in sync_method_names and not _has_work_decorator(node):
                    method_async.add(node.name)
            else:
                # Skip names that also have a sync def — closure-level name
                # collision; pact cannot resolve which definition is called.
                # Also skip names used as async generators elsewhere in the file —
                # pact cannot resolve which definition is called at each call site.
                if (
                    node.name not in sync_defined
                    and node.name not in async_generator_names
                ):
                    module_async.add(node.name)

    if not module_async and not method_async:
        return []

    # Detect asyncio consumer names imported directly: `from asyncio import run`.
    _ASYNCIO_CONSUMER_SOURCE_NAMES = frozenset(
        {
            "run",
            "ensure_future",
            "gather",
            "wait",
            "wait_for",
            "shield",
            "run_coroutine_threadsafe",
        }
    )
    file_imported_consumers: set[str] = set()
    for node in _ast.walk(tree):
        if isinstance(node, _ast.ImportFrom) and node.module == "asyncio":
            for alias in node.names:
                if alias.name in _ASYNCIO_CONSUMER_SOURCE_NAMES:
                    file_imported_consumers.add(alias.asname or alias.name)

    # Build a child→parent map so we can check the calling context.
    parent_map: dict[int, _ast.AST] = {}
    for node in _ast.walk(tree):
        for child in _ast.iter_child_nodes(node):
            parent_map[id(child)] = node

    # Names of functions/methods that intentionally accept a coroutine object
    # without awaiting it (they schedule it themselves).
    _CORO_CONSUMERS = frozenset(
        {
            "create_task",
            "ensure_future",
            "gather",
            "wait",
            "wait_for",
            "shield",
            "run_coroutine_threadsafe",
            "StreamingResponse",
            "EventSourceResponse",
            "run_worker",  # Textual UI framework: schedules coroutine as worker
            "call_soon",  # asyncio loop scheduling
            "call_soon_threadsafe",
            "asyncio_run",  # user-defined wrapper: def asyncio_run(f): loop.run_until_complete(f)
            "run_async",  # alternative user-defined wrapper name
            "schedule",  # custom task schedulers (e.g. StreamTransformer.schedule(coro))
            "run_until_complete",  # event_loop.run_until_complete(coro()) — any receiver name
            "run_sync",  # Chainlit sync wrapper: run_sync(coro()) blocks until done
            "as_completed",  # asyncio.as_completed([coro() for ...]) — iterates awaitables
            "start_soon",  # AnyIO/trio TaskGroup.start_soon(func, coro) — schedules task
            "spawn",  # Trio nursery.spawn() — legacy name for start_soon
            "start_background_task",  # some async frameworks
            "start_task",  # custom task manager wrappers: self.start_task(coro()) → loop.create_task(coro)
            "run_long_running_task",  # user-defined: wraps Awaitable in asyncio.create_task (e.g. gpt-researcher)
            "submit_async_task",  # common user-defined task submission pattern
            "schedule_task",  # user-defined task scheduler wrapper
            "run_async_in_thread",  # sync-to-async bridge via thread event loop (e.g. slack integrations)
            "_run_async",  # internal sync-to-async bridge: _run_async(coro()) (LightRAG, kotaemon)
        }
    )

    # asyncio.run(coro()) — qualified only; bare run() is too common
    _CORO_CONSUMERS_QUALIFIED = frozenset(
        {
            ("asyncio", "run"),
            ("loop", "run_until_complete"),
        }
    )

    def _is_coro_consumer_arg(call_node: _ast.Call) -> bool:
        """Return True if call_node is passed directly to a coroutine consumer."""
        parent = parent_map.get(id(call_node))
        if parent is None:
            return False
        # Direct argument: create_task(coro()) or gather(a(), b())
        if isinstance(parent, _ast.Call):
            func = parent.func
            fname = None
            receiver = None
            if isinstance(func, _ast.Attribute):
                fname = func.attr
                if isinstance(func.value, _ast.Name):
                    receiver = func.value.id
            elif isinstance(func, _ast.Name):
                fname = func.id
            if (
                fname in _CORO_CONSUMERS
                or fname in file_imported_consumers
                or (fname is not None and fname.startswith("create_task"))
                or (
                    fname is not None and fname.endswith("run_sync")
                )  # ADR-022: _run_sync, mylib_run_sync, etc.
            ):
                return True
            # Qualified consumers: asyncio.run(), loop.run_until_complete()
            if receiver is not None and (receiver, fname) in _CORO_CONSUMERS_QUALIFIED:
                return True
        # Collected into a list/tuple that will be passed to gather et al:
        # tasks = [coro1(), coro2()] or gather([coro1(), coro2()])
        if isinstance(parent, (_ast.List, _ast.Tuple, _ast.Set)):
            gp = parent_map.get(id(parent))
            if isinstance(gp, _ast.Call):
                func = gp.func
                fname = (
                    func.attr
                    if isinstance(func, _ast.Attribute)
                    else func.id if isinstance(func, _ast.Name) else None
                )
                if (
                    fname in _CORO_CONSUMERS
                    or fname in file_imported_consumers
                    or (fname is not None and fname.startswith("create_task"))
                    or (fname is not None and fname.endswith("run_sync"))  # ADR-022
                ):
                    return True
                # list.append((coro(), metadata)) — tuple wrapping coroutine before gather
                if isinstance(func, _ast.Attribute) and func.attr == "append":
                    return True
            # tasks = [coro1(), coro2(), coro3()] — list literal assigned to a
            # variable for later gather(*tasks). Same intent as list comprehension.
            if isinstance(gp, (_ast.Assign, _ast.AnnAssign, _ast.AugAssign)):
                return True
        # .append(coro()) — common pattern before asyncio.gather(*tasks)
        if isinstance(parent, _ast.Call):
            if isinstance(parent.func, _ast.Attribute) and parent.func.attr == "append":
                return True
        # tasks = [coro(item) for item in items] — batch/gather collection pattern.
        # The call is the `elt` of a list/set/generator comprehension that is assigned
        # to a variable (not discarded as an expression statement).
        if isinstance(parent, (_ast.ListComp, _ast.SetComp, _ast.GeneratorExp)):
            gp = parent_map.get(id(parent))
            if isinstance(gp, (_ast.Assign, _ast.AnnAssign, _ast.AugAssign)):
                return True
            # return (coro(item) for item in items) — lazy generator returned to
            # caller for gather; same intent as list comprehension assigned to var.
            if isinstance(gp, _ast.Return):
                return True
            # asyncio.as_completed([coro() for ...]) — list-comp directly as arg
            if isinstance(gp, _ast.Call):
                _func = gp.func
                _fname = (
                    _func.attr
                    if isinstance(_func, _ast.Attribute)
                    else _func.id if isinstance(_func, _ast.Name) else None
                )
                _recv = (
                    _func.value.id
                    if isinstance(_func, _ast.Attribute)
                    and isinstance(_func.value, _ast.Name)
                    else None
                )
                if (
                    _fname in _CORO_CONSUMERS
                    or _fname in file_imported_consumers
                    or (_fname is not None and _fname.startswith("create_task"))
                ):
                    return True
                if _recv is not None and (_recv, _fname) in _CORO_CONSUMERS_QUALIFIED:
                    return True
                # list.extend(coro() for ...) — collecting coroutines for later gather
                if isinstance(_func, _ast.Attribute) and _func.attr == "extend":
                    return True
            # asyncio.gather(*[coro(item) for item in items])
            if isinstance(gp, _ast.Starred):
                ggp = parent_map.get(id(gp))
                if isinstance(ggp, _ast.Call):
                    func = ggp.func
                    fname = (
                        func.attr
                        if isinstance(func, _ast.Attribute)
                        else func.id if isinstance(func, _ast.Name) else None
                    )
                    if fname in _CORO_CONSUMERS or fname in file_imported_consumers:
                        return True
        # task = coro() — coroutine stored for later scheduling (ensure_future, gather)
        # The bug pattern is an expression statement (parent is Expr), not an assignment.
        if isinstance(parent, (_ast.Assign, _ast.AnnAssign, _ast.AugAssign)):
            return True
        if isinstance(parent, _ast.NamedExpr):
            return True
        # async for x in coro() — correct async generator consumption
        if isinstance(parent, _ast.AsyncFor):
            return True
        # [x async for x in coro()] — async comprehension
        if isinstance(parent, _ast.comprehension) and parent.is_async:
            return True
        # coro().__await__() / .__aiter__() / .__anext__() — awaitable protocol
        # implementation (e.g. def __await__(self): return self._impl().__await__())
        if isinstance(parent, _ast.Attribute) and parent.attr in (
            "__await__",
            "__aiter__",
            "__anext__",
        ):
            return True
        # lambda ...: coro() — sync lambda returning coroutine for caller to await.
        # e.g. embedding_fn = lambda query: generate_embeddings(query)
        if isinstance(parent, _ast.Lambda):
            return True
        return False

    evidence = []

    class _Visitor(_ast.NodeVisitor):
        def __init__(self):
            self._in_await = False
            self._in_async_def = False  # True only inside async def bodies

        def visit_AsyncFunctionDef(self, node):
            old = self._in_async_def
            self._in_async_def = True
            self.generic_visit(node)
            self._in_async_def = old

        def visit_FunctionDef(self, node):
            old = self._in_async_def
            self._in_async_def = False
            self.generic_visit(node)
            self._in_async_def = old

        def visit_Await(self, node):
            old = self._in_await
            self._in_await = True
            self.generic_visit(node)
            self._in_await = old

        def visit_AsyncWith(self, node):
            # Context expressions (the part after 'async with') are async
            # context managers — calling them is correct, not a missing await.
            old = self._in_await
            self._in_await = True
            for item in node.items:
                self.visit(item.context_expr)
            self._in_await = old
            # Body is checked normally — coroutine calls inside still need await.
            for stmt in node.body:
                self.visit(stmt)

        def visit_Call(self, node):
            if not self._in_await:
                name = None
                is_method_call = False
                if isinstance(node.func, _ast.Name):
                    name = node.func.id
                elif isinstance(node.func, _ast.Attribute):
                    name = node.func.attr
                    # Only flag method calls when receiver is self/cls to
                    # avoid false positives on unrelated objects (e.g.
                    # data.get() when async def get() exists in the same class)
                    recv = node.func.value
                    if isinstance(recv, _ast.Name) and recv.id in ("self", "cls"):
                        is_method_call = True
                # module-level async calls (save_data()) are bugs in any context.
                # method calls (self.method()) are only bugs inside async def — in sync
                # methods a shared method name may deliberately call the sync version
                # (dual sync/async client pattern: both SyncClient and AsyncClient
                # define close(), request(), etc. in the same file).
                should_flag = (
                    name in module_async and not isinstance(node.func, _ast.Attribute)
                ) or (name in method_async and is_method_call and self._in_async_def)
                if name and should_flag and not _is_coro_consumer_arg(node):
                    evidence.append(
                        FailureEvidence(
                            mode_name="missing_await",
                            file=path,
                            line=node.lineno,
                            call=name,
                            message=(
                                f"coroutine '{name}' called without await — "
                                "returns a coroutine object that is immediately discarded; "
                                "the function body never runs"
                            ),
                        )
                    )
            self.generic_visit(node)

    _Visitor().visit(tree)
    return evidence


def _check_missing_await(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_missing_await(call.file)


MISSING_AWAIT = FailureMode(
    name="missing_await",
    description=(
        "Async function called without `await`. "
        "Creates a coroutine object that is silently discarded — the function never executes."
    ),
    check=_check_missing_await,
    file_check=_scan_file_missing_await,
)


# --- 8. String format argument mismatch ------------------------------------
# "{} {}".format(x)  — 2 placeholders, 1 arg → IndexError at runtime.
# Z3 verifies: placeholder_count(fmt) == positional_args OR named args match.


@functools.lru_cache(maxsize=None)
def _scan_file_format_mismatch(path: str) -> list[FailureEvidence]:
    """File-level scan for .format() calls with mismatched placeholder/arg count."""
    import ast as _ast
    import re as _re
    from pathlib import Path as _Path

    try:
        source = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    evidence = []

    for node in _ast.walk(tree):
        if not isinstance(node, _ast.Call):
            continue
        if not (isinstance(node.func, _ast.Attribute) and node.func.attr == "format"):
            continue
        fmt_node = node.func.value
        if not isinstance(fmt_node, _ast.Constant) or not isinstance(
            fmt_node.value, str
        ):
            continue

        # Skip dynamic calls: *args or **kwargs splice in unknown counts
        if any(isinstance(a, _ast.Starred) for a in node.args):
            continue
        if any(kw.arg is None for kw in node.keywords):
            continue

        fmt_str = fmt_node.value
        # Strip escaped-brace sequences {{...}} before parsing placeholders —
        # {{body}} is a literal "{body}" in the output, not a format field.
        _scrubbed = fmt_str.replace("{{", "\x00").replace("}}", "\x00")
        auto_count = len(_re.findall(r"\{\}", _scrubbed))
        indexed = {int(m) for m in _re.findall(r"\{(\d+)\}", _scrubbed)}
        named = set(
            _re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_]\w*)*)\}", _scrubbed)
        )

        positional = len(node.args)
        kw_keys = {kw.arg for kw in node.keywords if kw.arg}

        if auto_count > 0 and positional < auto_count:
            evidence.append(
                FailureEvidence(
                    mode_name="format_arg_mismatch",
                    file=path,
                    line=node.lineno,
                    call="str.format()",
                    message=(
                        f"format string has {auto_count} positional {{}} placeholder(s) "
                        f"but only {positional} argument(s) provided"
                    ),
                )
            )
        if indexed:
            max_idx = max(indexed)
            if positional <= max_idx:
                evidence.append(
                    FailureEvidence(
                        mode_name="format_arg_mismatch",
                        file=path,
                        line=node.lineno,
                        call="str.format()",
                        message=(
                            f"format string references index {{{max_idx}}} "
                            f"but only {positional} positional argument(s) provided"
                        ),
                    )
                )
        # A name like "self.tx_ac" is covered if its root "self" is in kw_keys,
        # because .format(self=obj) resolves {self.tx_ac} by attribute lookup.
        missing_names = {
            n for n in named if n not in kw_keys and n.split(".")[0] not in kw_keys
        }
        if missing_names:
            evidence.append(
                FailureEvidence(
                    mode_name="format_arg_mismatch",
                    file=path,
                    line=node.lineno,
                    call="str.format()",
                    message=(
                        f"format string references name(s) {sorted(missing_names)} "
                        "not provided as keyword arguments"
                    ),
                )
            )
    return evidence


def _check_format_mismatch(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_format_mismatch(call.file)


FORMAT_ARG_MISMATCH = FailureMode(
    name="format_arg_mismatch",
    description=(
        "str.format() called with wrong number of arguments. "
        "Raises IndexError (positional) or KeyError (named) at runtime."
    ),
    check=_check_format_mismatch,
    file_check=_scan_file_format_mismatch,
)


# --- 9. LLM response unguarded index access --------------------------------
# response.choices[0].message.content — IndexError when the API returns 0 choices.
# Affects OpenAI, Anthropic (content[0]), Cohere, and any choices-style response.

_LLM_RESPONSE_SOURCES = frozenset(
    {
        "create",
        "complete",
        "generate",
        "invoke",
        "chat",
        "completions",
        "messages",
    }
)
_LLM_RESPONSE_ATTRS = frozenset({"choices", "content", "outputs", "candidates"})
# Attributes on a choices[0] element that the API can return as None:
# message (OpenAI content-filter / Gemini), delta (streaming).
_LLM_ELEM_ATTRS = frozenset({"message", "delta"})


def _find_llm_guard_functions(tree, _ast) -> dict[str, set[int]]:
    """
    Return {func_name: {param_indices}} for functions in this module that
    raise when a parameter's LLM response list is empty.

    A function qualifies if it contains an if-statement whose test mentions a
    parameter name AND whose body contains a `raise` statement.  The param
    index records which positional argument acts as the guard.
    """
    guards: dict[str, set[int]] = {}
    for node in _ast.walk(tree):
        if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            continue
        params = [
            a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        ]
        if node.args.vararg:
            params.append(node.args.vararg.arg)
        guarded_indices: set[int] = set()
        for stmt in _ast.walk(node):
            if not isinstance(stmt, _ast.If):
                continue
            test_names = _ast_name_ids(stmt.test)
            for param in params:
                if param not in test_names:
                    continue
                if any(isinstance(s, _ast.Raise) for s in stmt.body):
                    guarded_indices.add(params.index(param))
        if guarded_indices:
            guards[node.name] = guarded_indices
    return guards


@functools.lru_cache(maxsize=None)
def _scan_file_llm_response_unguarded(path: str) -> list[FailureEvidence]:
    """File-level scan for unguarded [0] index on LLM response list attributes."""
    import ast as _ast
    from pathlib import Path as _Path

    try:
        source = _Path(path).read_text(encoding="utf-8", errors="replace")
        tree = _ast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    # Pre-scan: find functions in this file that raise on empty choices.
    _guard_funcs = _find_llm_guard_functions(tree, _ast)

    class _Visitor(_ast.NodeVisitor):
        def __init__(self):
            # All state is per-function-scope; module level is a scope too.
            self._llm_vars: dict[str, int] = {}  # var_name → assign line
            # elem_var → list_attr: e.g. choice = response.choices[0] → "choices"
            self._elem_vars: dict[str, str] = {}
            self._guarded: set[str] = set()  # llm_vars with choices length check
            self._elem_guarded: set[str] = set()  # elem_vars with None check
            self._inline_msg_guarded: set[str] = (
                set()
            )  # llm_vars with inline .choices[0].message None check
            # (var_name, attr) pairs already flagged in this scope — one flag
            # per pair is enough; subsequent identical accesses would be fixed
            # by the same guard the developer adds for the first.
            self._flagged: set[tuple[str, str]] = set()

        def _enter_scope(self):
            saved = (
                dict(self._llm_vars),
                dict(self._elem_vars),
                set(self._guarded),
                set(self._elem_guarded),
                set(self._inline_msg_guarded),
                set(self._flagged),
            )
            self._llm_vars = {}
            self._elem_vars = {}
            self._guarded = set()
            self._elem_guarded = set()
            self._inline_msg_guarded = set()
            self._flagged = set()
            return saved

        def _exit_scope(self, saved):
            (
                self._llm_vars,
                self._elem_vars,
                self._guarded,
                self._elem_guarded,
                self._inline_msg_guarded,
                self._flagged,
            ) = saved

        def visit_FunctionDef(self, node):
            saved = self._enter_scope()
            self.generic_visit(node)
            self._exit_scope(saved)

        visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

        def visit_Assign(self, node):
            if len(node.targets) == 1 and isinstance(node.targets[0], _ast.Name):
                val = node.value
                if isinstance(val, _ast.Call):
                    func = val.func
                    attr = (
                        func.attr
                        if isinstance(func, _ast.Attribute)
                        else (func.id if isinstance(func, _ast.Name) else None)
                    )
                    if attr and attr in _LLM_RESPONSE_SOURCES:
                        self._llm_vars[node.targets[0].id] = node.lineno
                elif (
                    isinstance(val, _ast.Subscript)
                    and isinstance(val.slice, _ast.Constant)
                    and val.slice.value == 0
                    and isinstance(val.value, _ast.Attribute)
                    and val.value.attr in _LLM_RESPONSE_ATTRS
                    and isinstance(val.value.value, _ast.Name)
                    and val.value.value.id in self._llm_vars
                ):
                    # choice = response.choices[0] — track for .message None check
                    self._elem_vars[node.targets[0].id] = val.value.attr
            self.generic_visit(node)

        def visit_If(self, node):
            _test_names = _ast_name_ids(node.test)
            for var in list(self._llm_vars):
                if var in _test_names:
                    self._guarded.add(var)
            for var in list(self._elem_vars):
                if var in _test_names:
                    self._elem_guarded.add(var)
            # Detect inline: `if response.choices[0].message` / `if response.choices[0].message is not None`
            for n in _ast.walk(node.test):
                if (
                    isinstance(n, _ast.Attribute)
                    and n.attr in _LLM_ELEM_ATTRS
                    and isinstance(n.value, _ast.Subscript)
                    and isinstance(n.value.slice, _ast.Constant)
                    and n.value.slice.value == 0
                    and isinstance(n.value.value, _ast.Attribute)
                    and n.value.value.attr in _LLM_RESPONSE_ATTRS
                    and isinstance(n.value.value.value, _ast.Name)
                    and n.value.value.value.id in self._llm_vars
                ):
                    self._inline_msg_guarded.add(n.value.value.value.id)
            self.generic_visit(node)

        def visit_Expr(self, node):
            # Detect calls to guard functions: _require_choices(response) → guard response.
            call = node.value
            if isinstance(call, _ast.Call):
                func_name = None
                if isinstance(call.func, _ast.Name):
                    func_name = call.func.id
                if func_name and func_name in _guard_funcs:
                    for idx in _guard_funcs[func_name]:
                        if idx < len(call.args) and isinstance(
                            call.args[idx], _ast.Name
                        ):
                            arg_name = call.args[idx].id
                            if arg_name in self._llm_vars:
                                self._guarded.add(arg_name)
            self.generic_visit(node)

        def visit_IfExp(self, node):
            # Ternary: body if test else orelse.
            # E.g. `response.choices[0] if response.choices else None` is safe.
            self.visit(node.test)
            _test_names = _ast_name_ids(node.test)
            newly_guarded: set[str] = set()
            for var in list(self._llm_vars):
                if var in _test_names and var not in self._guarded:
                    self._guarded.add(var)
                    newly_guarded.add(var)
            self.visit(node.body)
            for var in newly_guarded:
                self._guarded.discard(var)
            self.visit(node.orelse)

        def visit_Subscript(self, node):
            # Detect: llm_var.choices[0] or llm_var.content[0] etc.
            if not isinstance(node.slice, _ast.Constant) or node.slice.value != 0:
                self.generic_visit(node)
                return
            obj = node.value
            if not (
                isinstance(obj, _ast.Attribute) and obj.attr in _LLM_RESPONSE_ATTRS
            ):
                self.generic_visit(node)
                return
            root = obj.value
            var_name = root.id if isinstance(root, _ast.Name) else None
            pair = (var_name, obj.attr) if var_name else None
            if (
                var_name
                and var_name in self._llm_vars
                and var_name not in self._guarded
                and pair not in self._flagged
            ):
                self._flagged.add(pair)
                spec_id = (
                    "openai-chat#choices-nonempty"
                    if obj.attr == "choices"
                    else (
                        "anthropic-messages#content-nonempty"
                        if obj.attr == "content"
                        else None
                    )
                )
                evidence.append(
                    FailureEvidence(
                        mode_name="llm_response_unguarded",
                        file=path,
                        line=node.lineno,
                        call=f"{var_name}.{obj.attr}[0]",
                        message=(
                            f"'{var_name}.{obj.attr}[0]' without a length/None check — "
                            "LLM APIs can return empty lists on error, content filtering, or streaming edge cases"
                        ),
                        spec_id=spec_id,
                    )
                )
            self.generic_visit(node)

        def visit_Attribute(self, node):
            val = node.value
            # Case 1 — inline: response.choices[0].message (val is Subscript)
            if (
                node.attr in _LLM_ELEM_ATTRS
                and isinstance(val, _ast.Subscript)
                and isinstance(val.slice, _ast.Constant)
                and val.slice.value == 0
                and isinstance(val.value, _ast.Attribute)
                and val.value.attr in _LLM_RESPONSE_ATTRS
                and isinstance(val.value.value, _ast.Name)
            ):
                var_name = val.value.value.id
                list_attr = val.value.attr
                pair = (var_name, f"{list_attr}[0].{node.attr}")
                if (
                    var_name in self._llm_vars
                    and var_name not in self._inline_msg_guarded
                    and pair not in self._flagged
                ):
                    self._flagged.add(pair)
                    evidence.append(
                        FailureEvidence(
                            mode_name="llm_response_unguarded",
                            file=path,
                            line=node.lineno,
                            call=f"{var_name}.{list_attr}[0].{node.attr}",
                            message=(
                                f"'{var_name}.{list_attr}[0].{node.attr}' accessed without None check — "
                                f"LLM APIs can return None .{node.attr} on content filtering or streaming"
                            ),
                            spec_id="openai-chat#message-notnull",
                        )
                    )
            # Case 2 — variable: choice.message where choice = response.choices[0]
            elif (
                node.attr in _LLM_ELEM_ATTRS
                and isinstance(val, _ast.Name)
                and val.id in self._elem_vars
                and val.id not in self._elem_guarded
            ):
                pair = (val.id, node.attr)
                if pair not in self._flagged:
                    self._flagged.add(pair)
                    evidence.append(
                        FailureEvidence(
                            mode_name="llm_response_unguarded",
                            file=path,
                            line=node.lineno,
                            call=f"{val.id}.{node.attr}",
                            message=(
                                f"'{val.id}.{node.attr}' accessed without None check — "
                                f"LLM APIs can return None .{node.attr} on content filtering or streaming"
                            ),
                            spec_id="openai-chat#message-notnull",
                        )
                    )
            self.generic_visit(node)

    evidence: list[FailureEvidence] = []
    _Visitor().visit(tree)
    return evidence


def _check_llm_response_unguarded(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_llm_response_unguarded(call.file)


LLM_RESPONSE_UNGUARDED = FailureMode(
    name="llm_response_unguarded",
    description=(
        "Unguarded index-0 access on an LLM response list (choices, content, outputs). "
        "Raises IndexError when the API returns an empty list on error or content filtering."
    ),
    check=_check_llm_response_unguarded,
    file_check=_scan_file_llm_response_unguarded,
)


# ---------------------------------------------------------------------------
# Failure mode: unvalidated_lookup_chain
#
# Detects: a value retrieved via dict.get() is used as a subscript key in a
# second, different collection without a membership check (x in other_dict).
#
# Pattern:
#   x = mapping.get(key)      # x: Optional[T]
#   if x:                     # guards None — but NOT "x in other_mapping"
#       other[x] ...          # cross-index assumption: assumes x is valid in other
#
# This fires when the same name appears as:
#   1. LHS of an assignment whose RHS is a .get() call
#   2. Used as a subscript index (other[x]) in the same or a subsequent scope
#   without an intervening `x in other` or `x not in other` check.
#
# The bug we found in pact's own refactor.py:
#   caller = site_key_to_caller.get((v.file, v.line))
#   if caller:                  # guards None, not "caller in func_by_name"
#       func_violations[caller].append(v)   # silently drops if caller absent
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _scan_file_unvalidated_lookup_chain(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
        tree = pyast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    results: list[FailureEvidence] = []

    class _LookupChainVisitor(pyast.NodeVisitor):
        def __init__(self):
            # var_name → line where it was assigned via .get()
            self._get_vars: dict[str, int] = {}
            # var_name → set of collections it was membership-checked against
            self._guarded: dict[str, set[str]] = {}
            # collection names known to be defaultdicts (KeyError impossible)
            self._defaultdicts: set[str] = set()

        def _visit_scope(self, node: pyast.AST) -> None:
            # Each function/class body is a fresh variable scope — save and restore
            # so that .get() assignments in function A never pollute function B.
            saved_get = dict(self._get_vars)
            saved_guarded = {k: set(v) for k, v in self._guarded.items()}
            saved_dd = set(self._defaultdicts)
            self._get_vars = {}
            self._guarded = {}
            self._defaultdicts = set()
            self.generic_visit(node)
            self._get_vars = saved_get
            self._guarded = saved_guarded
            self._defaultdicts = saved_dd

        def visit_FunctionDef(self, node: pyast.FunctionDef) -> None:
            self._visit_scope(node)

        visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

        def visit_ClassDef(self, node: pyast.ClassDef) -> None:
            self._visit_scope(node)

        def _classify_assign(
            self, target_id: str, value: pyast.expr, line: int
        ) -> None:
            if not isinstance(value, pyast.Call):
                return
            # from collections import defaultdict → defaultdict(list) — bare Name
            if isinstance(value.func, pyast.Name) and value.func.id == "defaultdict":
                self._defaultdicts.add(target_id)
                return
            if not isinstance(value.func, pyast.Attribute):
                return
            if value.func.attr == "defaultdict":
                self._defaultdicts.add(target_id)
            elif value.func.attr == "get":
                self._get_vars[target_id] = line

        def _clear_for_target(self, target: pyast.expr) -> None:
            """Untrack a variable when it's rebound by a for-loop target."""
            if isinstance(target, pyast.Name):
                self._get_vars.pop(target.id, None)
                self._guarded.pop(target.id, None)
            elif isinstance(target, (pyast.Tuple, pyast.List)):
                for elt in target.elts:
                    self._clear_for_target(elt)

        def visit_Assign(self, node: pyast.Assign) -> None:
            if len(node.targets) == 1 and isinstance(node.targets[0], pyast.Name):
                self._classify_assign(node.targets[0].id, node.value, node.lineno)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: pyast.AnnAssign) -> None:
            # x: SomeType = collections.defaultdict(...) — annotated assignment
            if isinstance(node.target, pyast.Name) and node.value is not None:
                self._classify_assign(node.target.id, node.value, node.lineno)
            self.generic_visit(node)

        def visit_For(self, node: pyast.For) -> None:
            # for x in iterable: — x is now from iteration, not from .get()
            self._clear_for_target(node.target)
            self.generic_visit(node)

        def visit_Compare(self, node: pyast.Compare) -> None:
            # x in other_dict — record the guard
            if (
                len(node.ops) == 1
                and isinstance(node.ops[0], (pyast.In, pyast.NotIn))
                and isinstance(node.left, pyast.Name)
                and node.left.id in self._get_vars
            ):
                var = node.left.id
                for comparator in node.comparators:
                    if isinstance(comparator, pyast.Name):
                        self._guarded.setdefault(var, set()).add(comparator.id)
                    elif isinstance(comparator, (pyast.List, pyast.Tuple, pyast.Set)):
                        # if var in [c1, c2, ...] — membership in a non-None constant
                        # collection guarantees var is a specific non-None value.
                        if all(
                            isinstance(elt, pyast.Constant) and elt.value is not None
                            for elt in comparator.elts
                        ):
                            self._guarded.setdefault(var, set()).add("__any__")

            # var < len(collection) — list index bounds check
            #   if var < len(lst): lst[var] is safe
            if (
                len(node.ops) == 1
                and isinstance(node.ops[0], (pyast.Lt, pyast.LtE))
                and isinstance(node.left, pyast.Name)
                and node.left.id in self._get_vars
                and len(node.comparators) == 1
            ):
                rhs = node.comparators[0]
                if (
                    isinstance(rhs, pyast.Call)
                    and isinstance(rhs.func, pyast.Name)
                    and rhs.func.id == "len"
                    and len(rhs.args) == 1
                    and isinstance(rhs.args[0], pyast.Name)
                ):
                    self._guarded.setdefault(node.left.id, set()).add(rhs.args[0].id)

            # 0 <= var < len(collection) — chained bounds check
            #   if 0 <= var < len(lst): lst[var] is safe
            if (
                len(node.ops) == 2
                and isinstance(node.ops[0], (pyast.Lt, pyast.LtE))
                and isinstance(node.ops[1], (pyast.Lt, pyast.LtE))
                and len(node.comparators) == 2
                and isinstance(node.comparators[0], pyast.Name)
                and node.comparators[0].id in self._get_vars
            ):
                rhs = node.comparators[1]
                if (
                    isinstance(rhs, pyast.Call)
                    and isinstance(rhs.func, pyast.Name)
                    and rhs.func.id == "len"
                    and len(rhs.args) == 1
                    and isinstance(rhs.args[0], pyast.Name)
                ):
                    self._guarded.setdefault(node.comparators[0].id, set()).add(
                        rhs.args[0].id
                    )

            self.generic_visit(node)

        def visit_Call(self, node: pyast.Call) -> None:
            # isinstance(var, T) — var is guaranteed non-None in this branch
            if (
                isinstance(node.func, pyast.Name)
                and node.func.id == "isinstance"
                and node.args
                and isinstance(node.args[0], pyast.Name)
                and node.args[0].id in self._get_vars
            ):
                self._guarded.setdefault(node.args[0].id, set()).add("__any__")
            self.generic_visit(node)

        def visit_Subscript(self, node: pyast.Subscript) -> None:
            # other[x] — check if x was from .get() and not membership-checked
            if not isinstance(node.slice, pyast.Name):
                self.generic_visit(node)
                return
            var = node.slice.id
            if var not in self._get_vars:
                self.generic_visit(node)
                return
            # Get the collection being subscripted
            if not isinstance(node.value, pyast.Name):
                self.generic_visit(node)
                return
            collection = node.value.id
            if collection in self._defaultdicts:
                # defaultdict never raises KeyError on missing keys
                self.generic_visit(node)
                return
            if isinstance(node.ctx, pyast.Store):
                # Dict write: collection[var] = ... — never raises KeyError.
                # Also serves as an implicit guard: var is now in collection for
                # subsequent reads (e.g. collection[var]["sub"] = ... on next line).
                self._guarded.setdefault(var, set()).add(collection)
                self.generic_visit(node)
                return
            guarded_against = self._guarded.get(var, set())
            if collection not in guarded_against and "__any__" not in guarded_against:
                results.append(
                    FailureEvidence(
                        mode_name="unvalidated_lookup_chain",
                        file=path,
                        line=node.lineno,
                        call=f"{collection}[{var}]",
                        message=(
                            f"'{var}' came from .get() (line {self._get_vars[var]}) "
                            f"but is used as a key in '{collection}' without "
                            f"'{var} in {collection}' guard — KeyError if absent"
                        ),
                    )
                )
            self.generic_visit(node)

    visitor = _LookupChainVisitor()
    visitor.visit(tree)
    return results


def _check_unvalidated_lookup_chain(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_unvalidated_lookup_chain(call.file)


UNVALIDATED_LOOKUP_CHAIN = FailureMode(
    name="unvalidated_lookup_chain",
    description=(
        "A value from dict.get() is used as a subscript key in a second collection "
        "without a membership check. The None guard doesn't protect against the value "
        "being absent from the second index."
    ),
    check=None,  # file_check runs once per file; per-call-site check would re-run the whole scan
    file_check=_scan_file_unvalidated_lookup_chain,
)


# ---------------------------------------------------------------------------
# Failure mode: prompt_injection_risk
#
# Detects: an f-string containing a likely-user-controlled variable reference
# is passed as the `content` of a message dict to an LLM chat completions call.
#
# Pattern:
#   def handle(user_input):
#       response = client.chat.completions.create(
#           messages=[{"role": "user", "content": f"Answer: {user_input}"}]
#       )
#
# User-controlled heuristic: variable name contains a substring from
# _PROMPT_INJECTION_KEYWORDS.  This is intentionally conservative — it flags
# names like `user_query`, `message`, `raw_input` but not `result` or `date`.
# ---------------------------------------------------------------------------

_PROMPT_INJECTION_KEYWORDS: frozenset[str] = frozenset(
    {
        "user",
        "input",
        "query",
        "message",
        "text",
        "prompt",
        "request",
        "question",
        "raw",
        "external",
        "human",
        "customer",
    }
)

_LLM_CHAT_METHODS: frozenset[str] = frozenset(
    {"create", "invoke", "generate", "complete", "send", "run"}
)


def _is_user_controlled(name: str) -> bool:
    """Return True if name's underscore-split parts contain a user-controlled keyword.

    Uses word-part matching (split on "_") rather than substring search to avoid
    false positives like "context" (contains "text") or "external_ref" (contains
    "external" but isn't necessarily user input).
    """
    parts = name.lower().replace("-", "_").split("_")
    return any(part in _PROMPT_INJECTION_KEYWORDS for part in parts) or (
        name.lower() in _PROMPT_INJECTION_KEYWORDS
    )


def _fstring_user_vars(node: pyast.JoinedStr) -> list[str]:
    """Return variable names in an f-string that look user-controlled."""
    names = []
    for child in pyast.walk(node):
        if isinstance(child, pyast.Name) and _is_user_controlled(child.id):
            names.append(child.id)
    return names


def _check_messages_for_injection(node: pyast.expr, path: str, results: list) -> None:
    """Recurse through a messages= value looking for dangerous content f-strings."""
    if isinstance(node, (pyast.List, pyast.Tuple)):
        for elt in node.elts:
            _check_messages_for_injection(elt, path, results)
        return
    if isinstance(node, pyast.Dict):
        for key, value in zip(node.keys, node.values):
            if (
                isinstance(key, pyast.Constant)
                and key.value == "content"
                and isinstance(value, pyast.JoinedStr)
            ):
                user_vars = _fstring_user_vars(value)
                if user_vars:
                    var_list = ", ".join(f"`{v}`" for v in user_vars)
                    snippet = f'f"...{{{user_vars[0]}}}..."'
                    results.append(
                        FailureEvidence(
                            mode_name="prompt_injection_risk",
                            file=path,
                            line=value.lineno,
                            call=snippet,
                            message=(
                                f"f-string in LLM message content interpolates "
                                f"user-controlled variable(s) {var_list} — "
                                f"unsanitised input reaches the model prompt"
                            ),
                        )
                    )


@functools.lru_cache(maxsize=None)
def _scan_file_prompt_injection_risk(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
        tree = pyast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    results: list[FailureEvidence] = []

    for node in pyast.walk(tree):
        if not isinstance(node, pyast.Call):
            continue
        # Must have a messages= keyword — this is the LLM API signature
        messages_kw = next((kw for kw in node.keywords if kw.arg == "messages"), None)
        if messages_kw is None:
            continue
        # The callee must end in a known LLM method name to reduce false positives
        if not (
            isinstance(node.func, pyast.Attribute)
            and node.func.attr in _LLM_CHAT_METHODS
        ):
            continue
        _check_messages_for_injection(messages_kw.value, path, results)

    return results


PROMPT_INJECTION_RISK = FailureMode(
    name="prompt_injection_risk",
    description=(
        "An f-string containing a likely-user-controlled variable is passed as "
        "`content` in an LLM chat message without sanitisation. An adversary can "
        "override system instructions by crafting the interpolated value."
    ),
    check=None,
    file_check=_scan_file_prompt_injection_risk,
)


# ---------------------------------------------------------------------------
# Failure mode: asyncio_run_in_async
#
# Detects: asyncio.run() called directly inside an async function body.
# asyncio.run() creates a new event loop and blocks; when called inside a
# running event loop it raises RuntimeError: This event loop is already running.
#
# Pattern:
#   async def handler(request):
#       data = asyncio.run(fetch_data())   ← RuntimeError at runtime!
#
# Fix: await the coroutine directly:
#   async def handler(request):
#       data = await fetch_data()
#
# Safe contexts (not flagged):
#   - asyncio.run() inside a nested *sync* function within an async function
#     (the sync function may be called from a non-async context at runtime)
#   - Top-level script usage (outside any function)
# ---------------------------------------------------------------------------


class _AsyncioRunVisitor(pyast.NodeVisitor):
    """Walk AST tracking async context, flagging asyncio.run() calls inside it."""

    def __init__(self, path: str, results: list):
        self._path = path
        self._results = results
        self._in_async = False
        self._sync_nested = 0

    def visit_AsyncFunctionDef(self, node: pyast.AsyncFunctionDef) -> None:
        prev = self._in_async
        self._in_async = True
        self.generic_visit(node)
        self._in_async = prev

    def visit_FunctionDef(self, node: pyast.FunctionDef) -> None:
        if self._in_async:
            self._sync_nested += 1
            self.generic_visit(node)
            self._sync_nested -= 1
        else:
            self.generic_visit(node)

    def visit_Call(self, node: pyast.Call) -> None:
        if (
            self._in_async
            and self._sync_nested == 0
            and isinstance(node.func, pyast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, pyast.Name)
            and node.func.value.id == "asyncio"
        ):
            self._results.append(
                FailureEvidence(
                    mode_name="asyncio_run_in_async",
                    file=self._path,
                    line=node.lineno,
                    call="asyncio.run(...)",
                    message=(
                        "asyncio.run() called inside an async function — raises "
                        "RuntimeError when the event loop is already running; "
                        "await the coroutine directly instead"
                    ),
                )
            )
        self.generic_visit(node)


@functools.lru_cache(maxsize=None)
def _scan_file_asyncio_run_in_async(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
        if "asyncio.run" not in source:
            return []
        tree = pyast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    results: list[FailureEvidence] = []
    _AsyncioRunVisitor(path, results).visit(tree)
    return results


ASYNCIO_RUN_IN_ASYNC = FailureMode(
    name="asyncio_run_in_async",
    description=(
        "asyncio.run() called directly inside an async function. "
        "asyncio.run() creates a new event loop; calling it inside a running "
        "event loop raises RuntimeError at runtime. Await the coroutine directly."
    ),
    check=None,
    file_check=_scan_file_asyncio_run_in_async,
)


# ---------------------------------------------------------------------------
# Failure mode: falsy_or_zero_elision
#
# Detects: `x or 0` / `x or 0.0` where x is a float-typed expression.
# Because 0.0 is falsy in Python, this pattern silently replaces a legitimate
# zero value with the fallback. The correct guard for None is `if x is None`.
#
# Pattern:
#   pass_rate = total_passed / total or 0   ← 0% pass rate disappears!
#   score = compute_score() or 0.0          ← valid 0 treated as missing
#
# Safe contexts (not flagged):
#   - Right-hand side of `or` is not a numeric zero (e.g. `x or ""`, `x or []`)
#   - Left-hand side has no float hint (e.g. `count or 0` — count is usually int)
# ---------------------------------------------------------------------------

_FLOAT_HINT_NAMES = frozenset(
    {
        "rate",
        "score",
        "ratio",
        "pct",
        "percent",
        "frac",
        "fraction",
        "prob",
        "probability",
        "conf",
        "confidence",
        "weight",
        "freq",
        "frequency",
        "avg",
        "average",
        "mean",
        "loss",
        "accuracy",
        "precision",
        "recall",
        "f1",
        "auc",
        "metric",
    }
)


def _has_float_hint(node: pyast.expr) -> bool:
    """Return True if node is likely float-valued."""
    if isinstance(node, pyast.BinOp) and isinstance(node.op, pyast.Div):
        return True
    if isinstance(node, pyast.Call):
        func = node.func
        if isinstance(func, pyast.Name) and func.id in ("float", "sum"):
            return True
        if isinstance(func, pyast.Attribute) and func.attr in (
            "mean",
            "average",
            "std",
            "var",
            "score",
        ):
            return True
    if isinstance(node, pyast.Name):
        name_low = node.id.lower()
        return any(hint in name_low for hint in _FLOAT_HINT_NAMES)
    if isinstance(node, pyast.Attribute):
        name_low = node.attr.lower()
        return any(hint in name_low for hint in _FLOAT_HINT_NAMES)
    return False


def _is_numeric_zero(node: pyast.expr) -> bool:
    return (
        isinstance(node, pyast.Constant)
        and node.value in (0, 0.0)
        and isinstance(node.value, (int, float))
    )


@functools.lru_cache(maxsize=None)
def _scan_file_falsy_or_zero_elision(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
        if " or 0" not in source:
            return []
        tree = pyast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    results: list[FailureEvidence] = []
    source_lines = source.splitlines()

    for node in pyast.walk(tree):
        if not isinstance(node, pyast.BoolOp):
            continue
        if not isinstance(node.op, pyast.Or):
            continue
        if len(node.values) < 2:
            continue
        left = node.values[-2]
        right = node.values[-1]
        if not _is_numeric_zero(right):
            continue
        if not _has_float_hint(left):
            continue
        line_idx = node.lineno - 1
        if 0 <= line_idx < len(source_lines) and "# noqa" in source_lines[line_idx]:
            continue
        call_text = pyast.unparse(left) if hasattr(pyast, "unparse") else "..."
        results.append(
            FailureEvidence(
                mode_name="falsy_or_zero_elision",
                file=path,
                line=node.lineno,
                call=f"{call_text} or {right.value!r}",
                message=(
                    f"`{call_text} or {right.value!r}` silently replaces a valid zero "
                    "with the fallback — use `x if x is not None else 0` to guard "
                    "only the None case"
                ),
            )
        )
    return results


FALSY_OR_ZERO_ELISION = FailureMode(
    name="falsy_or_zero_elision",
    description=(
        "`x or 0` where x is a float-typed expression. Because 0.0 is falsy in "
        "Python, this silently replaces a legitimate zero with the fallback value. "
        "Use `x if x is not None else 0` to guard only the None case."
    ),
    check=None,
    file_check=_scan_file_falsy_or_zero_elision,
)


# ---------------------------------------------------------------------------
# Failure mode: subprocess_exit_code_unchecked
#
# Detects: subprocess.run() / subprocess.call() calls where the exit code is
# silently ignored. A non-zero exit code means the command failed; ignoring it
# hides errors that should propagate.
#
# Pattern:
#   subprocess.run(["git", "pull"])          ← result discarded, failure silent
#   proc = subprocess.run(["make"])          ← captured but returncode never read
#
# Safe contexts (not flagged):
#   - `check=True` kwarg is present  (raises CalledProcessError on non-zero)
#   - Result assigned and `.returncode` referenced in the same block
#   - `subprocess.check_call()` / `subprocess.check_output()` (always raise)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _scan_file_subprocess_exit_code(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
        if "subprocess" not in source:
            return []
        tree = pyast.parse(source, filename=path)
    except (SyntaxError, OSError):
        return []

    _UNCHECKED_FUNCS = frozenset({"run", "call", "Popen"})

    results: list[FailureEvidence] = []
    source_lines = source.splitlines()

    sub_parents = _parent_map(tree)

    # Collect all Name/Attribute nodes that access .returncode or .poll() in the file.
    # We use this for the assigned-variable safe path.
    returncode_names: set[str] = set()
    for node in pyast.walk(tree):
        if isinstance(node, pyast.Attribute) and node.attr in ("returncode", "poll"):
            if isinstance(node.value, pyast.Name):
                returncode_names.add(node.value.id)

    for node in pyast.walk(tree):
        # Must be a Call node targeting subprocess.run/call/Popen
        if not isinstance(node, pyast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, pyast.Attribute)
            and func.attr in _UNCHECKED_FUNCS
            and isinstance(func.value, pyast.Name)
            and func.value.id == "subprocess"
        ):
            continue

        # Safe if check=True is in kwargs
        if any(
            kw.arg == "check"
            and isinstance(kw.value, pyast.Constant)
            and kw.value.value
            for kw in node.keywords
        ):
            continue
        # check=<variable>: the caller chooses, and this call obeys the choice.
        if any(
            kw.arg == "check" and not isinstance(kw.value, pyast.Constant)
            for kw in node.keywords
        ):
            continue
        fn = _enclosing_function(node, sub_parents)
        if _is_test_helper(fn):
            continue
        if fn is not None:
            stmt = sub_parents.get(node)
            # check=False written out is a decision: the tool reports through its
            # exit code, and the caller reads the output to decide.
            if (
                _explicit_check_false(node)
                and isinstance(stmt, (pyast.Assign, pyast.AnnAssign))
                and getattr(stmt, "value", None) is node
            ):
                tg = stmt.targets if isinstance(stmt, pyast.Assign) else [stmt.target]
                if any(
                    isinstance(t, pyast.Name)
                    and _output_used_after(fn, t.id, node.lineno)
                    for t in tg
                ):
                    continue
            if (
                isinstance(stmt, (pyast.Assign, pyast.AnnAssign))
                and getattr(stmt, "value", None) is node
            ):
                tg = stmt.targets if isinstance(stmt, pyast.Assign) else [stmt.target]
                if any(
                    isinstance(t, pyast.Name)
                    and _output_iterated_after(fn, t.id, node.lineno)
                    for t in tg
                ):
                    continue
            # result bound to a name whose outcome (exit code, stdout, stderr) the
            # function reads afterwards: it decides from the outcome itself.
            if (
                isinstance(stmt, (pyast.Assign, pyast.AnnAssign))
                and getattr(stmt, "value", None) is node
            ):
                targets = (
                    stmt.targets if isinstance(stmt, pyast.Assign) else [stmt.target]
                )
                if any(
                    isinstance(t, pyast.Name)
                    and _reads_outcome_after(fn, t.id, node.lineno)
                    for t in targets
                ):
                    continue
            if _exit_code_read(fn, node, stmt, sub_parents):
                continue
            if _chained_output_tested(fn, node, sub_parents):
                continue
            # result dropped, but success is read from the file the command writes
            if isinstance(stmt, pyast.Expr) and _checks_output_file_after(
                fn, node, node.lineno
            ):
                continue

        line_idx = node.lineno - 1
        if 0 <= line_idx < len(source_lines) and "# noqa" in source_lines[line_idx]:
            continue

        call_text = f"subprocess.{func.attr}(...)"

        # Walk parent to determine context: expression statement vs assignment
        # We rebuild a parent map for this file once (lazily via set check).
        # For simplicity: flag if it appears as a bare Expr statement (result discarded).
        # Assignment case: flag only if the assigned name never has .returncode accessed.
        # We approximate "parent is Expr" by walking the tree for Expr nodes.
        results.append(
            FailureEvidence(
                mode_name="subprocess_exit_code_unchecked",
                file=path,
                line=node.lineno,
                call=call_text,
                message=(
                    f"`{call_text}` exit code is not checked — use `check=True` to "
                    "raise on failure, or test `.returncode` explicitly"
                ),
            )
        )

    # Filter out cases where the result is captured and .returncode IS accessed.
    # We already have returncode_names from the walk above. For assignments like
    # `proc = subprocess.run(...)`, if `proc` appears in returncode_names, it's safe.
    # We need to correlate: find the assigned name for each flagged call.
    # Rebuild with assignment correlation:
    safe_lines: set[int] = set()
    for node in pyast.walk(tree):
        if not isinstance(node, pyast.Assign):
            continue
        if len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, pyast.Name):
            continue
        val = node.value
        if not isinstance(val, pyast.Call):
            continue
        func = val.func
        if not (
            isinstance(func, pyast.Attribute)
            and func.attr in _UNCHECKED_FUNCS
            and isinstance(func.value, pyast.Name)
            and func.value.id == "subprocess"
        ):
            continue
        if target.id in returncode_names:
            safe_lines.add(node.lineno)

    # Also mark bare Expr statements that are NOT assignments as always flagged.
    # Keep only results not in safe_lines.
    results = [r for r in results if r.line not in safe_lines]
    return results


_PYTEST_FIXTURES = frozenset(
    {"tmp_path", "tmpdir", "capsys", "capfd", "monkeypatch", "caplog"}
)
# `request` is also the usual name of a web handler's or a model client's argument,
# so it marks pytest's fixture only where the function uses what that fixture has.
_REQUEST_FIXTURE_ATTRS = frozenset(
    {"param", "node", "config", "getfixturevalue", "addfinalizer", "fixturename"}
)


def _uses_request_fixture(fn) -> bool:
    return any(
        isinstance(n, pyast.Attribute)
        and n.attr in _REQUEST_FIXTURE_ATTRS
        and isinstance(n.value, pyast.Name)
        and n.value.id == "request"
        for n in pyast.walk(fn)
    )


def _is_test_helper(fn) -> bool:
    """A function that takes a pytest fixture or raises AssertionError itself is test
    code: there an exception is the failure signal, not a bug."""
    if fn is None:
        return False
    a = fn.args
    names = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
    if names & _PYTEST_FIXTURES:
        return True
    if "request" in names and _uses_request_fixture(fn):
        return True
    for n in pyast.walk(fn):
        if isinstance(n, pyast.Raise) and n.exc is not None:
            e = n.exc.func if isinstance(n.exc, pyast.Call) else n.exc
            if isinstance(e, pyast.Name) and e.id == "AssertionError":
                return True
    return False


def _explicit_check_false(call) -> bool:
    return any(
        kw.arg == "check"
        and isinstance(kw.value, pyast.Constant)
        and kw.value.value is False
        for kw in call.keywords
    )


def _output_used_after(fn, name: str, after: int) -> bool:
    """name.stdout / name.stderr is read anywhere after line `after`."""
    for n in pyast.walk(fn):
        if (
            isinstance(n, pyast.Attribute)
            and n.attr in ("stdout", "stderr")
            and isinstance(n.value, pyast.Name)
            and n.value.id == name
            and getattr(n, "lineno", 0) > after
        ):
            return True
    return False


def _output_iterated_after(fn, name: str, after: int) -> bool:
    """The output is only iterated (a for loop or comprehension over name.stdout...):
    a failed command yields no lines, so it degrades to finding nothing."""
    for n in pyast.walk(fn):
        it = None
        if isinstance(n, pyast.For) and getattr(n, "lineno", 0) > after:
            it = n.iter
        elif isinstance(n, pyast.comprehension):
            it = n.iter
        if it is None:
            continue
        for x in pyast.walk(it):
            if (
                isinstance(x, pyast.Attribute)
                and x.attr in ("stdout", "stderr")
                and isinstance(x.value, pyast.Name)
                and x.value.id == name
                and getattr(x, "lineno", 0) > after
            ):
                return True
    return False


SUBPROCESS_EXIT_CODE_UNCHECKED = FailureMode(
    name="subprocess_exit_code_unchecked",
    description=(
        "subprocess.run() / subprocess.call() / subprocess.Popen() called without "
        "`check=True` and without testing `.returncode`. A non-zero exit code is "
        "silently ignored, hiding command failures. Use `check=True` or explicitly "
        "test `result.returncode != 0`."
    ),
    check=None,
    file_check=_scan_file_subprocess_exit_code,
)


# ---------------------------------------------------------------------------
# Failure mode: sheaf_llm_unguarded (interprocedural)
#
# Detects: LLM response attribute accesses (.choices[0], .content[0]) that are
# unguarded even after propagating guards across call boundaries using sheaf-
# cohomological transport (Ȟ¹ rank on the guard site graph).
#
# This mode complements llm_response_unguarded: it catches cases where the
# guard is inside a helper function rather than at the access site.
#
# Pre-check: files without 'choices' or 'content' text are skipped instantly
# to keep full-codebase scan speed acceptable.
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _scan_file_sheaf_llm_unguarded(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
    except OSError:
        return []

    # Fast skip — sheaf only looks for LLM response attribute access patterns
    if "choices" not in source and "content" not in source:
        return []

    try:
        from .pact_sheaf import check_file as _sheaf_check
    except ImportError:
        try:
            from pact_sheaf import check_file as _sheaf_check  # type: ignore[no-redef]
        except ImportError:
            return []

    results: list[FailureEvidence] = []
    for v in _sheaf_check(path, interprocedural=True):
        if v.guarded:
            continue
        results.append(
            FailureEvidence(
                mode_name="sheaf_llm_unguarded",
                file=v.file,
                line=v.line,
                call=f"{v.var_name}.{v.attr}[0]",
                message=(
                    f"'{v.var_name}.{v.attr}[0]' is unguarded in '{v.func}' "
                    f"and in all functions that call it — "
                    "no guard found anywhere in the call chain"
                ),
                spec_id=v.spec_id,
            )
        )
    return results


SHEAF_LLM_UNGUARDED = FailureMode(
    name="sheaf_llm_unguarded",
    description=(
        "LLM response attribute access (.choices[0], .content[0]) that is unguarded "
        "in this function and in all functions that call it. "
        "At least one independent guard is missing from the call chain."
    ),
    check=None,
    file_check=_scan_file_sheaf_llm_unguarded,
)


# ---------------------------------------------------------------------------
# Failure mode: llm_response_unguarded_flow (branch conditions)
#
# Same bug class as llm_response_unguarded, judged by what the branch
# conditions mean on each path (flow_guard.py) instead of whether the
# variable's name appears in an if-test. Every `X.choices[0]` read is a source.
# Scored against labelled cases in bench/llm_choices (docs/flow-guard.md).
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _scan_file_llm_response_flow(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            if "choices" not in fh.read():
                return []
    except OSError:
        return []
    try:
        from .flow_guard import unsafe_reads as _unsafe
    except ImportError:
        try:
            from flow_guard import unsafe_reads as _unsafe  # type: ignore[no-redef]
        except ImportError:
            return []
    return [
        FailureEvidence(
            mode_name="llm_response_unguarded_flow",
            file=path,
            line=r["line"],
            call=r["code"],
            message=(
                f"'{r['code']}' is read on a path where the list is not known to be "
                "non-empty — an empty or filtered LLM response raises IndexError here"
            ),
            spec_id="openai-chat#choices-nonempty",
        )
        for r in _unsafe(path)
    ]


LLM_RESPONSE_UNGUARDED_FLOW = FailureMode(
    name="llm_response_unguarded_flow",
    description=(
        "`X.choices[0]` read on a path where no branch condition implies the list is "
        "non-empty (path-sensitive; conditions judged by evaluating them on [])."
    ),
    check=None,
    file_check=_scan_file_llm_response_flow,
)


# ---------------------------------------------------------------------------
# json_loads_unguarded — json.loads() without try/except catching decode errors
# ---------------------------------------------------------------------------


_JSON_ERRORS = frozenset(
    {"ValueError", "Exception", "BaseException", "JSONDecodeError"}
)


def _names_json_error(t) -> bool:
    """ValueError, Exception, BaseException, or JSONDecodeError under any path
    (`JSONDecodeError`, `json.JSONDecodeError`, `json.decoder.JSONDecodeError`)."""
    if isinstance(t, pyast.Name):
        return t.id in _JSON_ERRORS
    if isinstance(t, pyast.Attribute):
        return t.attr == "JSONDecodeError"
    if isinstance(t, pyast.Tuple):
        return any(_names_json_error(e) for e in t.elts)
    return False


def _try_catches_json_error(handler: pyast.ExceptHandler) -> bool:
    """True if except handler catches a JSON decode error, ValueError, or Exception."""
    if handler.type is None:  # bare except:
        return True
    return _names_json_error(handler.type)


def _is_in_json_guarded_try(
    node: pyast.AST, parent_map: dict[pyast.AST, pyast.AST]
) -> bool:
    """True if node lives in a try body whose handlers catch JSON decode errors."""
    current: pyast.AST = node
    while current in parent_map:
        parent = parent_map[current]
        if isinstance(parent, pyast.Try):
            if current in parent.body:
                for handler in parent.handlers:
                    if _try_catches_json_error(handler):
                        return True
        current = parent
    return False


@functools.lru_cache(maxsize=None)
def _scan_file_json_loads_unguarded(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
    except OSError:
        return []
    if "loads" not in source:
        return []
    try:
        tree = pyast.parse(source, filename=path)
    except SyntaxError:
        return []

    parent_map: dict[pyast.AST, pyast.AST] = {}
    for node in pyast.walk(tree):
        for child in pyast.iter_child_nodes(node):
            parent_map[child] = node

    modules, loads_names = {"json"}, set()
    for n in pyast.walk(tree):
        if isinstance(n, pyast.Import):
            modules |= {a.asname for a in n.names if a.name == "json" and a.asname}
        elif isinstance(n, pyast.ImportFrom) and n.module == "json":
            loads_names |= {a.asname or a.name for a in n.names if a.name == "loads"}

    results: list[FailureEvidence] = []
    for node in pyast.walk(tree):
        if not isinstance(node, pyast.Call):
            continue
        func = node.func
        if not (
            (
                isinstance(func, pyast.Attribute)
                and func.attr == "loads"
                and isinstance(func.value, pyast.Name)
                and func.value.id in modules
            )
            or (isinstance(func, pyast.Name) and func.id in loads_names)
        ):
            continue
        if _is_in_json_guarded_try(node, parent_map):
            continue
        if _in_test_function(node, parent_map):
            continue
        if _is_test_helper(_enclosing_function(node, parent_map)):
            continue
        if node.args and _json_source_is_own(
            node.args[0], _enclosing_function(node, parent_map), node.lineno
        ):
            continue
        arg_src = pyast.unparse(node.args[0]) if node.args else "..."
        results.append(
            FailureEvidence(
                mode_name="json_loads_unguarded",
                file=path,
                line=node.lineno,
                call=f"json.loads({arg_src})",
                message=(
                    "json.loads() without try/except json.JSONDecodeError — "
                    "LLM/API output is often invalid JSON; crashes with ValueError"
                ),
            )
        )
    return results


JSON_LOADS_UNGUARDED = FailureMode(
    name="json_loads_unguarded",
    description=(
        "json.loads() call without a surrounding try/except that catches "
        "json.JSONDecodeError or ValueError. LLM and API responses frequently "
        "return malformed JSON; an unguarded parse raises ValueError at runtime."
    ),
    check=None,
    file_check=_scan_file_json_loads_unguarded,
)


# ---------------------------------------------------------------------------
# llm_tool_call_unvalidated — a model-chosen tool name or tool arguments reach a
# dangerous operation (file path, module import, shell, eval/exec, SQL, network
# URL, getattr) with no allowlist or validation in the function first.
#
#   name = call.function.name
#   path = os.path.join("tools", name)          <- "../../x" walks out of tools/
#   spec_from_file_location(name, path)         <- and imports what it finds
#
# Counts as validated: the value (or one derived from it) appears earlier in a
# condition as `x in ALLOWED` / `x not in ...` / `x == "literal"`, or is passed to
# a validator (model_validate, validate, fullmatch, match, parse_obj).
# ---------------------------------------------------------------------------

_TOOL_SINK_ATTRS = {
    "join",  # os.path.join
    "open",
    "remove",
    "unlink",
    "rmtree",
    "system",
    "popen",
    "run",
    "call",
    "Popen",
    "check_output",
    "spec_from_file_location",
    "import_module",
    "execute",
    "executemany",
    "get",
    "post",
    "put",
    "delete",
    "request",
}
_TOOL_SINK_MODULES = {
    "os",
    "os.path",
    "shutil",
    "subprocess",
    "importlib",
    "importlib.util",
    "requests",
    "httpx",
}
_TOOL_SINK_NAMES = {"eval", "exec", "compile", "__import__", "open", "getattr"}
_VALIDATORS = {"model_validate", "validate", "fullmatch", "match", "parse_obj"}


def _is_tool_source(n) -> bool:
    """X.function.name / X.function.arguments, or X["function"]["name" | "arguments"]."""
    if (
        isinstance(n, pyast.Attribute)
        and n.attr in ("name", "arguments")
        and isinstance(n.value, pyast.Attribute)
        and n.value.attr == "function"
    ):
        return True
    if (
        isinstance(n, pyast.Subscript)
        and isinstance(n.slice, pyast.Constant)
        and n.slice.value in ("name", "arguments")
        and isinstance(n.value, pyast.Subscript)
        and isinstance(n.value.slice, pyast.Constant)
        and n.value.slice.value == "function"
    ):
        return True
    return False


def _tool_sink(call) -> bool:
    f = call.func
    if isinstance(f, pyast.Name):
        return f.id in _TOOL_SINK_NAMES
    if isinstance(f, pyast.Attribute) and f.attr in _TOOL_SINK_ATTRS:
        owner = pyast.unparse(f.value)
        if owner in _TOOL_SINK_MODULES:
            return True
        # cursor.execute(...) / conn.execute(...): SQL from the model. A sandbox
        # executor's .execute(code=...) is the feature, not an injection.
        return f.attr in ("execute", "executemany") and bool(
            re.search(r"(cursor|conn|connection|db|session|engine)$", owner, re.I)
        )
    return False


def _bound_names(t) -> list:
    """Names an assignment target binds: x, or the names in (a, b) / [a, *b]."""
    if isinstance(t, pyast.Name):
        return [t.id]
    if isinstance(t, pyast.Starred):
        return _bound_names(t.value)
    if isinstance(t, (pyast.Tuple, pyast.List)):
        return [x for e in t.elts for x in _bound_names(e)]
    return []


_URL_SINK_OWNERS = {"requests", "httpx"}


def _sink_args(call) -> list:
    """Only the argument that makes a sink dangerous: getattr's attribute name, a
    request's URL. Elsewhere every argument counts."""
    f = call.func
    if isinstance(f, pyast.Name) and f.id == "getattr":
        return list(call.args[1:2]) + [
            k.value for k in call.keywords if k.arg == "name"
        ]
    if isinstance(f, pyast.Attribute) and pyast.unparse(f.value) in _URL_SINK_OWNERS:
        first = call.args[1:2] if f.attr == "request" else call.args[0:1]
        return list(first) + [k.value for k in call.keywords if k.arg == "url"]
    return list(call.args) + [k.value for k in call.keywords]


def _tainted_names(fn) -> set:
    """Names that hold a model-chosen tool name or arguments, or values built from them."""
    tainted: set = set()
    changed = True
    while changed:
        changed = False
        for n in pyast.walk(fn):
            if isinstance(n, (pyast.Assign, pyast.AnnAssign)) and n.value is not None:
                v = n.value
                dirty = any(_is_tool_source(x) for x in pyast.walk(v)) or bool(
                    _names_in(v) & tainted
                )
                if dirty:
                    targets = n.targets if isinstance(n, pyast.Assign) else [n.target]
                    for t in targets:
                        # `x = ...` and `a, b = ...` taint the names; `obj.attr = ...`
                        # or `d[k] = ...` taints neither obj nor d as a whole.
                        for x in _bound_names(t):
                            if x not in tainted:
                                tainted.add(x)
                                changed = True
            elif isinstance(n, pyast.For):
                if (
                    bool(_names_in(n.iter) & tainted)
                    or any(_is_tool_source(x) for x in pyast.walk(n.iter))
                    or (
                        isinstance(n.iter, pyast.Call)
                        and isinstance(n.iter.func, pyast.Attribute)
                        and n.iter.func.attr == "items"
                        and bool(_names_in(n.iter.func.value) & tainted)
                    )
                ):
                    for x in pyast.walk(n.target):
                        if isinstance(x, pyast.Name) and x.id not in tainted:
                            tainted.add(x.id)
                            changed = True
    return tainted


def _validated(fn, tainted: set, before: int) -> set:
    """Tainted names an allowlist test or a validator checks before line `before`."""
    ok: set = set()
    for n in pyast.walk(fn):
        if getattr(n, "lineno", before) >= before:
            continue
        if isinstance(n, pyast.Compare) and any(
            isinstance(op, (pyast.In, pyast.NotIn, pyast.Eq, pyast.NotEq))
            for op in n.ops
        ):
            sides = [n.left] + list(n.comparators)
            if any(isinstance(sd, pyast.Constant) for sd in sides) or any(
                isinstance(op, (pyast.In, pyast.NotIn)) for op in n.ops
            ):
                ok |= _names_in(n.left) & tainted
        if isinstance(n, pyast.Call):
            f = n.func
            fname = f.attr if isinstance(f, pyast.Attribute) else getattr(f, "id", "")
            if fname in _VALIDATORS:
                for a in list(n.args) + [k.value for k in n.keywords]:
                    ok |= _names_in(a) & tainted
    return ok


@functools.lru_cache(maxsize=None)
def _scan_file_llm_tool_call(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
    except OSError:
        return []
    if "function" not in source:
        return []
    try:
        tree = pyast.parse(source, filename=path)
    except SyntaxError:
        return []
    results: list[FailureEvidence] = []
    for fn in pyast.walk(tree):
        if not isinstance(fn, (pyast.FunctionDef, pyast.AsyncFunctionDef)):
            continue
        tainted = _tainted_names(fn)
        for n in pyast.walk(fn):
            if not isinstance(n, pyast.Call) or not _tool_sink(n):
                continue
            used = set()
            direct = False
            for a in _sink_args(n):
                used |= _names_in(a) & tainted
                direct = direct or any(_is_tool_source(x) for x in pyast.walk(a))
            if not used and not direct:
                continue
            if used and not direct and used <= _validated(fn, tainted, n.lineno):
                continue
            results.append(
                FailureEvidence(
                    mode_name="llm_tool_call_unvalidated",
                    file=path,
                    line=n.lineno,
                    call=pyast.unparse(n.func),
                    message=(
                        "a tool name or arguments chosen by the model reach "
                        f"`{pyast.unparse(n.func)}` with no allowlist or validation "
                        "first — a prompt injection can steer it"
                    ),
                )
            )
    return results


LLM_TOOL_CALL_UNVALIDATED = FailureMode(
    name="llm_tool_call_unvalidated",
    description=(
        "A model-chosen tool name or tool arguments reach a file path, import, "
        "shell, eval/exec, SQL, network URL or getattr without an allowlist or "
        "validation first. Prompt injection can steer what the agent touches."
    ),
    check=None,
    file_check=_scan_file_llm_tool_call,
)


# ---------------------------------------------------------------------------
# Failure mode: timeout_not_set
#
# Detects: requests.get/post/put/delete/patch/head/request() and the httpx
# equivalents called without a `timeout` keyword argument.
#
# Without timeout the call blocks indefinitely when the server is slow, down,
# or rate-limiting — a common reliability bug in AI/LLM code that calls
# external APIs.  The fix is adding `timeout=<seconds>`.
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _scan_file_timeout_not_set(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
    except OSError:
        return []

    # Fast pre-check — most files won't import requests or httpx
    if "requests." not in source and "httpx." not in source:
        return []

    try:
        tree = pyast.parse(source, filename=path)
    except SyntaxError:
        return []

    _HTTP_LIBS = frozenset({"requests", "httpx"})
    _HTTP_METHODS = frozenset(
        {"get", "post", "put", "delete", "patch", "head", "request"}
    )

    results: list[FailureEvidence] = []
    for node in pyast.walk(tree):
        if not isinstance(node, pyast.Call):
            continue
        func = node.func
        if not isinstance(func, pyast.Attribute):
            continue
        if func.attr not in _HTTP_METHODS:
            continue
        if not isinstance(func.value, pyast.Name):
            continue
        if func.value.id not in _HTTP_LIBS:
            continue
        # Skip if a timeout keyword is already present
        if any(kw.arg == "timeout" for kw in node.keywords):
            continue
        lib = func.value.id
        method = func.attr
        results.append(
            FailureEvidence(
                mode_name="timeout_not_set",
                file=path,
                line=node.lineno,
                call=f"{lib}.{method}",
                message=(
                    f"{lib}.{method}() called without timeout — "
                    "blocks indefinitely on slow/unresponsive servers"
                ),
            )
        )
    return results


def _check_timeout_not_set(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return _scan_file_timeout_not_set(call.file)


TIMEOUT_NOT_SET = FailureMode(
    name="timeout_not_set",
    description=(
        "requests.* or httpx.* HTTP call without a timeout keyword argument. "
        "Hangs indefinitely when the server is slow or unreachable. "
        "Fix: add timeout=<seconds> (e.g. timeout=30)."
    ),
    check=_check_timeout_not_set,
    file_check=_scan_file_timeout_not_set,
)


# ---------------------------------------------------------------------------
# eager_any_guard — any([expr_with_subscript, ...]) defeats short-circuit
# ---------------------------------------------------------------------------
# any([a, b, c]) evaluates ALL elements before calling any().
# If b or c contains a subscript access (e.g. x[0].attr), it will raise
# IndexError/KeyError even when a is True — defeating the guard's purpose.
# Correct form: `a or b or c` (short-circuit evaluation).
#
# Detected pattern:
#   Call(func=Name('any'|'all'), args=[List([..., Subscript(...), ...])])
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _scan_file_eager_any_guard(path: str) -> list[FailureEvidence]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
    except OSError:
        return []

    if "any(" not in source and "all(" not in source:
        return []

    try:
        tree = pyast.parse(source, filename=path)
    except SyntaxError:
        return []

    def _contains_subscript(node) -> bool:
        for child in pyast.walk(node):
            if isinstance(child, pyast.Subscript):
                return True
        return False

    results: list[FailureEvidence] = []
    for node in pyast.walk(tree):
        if not isinstance(node, pyast.Call):
            continue
        func = node.func
        if not isinstance(func, pyast.Name) or func.id not in ("any", "all"):
            continue
        if not node.args or not isinstance(node.args[0], pyast.List):
            continue
        list_node = node.args[0]
        if len(list_node.elts) < 2:
            continue
        # Flag if any element contains a Subscript — eager evaluation will
        # raise before any() can short-circuit
        if any(_contains_subscript(elt) for elt in list_node.elts):
            fn_name = func.id
            results.append(
                FailureEvidence(
                    mode_name="eager_any_guard",
                    file=path,
                    line=node.lineno,
                    call=f"{fn_name}([...])",
                    message=(
                        f"{fn_name}() called with a list literal containing subscript "
                        "accesses — the list is fully evaluated before short-circuiting "
                        f"can occur; use `{' or ' if fn_name == 'any' else ' and '}` instead"
                    ),
                )
            )
    return results


def _check_eager_any_guard(
    call: CallSite,
    models: dict[str, ModelManifest],
    functions: dict[str, FunctionManifest],
) -> list[FailureEvidence]:
    return []


EAGER_ANY_GUARD = FailureMode(
    name="eager_any_guard",
    description=(
        "any([expr1, expr2, ...]) with subscript accesses — list literal is "
        "fully evaluated before any() is called, so subscripts raise before "
        "the guard fires. Use `expr1 or expr2 or ...` instead."
    ),
    check=_check_eager_any_guard,
    file_check=_scan_file_eager_any_guard,
)


# ---------------------------------------------------------------------------
# Registry — all active failure modes
# ---------------------------------------------------------------------------

DEFAULT_MODES: list[FailureMode] = [
    REQUIRED_FIELD_MISSING,
    REQUIRED_ARG_MISSING,
    OPTIONAL_DEREF,
    BARE_EXCEPT,
    SAVE_WITHOUT_UPDATE_FIELDS,
    MUTABLE_DEFAULT_ARG,
    MISSING_AWAIT,
    FORMAT_ARG_MISMATCH,
    LLM_RESPONSE_UNGUARDED,
    UNVALIDATED_LOOKUP_CHAIN,
    PROMPT_INJECTION_RISK,
    ASYNCIO_RUN_IN_ASYNC,
    FALSY_OR_ZERO_ELISION,
    SUBPROCESS_EXIT_CODE_UNCHECKED,
    SHEAF_LLM_UNGUARDED,
    LLM_RESPONSE_UNGUARDED_FLOW,
    JSON_LOADS_UNGUARDED,
    LLM_TOOL_CALL_UNVALIDATED,
    TIMEOUT_NOT_SET,
    EAGER_ANY_GUARD,
]

_CACHED_SCANNERS = [
    _scan_file_optional_deref,
    _scan_file_bare_except,
    _scan_file_mutable_defaults,
    _scan_file_missing_await,
    _scan_file_format_mismatch,
    _scan_file_llm_response_unguarded,
    _scan_file_unvalidated_lookup_chain,
    _scan_file_prompt_injection_risk,
    _scan_file_asyncio_run_in_async,
    _scan_file_falsy_or_zero_elision,
    _scan_file_subprocess_exit_code,
    _scan_file_sheaf_llm_unguarded,
    _scan_file_llm_response_flow,
    _scan_file_json_loads_unguarded,
    _scan_file_llm_tool_call,
    _scan_file_timeout_not_set,
    _scan_file_eager_any_guard,
]


def clear_file_caches() -> None:
    """Clear all per-file LRU caches so the next check_codebase sees fresh results.

    Call this after heal modifies files — otherwise stale cached violations
    will reappear in the next iteration and exhaust the synthesis tool loop.
    """
    for fn in _CACHED_SCANNERS:
        fn.cache_clear()
```

=== FILE: test_round_import_toplevel.py ===
```python
"""bare_except: importing an optional top-level package is a probe; importing a
dotted path names the project's own module, whose errors are bugs."""

import textwrap

from .failure_mode import _scan_file_bare_except


def test_dotted_import_reported_top_level_quiet(tmp_path):
    p = tmp_path / "imp.py"
    p.write_text(textwrap.dedent("""
            def load_plugins():
                try:
                    import app.plugins.builtin
                except Exception:
                    pass
            def has_yaml():
                try:
                    import yaml
                except Exception:
                    pass
            """))
    assert [f.line for f in _scan_file_bare_except(str(p))] == [5]
```
