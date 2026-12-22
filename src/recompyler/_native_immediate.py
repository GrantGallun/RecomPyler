"""Eliminate private iterators and coroutines with known suspension points."""
import ast
import builtins

from ._native_tree import clone, identifier, plain, walk


def _closed(tree, kind, protected):
    functions = {f.name: f for f in tree.body[:-1] if isinstance(f, kind)}
    if len(functions) != len(tree.body) - 1 or functions.keys() & vars(builtins).keys():
        return
    reserved = protected | functions.keys()
    for n in walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if n not in tree.body or n.decorator_list or not plain(n):
                return
        elif isinstance(n, (ast.Global, ast.Nonlocal, ast.Lambda, ast.ClassDef, ast.Import,
                            ast.ImportFrom, ast.NamedExpr, ast.Match, ast.TypeAlias, ast.Delete)):
            return
        elif identifier(n) in reserved and not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)):
            return
    return functions


def _async(tree):
    # A single send(None) completes on this path. No scheduler, callbacks,
    # async iteration hooks from user code or escaping coroutine handles.
    match tree.body[-1]:
        case ast.Try(body=[ast.Expr(value=ast.Call(func=ast.Attribute(
                value=ast.Call(func=ast.Name() as entry) as call, attr="send"),
                args=[ast.Constant(value=None)], keywords=[]))], handlers=[
                    ast.ExceptHandler(type=ast.Name(id="StopIteration"), name=str() as done,
                                      body=[ast.Expr(value=ast.Call(func=ast.Name(id="print") as output,
                                          args=[ast.Attribute(value=ast.Name(id=ref) as result, attr="value")],
                                          keywords=[]))])], orelse=[], finalbody=[]) if done == ref:
            pass
        case _:
            return
    funcs = _closed(tree, ast.AsyncFunctionDef, {"print", "StopIteration", "range", done})
    if not funcs or entry.id not in funcs or done in funcs or done in vars(builtins):
        return
    edits = {tree.body[-1]: ast.Expr(value=ast.Call(func=output, args=[call], keywords=[]))}
    uses = {entry}
    producers = set()
    prior = set()
    for name, fn in funcs.items():
        if any(isinstance(n, ast.Name) and n.id in funcs and n.id not in prior for n in walk(fn)):
            return
        prior.add(name)
        if any(isinstance(n, ast.Yield) for n in walk(fn)):
            if name == entry.id:
                return
            producers.add(name)
        edits[fn] = ast.copy_location(ast.FunctionDef(name=name, args=fn.args,
                                                      body=fn.body, decorator_list=[]), fn)
    for n in walk(tree):
        match n:
            case ast.AsyncFor(target=target, iter=ast.Call(func=ast.Name(id=name) as ref) as seq,
                              body=body, orelse=other) if name in producers:
                uses.add(ref)
                edits[n] = ast.For(target=target, iter=seq, body=body, orelse=other)
            case ast.Await(value=ast.Call(func=ast.Name(id=name) as ref) as expr) if (
                    name in funcs and name not in producers):
                uses.add(ref)
                edits[n] = expr
            case ast.AsyncFor() | ast.Await() | ast.AsyncWith() | ast.comprehension(is_async=1):
                return
            case ast.ExceptHandler() if n is not tree.body[-1].handlers[0]:
                return
            case ast.Name(id=ident) if ident == done and n is not result:
                return
    if any(n not in uses for n in walk(tree) if isinstance(n, ast.Name) and n.id in funcs):
        return
    # The regular named-stream pass must still discharge every yield and
    # prove argument layouts. Cyclic or suspending calls are rejected.
    return edits


def _prefix(fn, call):
    # Never replace next() with a possibly empty loop. Prove at least one
    # element, keeping the range itself so exact integer guards still apply.
    if call.keywords or len(call.args) != 1 or isinstance(call.args[0], ast.Starred):
        return
    match fn.body:
        case [ast.Expr(value=ast.YieldFrom(value=ast.Call(func=ast.Name(id="range"), args=[
                ast.Name(id=x), ast.BinOp(left=ast.Name(id=y), op=ast.Add(),
                                          right=ast.Constant(value=step))], keywords=[]) as seq))] if (
                x == y and type(step) is int and step > 0):
            if ([a.arg for a in (*fn.args.posonlyargs, *fn.args.args)] == [x]
                    and isinstance(call.args[0], (ast.Name, ast.Constant))):
                return clone(seq, replacements={n: call.args[0] for n in walk(seq)
                                                if isinstance(n, ast.Name) and n.id == x})


def _delegated(tree):
    funcs = _closed(tree, ast.FunctionDef, {"range", "next"})
    if not funcs or any(isinstance(n, ast.ExceptHandler) for n in walk(tree)):
        return
    edits, uses = {}, set()
    for n in walk(tree):
        if isinstance(n, ast.For) and isinstance(n.iter, ast.Call) and isinstance(n.iter.func, ast.Name):
            call = n.iter
            fn = funcs.get(call.func.id)
            if fn and len(call.args) == 1 and not call.keywords and not isinstance(call.args[0], ast.Starred):
                match fn.body:
                    case [ast.Expr(value=ast.YieldFrom(value=ast.Name(id=name)))] if (
                            [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)] == [name]):
                        edits[fn], edits[call] = [], call.args[0]
                        uses.add(call.func)
        suite = getattr(n, "body", None)
        if not isinstance(suite, list):
            continue
        for a, b, c in zip(suite, suite[1:], suite[2:]):
            match a, b, c:
                case (ast.Assign(targets=[ast.Name(id=it) as binding],
                                value=ast.Call(func=ast.Name(id=name) as ref) as call),
                      ast.Assign(targets=[ast.Name() as target], value=ast.Call(func=ast.Name(id="next"),
                                args=[ast.Name(id=i) as first], keywords=[])),
                      ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=j) as last, attr="close"),
                                              args=[], keywords=[]))) if it == i == j and name in funcs:
                    if (seq := _prefix(funcs[name], call)) is None:
                        return
                    if any(identifier(x) == it and x not in (binding, first, last) for x in walk(tree)):
                        return
                    edits[funcs[name]] = edits[a] = edits[c] = []
                    edits[b] = ast.For(target=target, iter=seq, body=[ast.Break()], orelse=[])
                    uses.add(ref)
    removed = {f.name for f in funcs.values() if f in edits}
    if removed and all(n in uses for n in walk(tree) if isinstance(n, ast.Name) and n.id in removed):
        return edits


def analyze(tree):
    if any(isinstance(f, ast.AsyncFunctionDef) for f in tree.body):
        return _async(tree)
    return _delegated(tree)


def normalize(tree):
    if edits := analyze(tree):
        return ast.fix_missing_locations(clone(tree, replacements=edits))
