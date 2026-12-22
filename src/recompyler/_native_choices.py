"""Specialize closed calls whose return path depends on a literal argument."""
import ast

from ._native_tree import walk


def _list_body(expr, lists):
    """Construct a fresh exact list using ordinary loops and checked append."""
    def name(key):
        return ast.Name(id=key, ctx=ast.Load())

    def store(key):
        return ast.Name(id=key, ctx=ast.Store())

    def append(value):
        method = ast.Attribute(value=name(".result"), attr="append", ctx=ast.Load())
        return ast.Expr(value=ast.Call(func=method, args=[value], keywords=[]))

    def numeric(value):
        return isinstance(value, ast.Constant) and type(value.value) in (bool, int, float)

    def extend(seq, body):
        return ast.For(target=store(".item"), iter=seq, body=body, orelse=[])

    def concatenate(node):
        match node:
            case ast.BinOp(left=a, op=ast.Add(), right=b):
                first, second = concatenate(a), concatenate(b)
                if first is not None and second is not None:
                    return first + second
            case ast.List(elts=items) if all(map(numeric, items)):
                return [append(item) for item in items]
            case ast.Name(id=source) if source in lists:
                return [extend(node, [append(name(".item"))])]

    match expr:
        case ast.BinOp(op=ast.Add()):
            body = concatenate(expr)
        case ast.Subscript(value=ast.Name(id=source) as seq,
                           slice=ast.Slice(lower=None, upper=None, step=ast.UnaryOp(
                               op=ast.USub(), operand=ast.Constant(value=step)))) if (
                                   source in lists and type(step) is int and step == 1):
            reverse = ast.Call(func=name("reversed"), args=[seq], keywords=[])
            body = [extend(reverse, [append(name(".item"))])]
        case ast.ListComp(elt=ast.Name(id=output), generators=[
                ast.comprehension(target=ast.Name(id=item), iter=ast.Name(id=source) as seq, ifs=[], is_async=0),
                ast.comprehension(target=ast.Name(id=inner), iter=ast.Tuple(elts=fields), ifs=[], is_async=0)
                ]) if source in lists and output == inner and item != inner:
            actions = []
            for field in fields:
                if isinstance(field, ast.Name) and field.id == item:
                    actions.append(append(name(".item")))
                elif numeric(field):
                    actions.append(append(field))
                else:
                    return
            if not actions:
                return
            body = [extend(seq, actions)]
        case _:
            return
    if body:
        return [ast.Assign(targets=[store(".result")], value=ast.List(elts=[], ctx=ast.Load())),
                *body, ast.Return(value=name(".result"))]


def specialize(fn, calls):
    """Calls have already been checked and put in a common positional order."""
    if not isinstance(fn.body[-1], ast.Return) or len(fn.body) < 2:
        return
    params = [a.arg for a in fn.args.args]
    chosen = fn.body[-1]
    tested = set()
    for branch in fn.body[:-1]:
        match branch:
            case ast.If(test=ast.Compare(left=ast.Name(id=param), ops=[ast.Eq()],
                                         comparators=[ast.Constant(value=expected)]),
                        body=[ast.Return() as result], orelse=[]) if param in params and type(expected) is str:
                pass
            case _:
                return
        args = [call.args[params.index(param)] for call in calls]
        if not all(isinstance(arg, ast.Constant) and type(arg.value) is str for arg in args):
            return
        tested.add(param)
        matches = [arg.value == expected for arg in args]
        if all(matches):
            chosen = result
            break
        if any(matches):
            return
    # Other branches must also be expression-only. A local binding in
    # unreachable code can affect name resolution on the selected path.
    if any(not isinstance(stmt, ast.If) or stmt.orelse or len(stmt.body) != 1
           or not isinstance(stmt.body[0], ast.Return) for stmt in fn.body[:-1]):
        return
    exact = {p for i, p in enumerate(params)
             if all(isinstance(call.args[i], (ast.List, ast.ListComp)) for call in calls)}
    fn.body = _list_body(chosen.value, exact) or [chosen]
    return tested - {n.id for n in walk(chosen) if isinstance(n, ast.Name)}

