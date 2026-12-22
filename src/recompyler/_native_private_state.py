"""Promote fields of one private, non-escaping state machine to locals.

Each method activation gets fresh names. Only a constructor, its optional
initializer and direct calls assigning a result may access the receiver.
"""
import ast
import builtins

from ._native_tree import assigned_name, clone, plain, symbols, walk


def _params(fn):
    return [p.arg for p in (*fn.args.posonlyargs, *fn.args.args)]


def _store(key, expr):
    return ast.Assign(targets=[ast.Name(id=key, ctx=ast.Store())], value=expr)


def _function(s):
    return (isinstance(s, ast.FunctionDef) and not s.decorator_list and not s.type_params
            and not s.returns and not s.args.kwonlyargs and not s.args.vararg and not s.args.kwarg
            and all(isinstance(d, ast.Constant) for d in s.args.defaults)
            and not any(a.annotation for a in (*s.args.posonlyargs, *s.args.args)))


def _declarations(body):
    """Retain imports. Discard only inert definitions and literal dispatch tables."""
    imports, classes, functions = [], {}, {}
    names = set(vars(builtins))
    for s in body:
        if _function(s):
            key = s.name
            functions[key] = s
        elif isinstance(s, ast.ClassDef) and not (s.decorator_list or s.keywords or s.type_params):
            key = s.name
            if s.bases:
                if len(s.bases) != 1 or not isinstance(s.bases[0], ast.Name):
                    return
                base = s.bases[0].id
                if base != "object" and (base not in classes or
                        not all(_function(m) for m in classes[base].body)):
                    return
            if any(not _function(m) and not assigned_name(m) or
                   _function(m) and m.name.startswith("__") and m.name not in (
                       "__init__", "__getitem__", "__setitem__") for m in s.body):
                return
            classes[key] = s
        elif isinstance(s, ast.ImportFrom) and s.module == "array" and not s.level and (
                len(s.names) == 1 and s.names[0].name == "array" and not s.names[0].asname):
            key = "array"
            imports.append(s)
        elif isinstance(s, ast.Import) and len(s.names) == 1 and s.names[0].name == "math" and not s.names[0].asname:
            key = "math"
            imports.append(s)
        elif assigned_name(s) and isinstance(s.value, ast.Dict):
            if any(not isinstance(k, ast.Constant) or type(k.value) is not str for k in s.value.keys):
                return
            for sub in walk(s.value):
                if isinstance(sub, ast.Name) and (sub.id in functions or sub.id in classes):
                    continue
                if not isinstance(sub, (ast.Dict, ast.Tuple, ast.Load, ast.Constant, ast.BinOp, ast.Mult)):
                    return
                if isinstance(sub, ast.BinOp) and not all(isinstance(v, ast.Constant) and type(v.value) is int
                                                          for v in (sub.left, sub.right)):
                    return
            key = assigned_name(s)
        else:
            return
        if key.startswith("__") or key in names:
            return
        names.add(key)
    return imports, classes, functions


def _snapshot(body, receiver):
    # A first unpack often names a local view of a private buffer. Substitute
    # that field directly only when its binding is stable for the whole call.
    match body[0]:
        case ast.Assign(targets=[ast.Tuple(elts=targets)], value=ast.Tuple(elts=values)) if (
                len(targets) == len(values) and all(isinstance(t, ast.Name) for t in targets)
                and all(isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                        and v.value.id == receiver for v in values)):
            pass
        case _:
            return body
    nodes = [n for s in body[1:] for n in walk(s)]
    if len({t.id for t in targets}) != len(targets) or any(t.id == receiver for t in targets):
        return body
    edits, prefix = {}, []
    for t, v in zip(targets, values):
        uses = [n for n in nodes if isinstance(n, ast.Name) and n.id == t.id]
        if (uses and all(isinstance(n.ctx, ast.Load) for n in uses)
                and not any(isinstance(n, ast.Attribute) and n.attr == v.attr
                            and isinstance(n.ctx, ast.Store) for n in nodes)):
            edits.update(dict.fromkeys(uses, v))
        else:
            prefix.append(_store(t.id, v))
    return prefix + clone(body[1:], replacements=edits)


