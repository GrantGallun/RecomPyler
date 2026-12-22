"""Lift non-escaping local functions into the ordinary native call graph.

Captures are explicit arguments read at each call, after the user's arguments.
The planner still proves the types and supported operations of every function.
"""
import ast

from ._native_tree import CaptureScope, clone, forward_captures, identifier, plain, positional_call, symbols, walk


class _Decline(Exception):
    pass


def _fuse_factories(tree, functions, symbols):
    """Fuse make(a)(b) only when make does no work between evaluating a and b."""
    factories = {}
    for fn in functions:
        body = fn.body[1:] if ast.get_docstring(fn, clean=False) is not None else fn.body
        if (len(body) == 2 and isinstance(body[0], ast.FunctionDef)
                and isinstance(body[1], ast.Return) and isinstance(body[1].value, ast.Name)
                and body[1].value.id == body[0].name):
            factories[fn.name] = fn, body[0], body[1]
    if not factories:
        return
    # A factory's signature can change only if we see *all* its references.
    # Inspect the whole module before lifting any bodies.
    refs, calls = set(), {}
    for node in walk(tree):
        name = identifier(node)
        if name in factories:
            if isinstance(node, ast.Name):
                refs.add(node)
            elif node is not factories[name][0]:
                raise _Decline
        elif isinstance(node, ast.alias) and node.name == "*":
            raise _Decline
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.Match, ast.ExceptHandler)):
            raise _Decline
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Call)
              and isinstance(node.func.func, ast.Name) and node.func.func.id in factories):
            fn, child, _ = factories[node.func.func.id]
            if not positional_call(node.func, fn.args) or not positional_call(node, child.args):
                raise _Decline
            calls[node.func.func] = node
    if refs != calls.keys() or {node.id for node in refs} != factories.keys():
        raise _Decline
    for call in calls.values():
        call.args = call.func.args + call.args
        call.func = call.func.func
    for fn, child, result in factories.values():
        extra = [next(symbols) for _ in (*child.args.posonlyargs, *child.args.args)]
        fn.args.args.extend(ast.arg(arg=name) for name in extra)
        result.value = ast.Call(func=result.value, args=[ast.Name(id=n, ctx=ast.Load()) for n in extra],
                                keywords=[])


class _Scope(CaptureScope):
    def __init__(self, fn, parent=None, site=-1):
        if fn.decorator_list or not plain(fn):
            raise _Decline
        super().__init__(fn, parent, site)
        # Every store makes a name local throughout the function. Only direct
        # assignments and parameters also prove it bound on later statements.
        self.loads, self.direct = [], {}
        for i, stmt in enumerate(fn.body):
            if isinstance(stmt, ast.FunctionDef):
                if stmt.name in self.children:
                    raise _Decline
                self.children[stmt.name] = _Scope(stmt, self, i)
                continue
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        self.bound[target.id] = min(i, self.bound.get(target.id, i))
            for node in walk(stmt):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                     ast.Lambda, ast.comprehension, ast.NamedExpr, ast.Match,
                                     ast.Import, ast.ImportFrom, ast.TypeAlias, ast.AnnAssign,
                                     ast.Nonlocal, ast.Global, ast.Delete, ast.ExceptHandler,
                                     ast.Yield, ast.YieldFrom, ast.Await)):
                    raise _Decline
                if isinstance(node, ast.Name):
                    if node.id in {"locals", "globals", "vars", "dir", "exec", "eval", "super", "__class__"}:
                        raise _Decline
                    if isinstance(node.ctx, ast.Store):
                        self.bound.setdefault(node.id, len(fn.body))
                    elif isinstance(node.ctx, ast.Load):
                        self.loads.append((i, node))
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.direct[node.func] = node
        if self.children.keys() & self.bound.keys():
            raise _Decline

    def collect(self):
        for i, node in self.loads:
            owner = self.resolve(node.id)
            if owner is None:
                continue
            if callee := owner.children.get(node.id):
                if node not in self.direct:
                    raise _Decline
                callee.callers.append((self, i, self.direct[node]))
            elif owner is not self:
                self.required[owner, node.id] = owner.bound[node.id]


def _lift(fn, symbols):
    scopes = [_Scope(fn)]
    for scope in scopes:
        scopes.extend(scope.children.values())
        scope.collect()
        if scope.parent:
            scope.fn.name = next(symbols)
    if not forward_captures(scopes):
        raise _Decline
    for scope in scopes:
        scope.fn.body = [s for s in scope.fn.body if not isinstance(s, ast.FunctionDef)] or [ast.Pass()]
    return [scope.fn for scope in reversed(scopes)]


def normalize(tree, *, factories=True):
    """Return a fresh candidate, or None for unchanged or unproven scopes.

    Set factories=False when a library may have callers outside the module.
    """
    def nested(stmt):
        return isinstance(stmt, ast.FunctionDef) and any(isinstance(s, ast.FunctionDef) for s in stmt.body)

    if not any(map(nested, tree.body)):
        return None
    candidate = clone(tree)
    names = symbols(candidate, "_rp_closure_")
    body = []
    try:
        if factories:
            _fuse_factories(candidate, filter(nested, candidate.body), names)
        for stmt in candidate.body:
            if nested(stmt):
                body.extend(_lift(stmt, names))
            else:
                body.append(stmt)
    except _Decline:
        return None
    candidate.body = body
    return ast.fix_missing_locations(candidate)
