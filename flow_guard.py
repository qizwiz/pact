"""
flow_guard.py — branch-condition guard check for unguarded `X.choices[0]` reads.

Why this exists (scored in docs/flow-guard.md): `llm_response_unguarded` treats a
variable as an LLM response only when it is assigned from a call named create/chat/
invoke/..., and treats it as guarded when its name appears in any earlier `if` test.
On 360 labelled cases and three hand-triaged repos it found 0 of 39 real bugs and
flagged none of the 75 deliberately broken checks. This module changes both halves:

SOURCE  every `X.choices[0]` read counts. The field name already says "LLM response";
        a name-resolved call graph missed reads that dynamic dispatch reaches.
GUARD   walk each function in order, carrying facts like "X.choices is non-empty".
        A fact comes from a branch whose condition implies it on this path: a true
        test, a false test before an early exit, `and`/`or` short-circuit, a boolean
        alias (`has = bool(x.choices)`), or an object built with a non-empty list.
        Reassignment kills a fact. A read inside a same-function try whose handler
        catches IndexError/Exception is reported as "handled", not "unsafe".
MEANING "non-empty" has exactly one counterexample: the empty list. So a condition
        that depends only on the list implies non-empty iff it is False on `[]` (and
        True on some list, so the credit is not vacuous). The condition is evaluated
        on `[]`, with only constants and whitelisted builtins allowed; anything else
        falls back to the hand-written rules below. No list of forms is needed for
        `len(x) == 1`, `x != []`, `not len(x) < 1`, `next(iter(x), None) is not None`.

Limits: one function at a time (plus one-level "returns a built response" summaries),
no aliasing through containers, no facts from callers. Those give false alarms, they
never hide a read.
"""

from __future__ import annotations

import ast
import copy
from pathlib import Path

CATCHES = {
    "IndexError",
    "LookupError",
    "AttributeError",
    "Exception",
    "BaseException",
    "TypeError",
}


def key(e):
    return ast.unparse(e).replace(" ", "")


def roots(k):
    return k.split(".")[0].split("[")[0].split("(")[0]


def is_choices_list(e):
    return key(e).split(".")[-1] in ("choices",) or (
        isinstance(e, ast.Name) and e.id.lstrip("_").endswith("choices")
    )


def nonempty_list(e, lists):
    if isinstance(e, (ast.List, ast.Tuple)) and e.elts:
        return True
    return isinstance(e, ast.Name) and e.id in lists