def _inline(fn, args, fields, constants, fresh, output=None):
    if not plain(fn) or len(_params(fn)) != len(args) + 1:
        return
    receiver, *params = _params(fn)
    body = fn.body
    if output:
        body = _snapshot(body, receiver)
        match body[-1:]:
            case [ast.Return(value=ast.expr() as expr)]:
                body = body[:-1] + [_store(output, expr)]
            case [ast.If(test=test, body=[ast.Return(value=ast.expr() as a)],
                         orelse=[ast.Return(value=ast.expr() as b)])]:
                body = body[:-1] + [_store(output, ast.IfExp(test=test, body=a, orelse=b))]
            case _:
                return
    allowed = {"array", "range", "int", "float", "min", "max", "abs"}
    if allowed.intersection(_params(fn)):
        return
    local = {name: next(fresh) for name in params}
    statements = [_store(local[p], arg) for p, arg in zip(params, args)]
    for stmt in body:
        # A field must be initialized by an unconditional assignment. Its
        # binding may never hide a method or a class constant.
        new = None
        if not output and isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if isinstance(target, ast.Attribute) and target.attr not in fields and target.attr not in constants:
                new = target
        edits = {}
        uses = set()
        assigned = set()
        if bound := assigned_name(stmt):
            assigned.add(bound)
        if not output and isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name):
            assigned.add(stmt.target.id)
        for key in assigned - local.keys():
            if any(isinstance(n, ast.Name) and n.id == key and isinstance(n.ctx, ast.Load)
                   for n in walk(stmt.value if isinstance(stmt, ast.Assign) else stmt.iter)):
                return
        for n in walk(stmt):
            if isinstance(n, ast.stmt) and not isinstance(n, (ast.For, ast.If, ast.Assign, ast.AugAssign)):
                return
            if isinstance(n, ast.Attribute):
                if not isinstance(n.value, ast.Name) or n.value.id != receiver or n.attr.startswith("__"):
                    return
                if n is new:
                    slot = next(fresh)
                elif n.attr in fields:
                    slot = fields[n.attr]
                elif n.attr in constants and isinstance(n.ctx, ast.Load):
                    slot = constants[n.attr]
                else:
                    return
                edits[n] = ast.Name(id=slot, ctx=n.ctx)
                uses.add(n.value)
            elif isinstance(n, ast.Name) and n not in uses:
                if n.id == receiver or n.id in allowed and not isinstance(n.ctx, ast.Load):
                    return
                if n.id in allowed:
                    continue
                if n.id == output and isinstance(n.ctx, ast.Store):
                    continue
                if n.id not in local and n.id not in assigned:
                    return
                edits[n] = ast.Name(id=local.setdefault(n.id, next(fresh)), ctx=n.ctx)
            elif isinstance(n, ast.Call):
                if not isinstance(n.func, ast.Name) or n.func.id not in allowed:
                    return
            elif isinstance(n, (ast.Lambda, ast.NamedExpr, ast.comprehension, ast.Yield, ast.YieldFrom)):
                return
        if new:
            fields[new.attr] = edits[new].id
        statements.append(clone(stmt, replacements=edits))
    return statements

