"""Inline closed producer loops into a list sink at each suspension point."""
import ast
import builtins

from ._native_tree import assigned_name, clone, fixed, symbols, walk


def _body(fn):
    return fn.body[int(ast.get_docstring(fn, clean=False) is not None):]


def _load(name):
    return ast.Name(id=name, ctx=ast.Load())


def _store(name, value):
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value)


def _params(fn):
    return [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)]


def _direct(fn):
    return (not fn.decorator_list and not fn.type_params and not fn.args.vararg
            and not fn.args.kwarg and not fn.args.kwonlyargs and not fn.returns
            and not any(a.annotation for a in (*fn.args.posonlyargs, *fn.args.args))
            and all(isinstance(d, ast.Constant) for d in fn.args.defaults))


def _closed(nodes, available, *, producer=False):
    # Every retained call resolves to an unshadowed builtin. Unsupported
    # types, slices and arithmetic are still checked by the typed lowerer.
    allowed = {"range", "list", "tuple", "len", "reversed", "set", "sum", "abs", "min", "max"}
    for root in nodes:
        for node in walk(root):
            if isinstance(node, ast.Name):
                if node.id not in available and node.id not in allowed:
                    return False
                if node.id in allowed and not isinstance(node.ctx, ast.Load):
                    return False
            elif isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in allowed:
                    return False
            elif isinstance(node, ast.stmt):
                if not producer or not isinstance(node, (ast.Assign, ast.AugAssign, ast.For,
                        ast.While, ast.If, ast.Return, ast.Expr, ast.Break, ast.Continue, ast.Pass)):
                    return False
            elif isinstance(node, (ast.Attribute, ast.NamedExpr, ast.Lambda, ast.YieldFrom,
                                   ast.Await, ast.Starred)) or isinstance(node, ast.Yield) and not producer:
                return False
    return True