class Summaries:
    """Functions in this file whose every return is an object built with a non-empty choices list."""

    def __init__(self, mod):
        self.good = set()
        for f in ast.walk(mod):
            if isinstance(
                f, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and self._returns_built(f):
                self.good.add(f.name)

    def _returns_built(self, f):
        lists, built = set(), set()
        for n in ast.walk(f):
            if (
                isinstance(n, ast.Assign)
                and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
            ):
                if nonempty_list(n.value, set()):
                    lists.add(n.targets[0].id)
        for n in ast.walk(f):
            if (
                isinstance(n, ast.Assign)
                and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and built_call(n.value, lists)
            ):
                built.add(n.targets[0].id)
        rets = [n for n in ast.walk(f) if isinstance(n, ast.Return)]
        return bool(rets) and all(
            r.value is not None
            and (
                built_call(r.value, lists)
                or (isinstance(r.value, ast.Name) and r.value.id in built)
            )
            for r in rets
        )


def built_call(e, lists):
    return isinstance(e, ast.Call) and any(
        k.arg == "choices" and nonempty_list(k.value, lists) for k in e.keywords
    )


class Flow:
    def __init__(self, summaries):
        self.S = summaries
        self.sites = []  # (node, status, reason)

    # ---- facts implied by a test being true/false ----
    def implied(self, t, pol, aliases):
        if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
            return self.implied(t.operand, not pol, aliases)
        if isinstance(t, ast.BoolOp):
            if isinstance(t.op, ast.And) and pol:
                return set().union(*(self.implied(v, True, aliases) for v in t.values))
            if isinstance(t.op, ast.Or) and not pol:
                return set().union(*(self.implied(v, False, aliases) for v in t.values))
            return set()
        if isinstance(t, ast.NamedExpr):
            return self.implied(t.value, pol, aliases)
        if isinstance(t, ast.Call) and isinstance(t.func, ast.Name):
            if t.func.id == "bool" and t.args:
                return self.implied(t.args[0], pol, aliases)
            if t.func.id == "len" and t.args and pol:
                return {key(t.args[0])}
            if (
                t.func.id == "getattr"
                and len(t.args) >= 2
                and pol
                and isinstance(t.args[1], ast.Constant)
            ):
                return {key(t.args[0]) + "." + str(t.args[1].value)}
            return set()
        if isinstance(t, ast.Compare) and len(t.ops) == 1:
            lhs, op, r = t.left, t.ops[0], t.comparators[0]
            if (
                isinstance(lhs, ast.Call)
                and isinstance(lhs.func, ast.Name)
                and lhs.func.id == "len"
                and lhs.args
                and isinstance(r, ast.Constant)
                and isinstance(r.value, int)
            ):
                n, k = r.value, key(lhs.args[0])
                says_nonempty = {
                    ast.Gt: n >= 0,
                    ast.GtE: n >= 1,
                    ast.NotEq: n == 0,
                }.get(type(op))
                says_empty = {ast.Eq: n == 0, ast.Lt: n <= 1, ast.LtE: n <= 0}.get(
                    type(op)
                )
                if (pol and says_nonempty) or (not pol and says_empty):
                    return {k}
            return set()
        if isinstance(t, ast.Name) and t.id in aliases:
            return ({key(t)} if pol else set()) | self.implied(
                aliases[t.id], pol, {k: v for k, v in aliases.items() if k != t.id}
            )
        if isinstance(t, (ast.Attribute, ast.Name, ast.Subscript)) and pol:
            return {key(t)}
        return set()

    # ---- expressions ----
    def expr(self, e, facts, aliases, handled):
        if e is None:
            return
        if isinstance(e, ast.BoolOp):
            f = set(facts)
            for v in e.values:
                self.expr(v, f, aliases, handled)
                f |= self.implied(v, isinstance(e.op, ast.And), aliases)
            return
        if isinstance(e, ast.IfExp):
            self.expr(e.test, facts, aliases, handled)
            self.expr(
                e.body, facts | self.implied(e.test, True, aliases), aliases, handled
            )
            self.expr(
                e.orelse, facts | self.implied(e.test, False, aliases), aliases, handled
            )
            return
        if isinstance(e, (ast.Lambda,)):
            return
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            # Each `for` rebinds its target; each `if` filter holds for everything after
            # it, so `x.choices[0] for x in xs if x.choices` reads a non-empty list.
            f = set(facts)
            for c in e.generators:
                self.expr(c.iter, f, aliases, handled)
                bound = {
                    n.id
                    for n in ast.walk(c.target)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                }
                f = self.drop(f, bound)
                for cond in c.ifs:
                    self.expr(cond, f, aliases, handled)
                    f = f | self.implied(cond, True, aliases)
            if isinstance(e, ast.DictComp):
                self.expr(e.key, f, aliases, handled)
                self.expr(e.value, f, aliases, handled)
            else:
                self.expr(e.elt, f, aliases, handled)
            return
        if (
            isinstance(e, ast.Subscript)
            and is_choices_list(e.value)
            and isinstance(e.slice, ast.Constant)
            and e.slice.value == 0
        ):
            k = key(e.value)
            if k in facts:
                self.sites.append((e, "safe", "non-empty on this path"))
            elif handled:
                self.sites.append((e, "handled", handled))
            else:
                self.sites.append((e, "unsafe", ""))
        for c in ast.iter_child_nodes(e):
            if isinstance(c, ast.expr):
                self.expr(c, facts, aliases, handled)
            elif isinstance(c, ast.comprehension):
                for x in [c.iter, c.target] + c.ifs:
                    self.expr(x, facts, aliases, handled)
            elif isinstance(c, ast.keyword):
                self.expr(c.value, facts, aliases, handled)

    # ---- statements: returns facts that hold if control falls through ----
    def block(self, stmts, facts, aliases, handled):
        facts = set(facts)
        for s in stmts:
            facts, exits = self.stmt(s, facts, aliases, handled)
            if exits:
                return facts, True
        return facts, False

    def kills(self, stmts):
        names = set()
        for s in stmts:
            for n in ast.walk(s):
                if isinstance(n, (ast.Name)) and isinstance(n.ctx, ast.Store):
                    names.add(n.id)
                if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store):
                    names.add(key(n))
        return names

    def drop(self, facts, names):
        return {
            f
            for f in facts
            if roots(f) not in names
            and not any(f.startswith(n + ".") or f == n for n in names)
        }

    def stmt(self, s, facts, aliases, handled):
        def E(e, f=facts):
            return self.expr(e, f, aliases, handled)

        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not isinstance(s, ast.ClassDef):
                self.function(s)
            else:
                for b in s.body:
                    self.stmt(b, set(), {}, None)
            return facts, False
        if isinstance(s, (ast.Return, ast.Raise)):
            E(getattr(s, "value", None) or getattr(s, "exc", None))
            return facts, True
        if isinstance(s, (ast.Continue, ast.Break)):
            return facts, True
        if isinstance(s, ast.If):
            E(s.test)
            ft, xt = self.block(
                s.body, facts | self.implied(s.test, True, aliases), aliases, handled
            )
            ff, xf = self.block(
                s.orelse, facts | self.implied(s.test, False, aliases), aliases, handled
            )
            if xt and xf:
                return facts, True
            if xt:
                return ff, False
            if xf:
                return ft, False
            return ft & ff, False
        if isinstance(s, (ast.While,)):
            E(s.test)
            k = self.kills(s.body)
            base = self.drop(facts, k)
            self.block(
                s.body, base | self.implied(s.test, True, aliases), aliases, handled
            )
            self.block(s.orelse, base, aliases, handled)
            return base, False
        if isinstance(s, (ast.For, ast.AsyncFor)):
            E(s.iter)
            k = self.kills(s.body) | self.kills(
                [ast.Assign(targets=[s.target], value=ast.Constant(0))]
            )
            base = self.drop(facts, k)
            self.block(s.body, base, aliases, handled)
            self.block(s.orelse, base, aliases, handled)
            return base, False
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for it in s.items:
                E(it.context_expr)
            return self.block(s.body, facts, aliases, handled)
        if isinstance(s, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            names = []
            for h in s.handlers:
                if h.type is None:
                    names.append("bare except")
                else:
                    ts = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
                    names += [
                        key(t).split(".")[-1]
                        for t in ts
                        if key(t).split(".")[-1] in CATCHES
                    ]
            inner = f"try/except {', '.join(names)}" if names else handled
            k = self.kills(s.body)
            fb, xb = self.block(s.body, facts, aliases, inner)
            for h in s.handlers:
                self.block(h.body, self.drop(facts, k), aliases, handled)
            fo, xo = self.block(s.orelse, fb, aliases, handled)
            ff, _ = self.block(s.finalbody, self.drop(facts, k), aliases, handled)
            return self.drop(facts, k), False
        if isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            value = s.value
            E(value)
            targets = s.targets if isinstance(s, ast.Assign) else [s.target]
            names = (
                self.kills([ast.Assign(targets=targets, value=ast.Constant(0))])
                if True
                else set()
            )
            facts = self.drop(facts, names)
            for t in targets:
                if isinstance(t, ast.Name):
                    aliases.pop(t.id, None)
                    if value is not None and (
                        built_call(value, self._lists)
                        or (
                            isinstance(value, ast.Call)
                            and self._callee(value) in self.S.good
                        )
                    ):
                        facts.add(t.id + ".choices")
                    if value is not None and self.implied(value, True, aliases):
                        aliases[t.id] = value
                    if value is not None and nonempty_list(value, set()):
                        self._lists.add(t.id)
            return facts, False
        if isinstance(s, (ast.Expr,)):
            E(s.value)
            return facts, False
        if isinstance(s, ast.Assert):
            E(s.test)
            return facts | self.implied(s.test, True, aliases), False
        if isinstance(s, ast.Match):
            E(s.subject)
            outs = [self.block(c.body, facts, aliases, handled)[0] for c in s.cases]
            return (set.intersection(*outs) if outs else facts), False
        for c in ast.iter_child_nodes(s):
            if isinstance(c, ast.expr):
                E(c)
        return facts, False

    def _callee(self, call):
        f = call.func
        return (
            f.attr
            if isinstance(f, ast.Attribute)
            else (f.id if isinstance(f, ast.Name) else None)
        )

    def function(self, f):
        saved = getattr(self, "_lists", set())
        self._lists = set()
        self.block(f.body, set(), {}, None)
        self._lists = saved

    def module(self, mod):
        self._lists = set()
        self.block(mod.body, set(), {}, None)


# ---------------------------------------------------------------------------
# Meaning by execution: judge a condition by running it on the empty list
# ---------------------------------------------------------------------------

SAFE_FUNCS = {
    "len": len,
    "bool": bool,
    "any": any,
    "all": all,
    "next": next,
    "iter": iter,
    "list": list,
    "tuple": tuple,
    "sum": sum,
    "min": min,
    "max": max,
}
SAMPLES = [[0], [None], [1], ["a"], [1, 2], [0, 0, 0], list(range(7))]
_BANNED = (
    ast.Attribute,
    ast.Lambda,
    ast.ListComp,
    ast.GeneratorExp,
    ast.SetComp,
    ast.DictComp,
    ast.NamedExpr,
    ast.Await,
    ast.Starred,
)


def atom_fn(t):
    """If t depends only on one choices list, return (key, f(list) -> bool), else None."""
    keys = {
        key(n)
        for n in ast.walk(t)
        if isinstance(n, (ast.Attribute, ast.Name)) and is_choices_list(n)
    }
    if len(keys) != 1:
        return None
    k = keys.pop()

    class _Sub(ast.NodeTransformer):
        def generic_visit(self, n):
            if isinstance(n, ast.expr) and key(n) == k:
                return ast.copy_location(ast.Name("__L", ast.Load()), n)
            return super().generic_visit(n)

    body = _Sub().visit(ast.Expression(ast.parse(ast.unparse(t), mode="eval").body))
    for n in ast.walk(body):
        if isinstance(n, ast.Name) and n.id != "__L" and n.id not in SAFE_FUNCS:
            return None
        if isinstance(n, _BANNED):
            return None
        if isinstance(n, ast.Call) and not (
            isinstance(n.func, ast.Name) and n.func.id in SAFE_FUNCS
        ):
            return None
    code = compile(ast.fix_missing_locations(body), "<atom>", "eval")

    def f(v):
        return bool(eval(code, {"__builtins__": {}}, dict(SAFE_FUNCS, __L=v)))

    return k, f




def inline_table(mod):
    """Module-level one-argument helpers whose whole body is `return <expr>`.

    A call to one is replaced by its expression with the argument put in place of the
    parameter, so an atom like `_has(x.choices)` is judged as `bool(x.choices)`. Only
    names defined once in the file qualify, so nothing else can rebind them.
    """
    counts = {}

    def bump(name):
        counts[name] = counts.get(name, 0) + 1

    for n in ast.walk(mod):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bump(n.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bump(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                bump((a.asname or a.name).split(".")[0])
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            for name in n.names:
                bump(name)
    out = {}
    for f in mod.body:
        if not isinstance(f, ast.FunctionDef) or counts.get(f.name) != 1:
            continue
        a = f.args
        if f.decorator_list or len(a.args) != 1 or a.posonlyargs or a.kwonlyargs:
            continue
        if a.vararg or a.kwarg or a.defaults:
            continue
        body = list(f.body)
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body = body[1:]
        if len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value:
            out[f.name] = (a.args[0].arg, body[0].value)
    return out


class _Normalize(ast.NodeTransformer):
    """Rewrite an atom to an equal-truth form that atom_fn can run.

    (n := E) -> E            the walrus's value is E
    getattr(E, "a"[, D]) -> E.a   same value whenever E has the attribute; when it
                                  doesn't, `E.a[0]` fails anyway, not on an empty list
    helper(E) -> its body    see inline_table
    """

    def __init__(self, helpers):
        self.helpers = helpers
        self.depth = 0

    def visit_NamedExpr(self, n):
        return self.visit(n.value)

    def visit_Call(self, n):
        n = self.generic_visit(n)
        f = n.func
        if not isinstance(f, ast.Name) or n.keywords:
            return n
        if (
            f.id == "getattr"
            and len(n.args) in (2, 3)
            and isinstance(n.args[1], ast.Constant)
            and isinstance(n.args[1].value, str)
            and n.args[1].value.isidentifier()
        ):
            return ast.copy_location(
                ast.Attribute(n.args[0], n.args[1].value, ast.Load()), n
            )
        if f.id in self.helpers and len(n.args) == 1 and self.depth < 4:
            param, body = self.helpers[f.id]
            arg = n.args[0]

            class _Put(ast.NodeTransformer):
                def visit_Name(self, m):
                    if m.id == param:
                        return copy.deepcopy(arg)
                    return m

            self.depth += 1
            try:
                return self.visit(_Put().visit(copy.deepcopy(body)))
            finally:
                self.depth -= 1
        return n


def normalize(t, helpers):
    return _Normalize(helpers).visit(copy.deepcopy(t))


class ExecFlow(Flow):
    """Flow, with each condition atom judged by running it on [] where possible."""

    helpers: dict = {}

    def implied(self, t, pol, aliases):
        compound = isinstance(t, (ast.BoolOp, ast.NamedExpr)) or (
            isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not)
        )
        alias = isinstance(t, ast.Name) and t.id in aliases
        if not compound and not alias:
            try:
                a = atom_fn(normalize(t, self.helpers))
            except (SyntaxError, ValueError, RecursionError):
                a = None
            if a is not None:
                k, f = a
                try:
                    on_empty = f([])
                    seen = any(f(s) == pol for s in SAMPLES)
                except Exception:  # an atom that can't run on a list proves nothing
                    return set()
                return {k} if (on_empty != pol and seen) else set()
        return super().implied(t, pol, aliases)


def check_source(source: str, filename: str = "<string>") -> list[dict]:
    """Every `X.choices[0]` read in source, with status safe | handled | unsafe."""
    mod = ast.parse(source, filename=filename)
    fl = ExecFlow(Summaries(mod))
    fl.helpers = inline_table(mod)
    fl.module(mod)
    return [
        dict(line=n.lineno, code=ast.unparse(n)[:90], status=st, why=why)
        for n, st, why in fl.sites
    ]


def check_file(path: str) -> tuple:
    try:
        source = Path(path).read_text(encoding="utf-8", errors="replace")
        return tuple(tuple(sorted(r.items())) for r in check_source(source, path))
    except (SyntaxError, ValueError, RecursionError, OSError):
        return ()


def unsafe_reads(path: str) -> list[dict]:
    return [dict(r) for r in check_file(path) if dict(r)["status"] == "unsafe"]