def normalize(tree):
    match tree.body[-1]:
        case ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[], args=[expr])) as end:
            pass
        case _:
            return
    if isinstance(expr, ast.Call) and not expr.args and not expr.keywords and (
            isinstance(expr.func, ast.Attribute) and expr.func.attr == "hex"):
        expr = expr.func.value
    if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and not expr.keywords
            and all(isinstance(a, ast.Constant) and type(a.value) in (int, float) for a in expr.args)):
        return
    decls = _declarations(tree.body[:-1])
    if not decls:
        return
    imports, classes, functions = decls
    fn = functions.get(expr.func.id)
    if not fn or not plain(fn) or len(_params(fn)) != len(expr.args):
        return
    match fn.body[0]:
        case ast.Assign(targets=[ast.Name(id=obj)], value=ast.Call(func=ast.Name(id=ctor),
                args=args, keywords=[])) if ctor in classes:
            pass
        case _:
            return
    cls = classes[ctor]
    if (cls.bases and cls.bases[0].id != "object" or obj in _params(fn)
            or any(c != cls and not all(_function(m) for m in c.body) for c in classes.values())):
        return
    fresh = symbols(tree, "_rp_state")
    methods, constants, fields, setup = {}, {}, {}, []
    for member in cls.body:
        if _function(member):
            if member.name in methods or member.name in constants:
                return
            methods[member.name] = member
            continue
        key = assigned_name(member)
        if key.startswith("__") or key in constants or key in methods or key in vars(builtins):
            return
        edits = {}
        for n in walk(member.value):
            if isinstance(n, ast.Name) and n.id in constants:
                edits[n] = ast.Name(id=constants[n.id], ctx=ast.Load())
            elif isinstance(n, ast.Name) and n.id == "float":
                continue
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "float":
                continue
            elif isinstance(n, ast.Constant) and type(n.value) in (int, float):
                continue
            elif not isinstance(n, (ast.Load, ast.BinOp, ast.operator, ast.UnaryOp, ast.unaryop)):
                return
        constants[key] = next(fresh)
        setup.append(_store(constants[key], clone(member.value, replacements=edits)))
    init = methods.get("__init__")
    if not init or not plain(init) or len(_params(init)) != len(args) + 1:
        return
    recv, *params = _params(init)
    for a in args:
        if not (isinstance(a, ast.Name) and a.id in _params(fn)
                or isinstance(a, ast.Constant) and type(a.value) in (int, float)):
            return
    match init.body[0]:
        case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr=method),
                    args=forward, keywords=[])) if name == recv and method in methods:
            if not all(isinstance(a, ast.Name) and a.id in params for a in forward):
                return
            given = [args[params.index(a.id)] for a in forward]
            start = _inline(methods[method], given, fields, constants, fresh)
            if start is None:
                return
            setup.extend(start)
            init = clone(init)
            init.body = init.body[1:]
    extra = _inline(init, args, fields, constants, fresh)
    if extra is None or fields.keys() & methods.keys():
        return
    setup.extend(extra)
    edits = {fn.body[0]: setup}
    allowed = set()
    protected = {ctor, "array", "range", "float", "int", "abs", "min", "max"}
    if obj in protected or protected.intersection(_params(fn)):
        return
    for stmt in fn.body[1:]:
        for n in walk(stmt):
            match n:
                case ast.Assign(targets=[ast.Name(id=result)], value=ast.Call(func=ast.Attribute(
                        value=ast.Name(id=key) as use, attr=method), args=[], keywords=[])) if key == obj:
                    if method not in methods or method.startswith("__"):
                        return
                    out = next(fresh)
                    call = _inline(methods[method], [], fields, constants, fresh, out)
                    if not call:
                        return
                    edits[n] = [*call, _store(result, ast.Name(id=out, ctx=ast.Load()))]
                    allowed.add(use)
                case ast.Name(id=key, ctx=ctx):
                    if (key == obj and n not in allowed or key in protected and not isinstance(ctx, ast.Load)
                            or key in classes or key in functions or key.startswith("__")):
                        return
                case ast.Call(func=ast.Name(id=name)) if name in protected - {ctor}:
                    pass
                case ast.Call(func=ast.Attribute(value=ast.Name(id=name))) if name == obj:
                    pass
                case ast.Call() | ast.NamedExpr() | ast.comprehension():
                    return
                case ast.stmt() if not isinstance(n, (ast.For, ast.While, ast.If, ast.Assign,
                                                       ast.AugAssign, ast.Return, ast.Break, ast.Continue)):
                    return
    if allowed:
        return ast.fix_missing_locations(clone(ast.Module(body=[*imports, fn, end], type_ignores=[]),
                                               replacements=edits))