def _producer(fn, actuals):
    """Specialize only an omitted None default with an unconditional first test."""
    params = _params(fn)
    body = clone(_body(fn))
    if fn.args.defaults:
        if len(fn.args.defaults) != 1 or fn.args.defaults[0].value is not None or not params:
            return
        optional = params.pop()
        for i, stmt in enumerate(body):
            if not any(isinstance(n, ast.Name) and n.id == optional for n in walk(stmt)):
                if not isinstance(stmt, ast.Assign):
                    return
                continue
            match stmt:
                case ast.If(test=ast.Compare(left=ast.Name(id=key), ops=[ast.Is()],
                                 comparators=[ast.Constant(value=None)]), body=[assign], orelse=[]) if (
                        key == optional and assigned_name(assign) == optional):
                    if any(isinstance(n, ast.Name) and n.id == optional for n in walk(assign.value)):
                        return
                    body[i] = assign
                    break
                case _:
                    return
        else:
            return
    if len(params) != len(actuals):
        return
    locals_ = set(_params(fn))
    locals_.update(n.id for s in body for n in walk(s)
                   if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    if locals_ & vars(builtins).keys() or not _closed(body, locals_, producer=True):
        return
    # Reverse only a fresh, private list. Keep the lookup, argument
    # evaluation order, checked range construction and mutation separate.
    for i, stmt in enumerate(body):
        match stmt:
            case ast.Assign(targets=[ast.Name(id=key)], value=ast.Subscript(
                    value=ast.Call(func=ast.Name(id="list"), keywords=[], args=[
                        ast.Call(func=ast.Name(id="range"))]) as fresh,
                    slice=ast.Slice(lower=None, upper=None, step=ast.UnaryOp(
                        op=ast.USub(), operand=ast.Constant(value=one))))) if type(one) is int and one == 1:
                stmt.value = fresh
                body.insert(i+1, ast.Expr(value=ast.Call(func=ast.Attribute(
                    value=_load(key), attr="reverse", ctx=ast.Load()), args=[], keywords=[])))
    return params, body, locals_


def normalize(tree):
    """Fuse a private producer, an optional pure filter and a terminal list."""
    functions = {}
    for stmt in tree.body[:-1]:
        if isinstance(stmt, ast.FunctionDef) and _direct(stmt):
            if stmt.name in functions or stmt.name in vars(builtins) or stmt.name.startswith("__"):
                return
            functions[stmt.name] = stmt
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        elif (assigned_name(stmt) and isinstance(stmt.value, ast.Constant)
              and assigned_name(stmt) not in vars(builtins)
              and not any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                          and n.id == assigned_name(stmt) for n in walk(tree))):
            continue
        else:
            return
    match tree.body[-1]:
        case ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[], args=[
                ast.Call(func=ast.Name(id="list"), keywords=[], args=[
                    ast.Call(func=ast.Name(id=name), keywords=[], args=args) as entry])])):
            pass
        case _:
            return
    sink = functions.get(name)
    if (not sink or not fixed(sink.args) or len(args) != len(_params(sink))
            or any(not isinstance(a, ast.Constant) or type(a.value) is not int for a in args)
            or set(_params(sink)) & vars(builtins).keys()):
        return
    match _body(sink):
        case [*prefix, ast.For(target=ast.Name(id=item),
                iter=ast.Call(func=ast.Name(id=producer), keywords=[], args=actuals),
                body=consume, orelse=[])] if producer in functions and producer != name:
            pass
        case _:
            return
    stable = _params(sink)
    for stmt in prefix:
        key = assigned_name(stmt)
        if (not key or key in stable or key in vars(builtins) or key in functions
                or not _closed([stmt.value], set(stable))):
            return
        stable.append(key)
    if (item in functions or item in stable or item in vars(builtins) or producer in stable
            or not _closed(actuals, set(stable))):
        return
    predicate = None
    if len(consume) == 1 and isinstance(consume[0], ast.If) and not consume[0].orelse:
        predicate, consume = consume[0].test, consume[0].body
        bound = {n.id for n in walk(predicate) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        if not _closed([predicate], set(stable) | {item} | bound):
            return
    match consume:
        case [ast.Expr(value=ast.Yield(value=ast.Name(id=ref)))] if ref == item:
            pass
        case _:
            return
    source = _producer(functions[producer], actuals)
    if source is None:
        return
    params, body, locals_ = source
    fresh = symbols(tree, "_rp_stream")
    # Rename every producer local including cell references. Each capture in
    # the filter is passed by value before resuming the producer.
    renamed = {key: next(fresh) for key in sorted(locals_)}
    output, test = next(fresh), next(fresh)
    start = [_store(renamed[p], arg) for p, arg in zip(params, actuals)]
    edits = {}
    suspended = set()
    for stmt in body:
        for node in walk(stmt):
            if isinstance(node, ast.Name) and node.id in renamed:
                node.id = renamed[node.id]
            elif isinstance(node, ast.Return):
                if node.value is not None:
                    return
                node.value = _load(output)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Yield):
                value = node.value.value
                if not (isinstance(value, (ast.BinOp, ast.UnaryOp, ast.Constant, ast.Tuple))
                        or isinstance(value, ast.Call) and value.func.id == "tuple"):
                    return
                suspended.add(node.value)
                emit = ast.Expr(value=ast.Call(func=ast.Attribute(value=_load(output), attr="append",
                                      ctx=ast.Load()), args=[_load(item)], keywords=[]))
                if predicate is not None:
                    call = ast.Call(func=_load(test), args=[_load(k) for k in [item, *stable]], keywords=[])
                    emit = ast.If(test=call, body=[emit], orelse=[])
                edits[node] = [_store(item, value), emit]
    if not suspended or any(isinstance(n, ast.Yield) and n not in suspended for s in body for n in walk(s)):
        return
    fused = clone(sink)
    fused.body = [*prefix, *start, _store(output, ast.List(elts=[], ctx=ast.Load())),
                  *clone(body, replacements=edits), ast.Return(value=_load(output))]
    result = [fused, ast.Expr(value=ast.Call(func=_load("print"), args=[entry], keywords=[]))]
    if predicate is not None:
        helper = ast.parse("def f(): pass").body[0]
        helper.name = test
        helper.args.args = [ast.arg(arg=k) for k in [item, *stable]]
        helper.body = [ast.Return(value=predicate)]
        result.insert(0, helper)
    return ast.fix_missing_locations(clone(ast.Module(body=result, type_ignores=[])))
