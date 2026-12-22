"""Stream private numeric records through a field-wise reduction.

Constructors and transforms have no observable side effects. Only the
left-fold state survives, and only its numeric representation is printed.
The checked backend still owns every arithmetic operation and fallback.
"""
import ast
import builtins

from ._native_tree import assigned_name, clone, plain, symbols, walk


def _params(fn):
    return [p.arg for p in fn.args.posonlyargs + fn.args.args]


def _name(key, ctx=None):
    return ast.Name(id=key, ctx=ctx or ast.Load())


def _collection(body, size, cls):
    """Prove one construction per index and no intermediate observations."""
    match body:
        case [ast.Assign(targets=[ast.Name(id=owner)], value=ast.ListComp(
                elt=ast.Call(func=ast.Name(id=ctor), args=[ast.Name(id=arg)], keywords=[]),
                generators=[ast.comprehension(target=ast.Name(id=cursor), ifs=[], is_async=0,
                    iter=ast.Call(func=ast.Name(id="range"), args=[ast.Name(id=n)], keywords=[]))])),
              *rest] if n == size and cursor == arg and ctor == cls:
            if cursor in (cls, "range"):
                return
        case [ast.Assign(targets=[ast.Name(id=owner)], value=ast.BinOp(
                left=ast.List(elts=[ast.Constant(value=None)]), op=ast.Mult(), right=ast.Name(id=n))),
              ast.For(target=ast.Name(id=cursor), orelse=[],
                iter=ast.Call(func=ast.Name(id="range"), args=[ast.Name(id=m)], keywords=[]),
                body=[ast.Assign(targets=[ast.Subscript(value=ast.Name(id=data), slice=ast.Name(id=index))],
                     value=ast.Call(func=ast.Name(id=ctor), args=[ast.Name(id=arg)], keywords=[]))]),
              *rest] if n == m == size and data == owner and cursor == index == arg and ctor == cls:
            if cursor in (owner, size, cls, "range"):
                return
        case _:
            return
    stages = []
    if owner in (size, cls, "range") or not rest:
        return
    for stmt in rest[:-1]:
        match stmt:
            case ast.For(target=ast.Name(id=x), iter=ast.Name(id=seq), orelse=[], body=[
                    ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=y), attr=method),
                                           args=[], keywords=[]))]) if x == y and seq == owner and x not in (owner, cls, "range"):
                stages.append(method)
            case _:
                return
    match rest[-1]:
        case ast.Return(value=ast.Call(func=ast.Name(id=reduce), args=[ast.Name(id=data)], keywords=[])) if (
                data == owner and reduce not in {n.id for s in body for n in walk(s)
                                                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
                and reduce != size):
            return stages, reduce


def _fold(fn):
    if len(_params(fn)) != 1:
        return
    seq, = _params(fn)
    match fn.body:
        case [ast.Assign(targets=[ast.Name(id=acc)], value=ast.Subscript(value=ast.Name(id=data),
                  slice=ast.Constant(value=zero))),
              ast.For(target=ast.Name(id=item), orelse=[], iter=ast.Subscript(value=ast.Name(id=tail),
                  slice=ast.Slice(lower=ast.Constant(value=one), upper=None, step=None)),
                  body=[ast.Assign(targets=[ast.Name(id=target)], value=ast.Call(
                      func=ast.Attribute(value=ast.Name(id=recv), attr=method),
                      args=[ast.Name(id=arg)], keywords=[]))]),
              ast.Return(value=ast.Name(id=result))] if (
                  data == seq == tail and acc == target == recv == result and item == arg
                  and len({seq, acc, item}) == 3 and type(zero) is type(one) is int and (zero, one) == (0, 1)):
            return method


def _math(expr, fields, local, calls):
    """Reject accesses to uninitialized fields and calls outside the closed math imports."""
    for node in walk(expr):
        if isinstance(node, ast.Attribute):
            if not isinstance(node.value, ast.Name) or node.value.id not in fields or node.attr not in fields[node.value.id]:
                return False
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in calls or node.keywords:
                return False
        elif isinstance(node, ast.Name):
            if node.id not in local and node.id not in calls and node.id not in fields:
                return False
        elif isinstance(node, ast.Constant):
            if type(node.value) not in (int, float, bool):
                return False
        elif isinstance(node, ast.expr) and not isinstance(node, (
                ast.BinOp, ast.UnaryOp, ast.IfExp, ast.Compare)):
            return False
    return True


def _inline(stmts, receiver, fields, local, calls, fresh, *, init=False):
    """Lower each method's local variables in a separate lexical scope."""
    result = []
    names = set(local)
    for stmt in stmts:
        if not isinstance(stmt, (ast.Assign, ast.AugAssign)) or not _math(stmt.value, fields, names, calls):
            return
        edits = {}
        for node in walk(stmt.value):
            if isinstance(node, ast.Attribute):
                edits[node] = _name(fields[node.value.id][node.attr])
            if isinstance(node, ast.Name) and node.id in local:
                edits[node] = _name(local[node.id])
        value = clone(stmt.value, replacements=edits)
        if any(isinstance(n, ast.Name) and n.id in fields for n in walk(value)):
            return
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id not in fields and target.id not in calls:
                if isinstance(stmt, ast.AugAssign) and target.id not in names:
                    return
                names.add(target.id)
                key = local.setdefault(target.id, next(fresh))
            elif (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                  and target.value.id == receiver and not target.attr.startswith("__")):
                slots = fields[receiver]
                if target.attr not in slots and (not init or isinstance(stmt, ast.AugAssign)):
                    return
                key = slots.setdefault(target.attr, next(fresh))
            else:
                return
            edits[target] = _name(key, ast.Store())
        edits[stmt.value] = value
        result.append(clone(stmt, replacements=edits))
    return result


def _render(fn, fields, result):
    if len(_params(fn)) != 1 or len(fn.body) != 1 or not isinstance(fn.body[0], ast.Return):
        return
    obj, = _params(fn)
    expr = fn.body[0].value
    match expr:
        case ast.BinOp(left=ast.Constant(value=str()), op=ast.Mod(), right=ast.Tuple(elts=values)):
            pass
        case ast.JoinedStr(values=parts):
            values = [p.value for p in parts if isinstance(p, ast.FormattedValue)]
            if any(isinstance(p, ast.FormattedValue) and p.format_spec for p in parts):
                return
        case _:
            return
    edits = {}
    for v in values:
        if not (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                and v.value.id == obj and v.attr in fields):
            return
        edits[v] = ast.Subscript(value=_name(result), slice=ast.Constant(value=list(fields).index(v.attr)),
                                 ctx=ast.Load())
    if edits:
        return clone(expr, replacements=edits)


def normalize(tree):
    """Elide private materialization only for complete, pure numeric pipelines."""
    match tree.body:
        case [*decls, ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[],
                args=[ast.Call(func=ast.Name(id=entry), keywords=[], args=[ast.Constant(value=n)]) as call]))] if (
                type(n) is int and 0 < n <= 1 << 20):
            pass
        case _:
            return
    classes = [s for s in decls if isinstance(s, ast.ClassDef)]
    if len(classes) != 1:
        return
    cls, = classes
    if (cls.type_params or cls.keywords or cls.decorator_list or cls.bases
            and not (len(cls.bases) == 1 and isinstance(cls.bases[0], ast.Name) and cls.bases[0].id == "object")):
        return
    funcs, methods, imports, calls = {}, {}, [], set()
    names = set(vars(builtins))
    slots = None
    for s in decls:
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
            continue
        if isinstance(s, ast.ImportFrom) and s.module == "math" and not s.level:
            for a in s.names:
                if a.asname or a.name in names or a.name not in ("sin", "cos", "sqrt", "fabs"):
                    return
                calls.add(a.name)
                names.add(a.name)
            imports.append(s)
            continue
        if s is cls:
            name = cls.name
        elif isinstance(s, ast.FunctionDef) and plain(s) and not s.decorator_list:
            funcs[s.name] = s
            name = s.name
        elif assigned_name(s) and isinstance(s.value, ast.Constant):
            name = assigned_name(s)
        else:
            return
        if name in names or name.startswith("__"):
            return
        names.add(name)
    for s in cls.body:
        if isinstance(s, ast.FunctionDef) and plain(s) and not s.decorator_list:
            if s.name in methods or s.name.startswith("__") and s.name not in ("__init__", "__repr__"):
                return
            methods[s.name] = s
        elif (assigned_name(s) == "__slots__" and slots is None and isinstance(s.value, ast.Tuple)
              and all(isinstance(v, ast.Constant) and type(v.value) is str for v in s.value.elts)):
            slots = [v.value for v in s.value.elts]
        else:
            return
    init = methods.get("__init__")
    if not init or len(_params(init)) != 2 or "__repr__" not in methods or entry not in funcs:
        return
    run = funcs[entry]
    if len(_params(run)) != 1 or _params(run)[0] in (cls.name, "range"):
        return
    size, = _params(run)
    pipeline = _collection(run.body, size, cls.name)
    if not pipeline or pipeline[1] not in funcs:
        return
    stages, reducer = pipeline
    merge = methods.get(_fold(funcs[reducer]))
    if not merge or len(_params(merge)) != 2 or not merge.body:
        return
    acc, rhs = _params(merge)
    ret = merge.body[-1]
    if not isinstance(ret, ast.Return) or not isinstance(ret.value, ast.Name) or ret.value.id != acc:
        return
    if any(set(_params(fn)) & calls for fn in methods.values()):
        return

    fresh = symbols(tree, "_rp_record")
    index, step, result = next(fresh), next(fresh), next(fresh)
    fields = {}
    obj, arg = _params(init)
    build = _inline(init.body, obj, {obj: fields}, {arg: index}, calls, fresh, init=True)
    if (build is None or not fields or fields.keys() & methods.keys()
            or slots is not None and sorted(slots) != sorted(fields)):
        return
    for name in stages:
        stage = methods.get(name)
        if not stage or len(_params(stage)) != 1:
            return
        receiver, = _params(stage)
        body = _inline(stage.body, receiver, {receiver: fields}, {}, calls, fresh)
        if body is None:
            return
        build.extend(body)
    state = {key: next(fresh) for key in fields}
    combine = _inline(merge.body[:-1], acc, {acc: state, rhs: fields}, {}, calls, fresh)
    render = _render(methods["__repr__"], fields, result)
    if combine is None or render is None:
        return

    def values(layout, store=False):
        items = [_name(key, ast.Store() if store else ast.Load()) for key in layout.values()]
        return ast.Tuple(elts=items, ctx=ast.Store() if store else ast.Load())

    def load(layout, i):
        return ast.Assign(targets=[values(layout, True)], value=ast.Call(func=_name(step), args=[i], keywords=[]))

    produce = ast.parse("def step(i): pass").body[0]
    produce.name = step
    produce.args.args[0].arg = index
    produce.body = build + [ast.Return(value=values(fields))]
    folded = clone(run)
    loop = ast.For(target=_name(index, ast.Store()), iter=ast.Call(func=_name("range"),
                   args=[ast.Constant(value=1), _name(size)], keywords=[]),
                   body=[load(fields, _name(index)), *combine], orelse=[])
    folded.body = [load(state, ast.Constant(value=0)), loop, ast.Return(value=values(state))]
    output = ast.Expr(value=ast.Call(func=_name("print"), args=[render], keywords=[]))
    assignment = ast.Assign(targets=[_name(result, ast.Store())], value=call)
    return ast.fix_missing_locations(clone(ast.Module(
        body=[*imports, produce, folded, assignment, output], type_ignores=[])))
