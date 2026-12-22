"""Compact pure, repeated inputs to short-circuit reductions."""
import ast
import builtins
import math

from ._native_tree import assigned_name, clone, generator_input, outer_nodes, plain


def _predicate(fn, fields, literal):
    if fn.decorator_list or not plain(fn) or len(fn.body) != 1:
        return
    params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    if not params or not isinstance(fn.body[0], ast.Return):
        return
    call = fn.body[0].value
    gen = generator_input(call)
    if not gen or call.func.id not in ("any", "all") or call.func.id in params:
        return
    match gen.generators:
        case [ast.comprehension(target=ast.Name(id=item), iter=ast.Name(id=seq), ifs=tests, is_async=0)] if seq == params[0]:
            pass
        case _:
            return
    if item in params or any(not isinstance(t, ast.Name) or t.id != item for t in tests):
        return

    def operand(expr):
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            return expr.value.id == item and expr.attr in fields
        return literal(expr) is not None or isinstance(expr, ast.Name) and expr.id in params[1:]

    def pure(expr):
        if isinstance(expr, ast.BoolOp):
            return all(map(pure, expr.values))
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
            return pure(expr.operand)
        if isinstance(expr, ast.Compare):
            return (all(isinstance(op, (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in expr.ops)
                    and operand(expr.left) and all(map(operand, expr.comparators)))
        return operand(expr)

    if pure(gen.elt):
        return gen.elt, bool(tests), call.func.id == "all", len(params)


def _guard(expr, values):
    """Prove a constant leading guard. Leave every comparison to the compiler."""
    if isinstance(expr, ast.Attribute):
        value = values[expr.attr]
        return None if value is None else bool(value)
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        truth = _guard(expr.operand, values)
        return None if truth is None else not truth
    if isinstance(expr, ast.BoolOp):
        stop = isinstance(expr.op, ast.Or)
        for term in expr.values:
            truth = _guard(term, values)
            if truth is None or truth == stop:
                return truth
        return not stop


def _scalar(expr, literal):
    # An opaque object may only occur on a path discarded by a prior
    # guard. Never substitute a numeric value for a reachable comparison.
    match expr:
        case ast.Call(func=ast.Name(id="object"), args=[], keywords=[]):
            return None
        case ast.BinOp(left=x, op=ast.Pow(), right=y):
            base, power = literal(x), literal(y)
            if (type(base) is int and type(power) is int and 0 <= power <= 1023
                    and base.bit_length() * power <= 2048):
                return base ** power
    value = literal(expr)
    if value is None or type(value) is float and not math.isfinite(value):
        raise ValueError
    return value


def _compact(items, cls, params, mapping, scan, literal):
    expr, filtered, neutral, _ = scan
    kept = []
    for item in items:
        if filtered and isinstance(item, ast.Constant) and item.value is None:
            continue
        if not (isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
                and item.func.id == cls and not item.keywords and len(item.args) == len(params)):
            return
        values = [_scalar(arg, literal) for arg in item.args]
        if _guard(expr, {field: values[i] for field, i in mapping.items()}) is neutral:
            continue
        if None in values:
            return
        kept.append((item, values))
    if not kept:
        return
    # These fields are only observed through truth or numeric comparison.
    # Exact binary64 conversion therefore preserves their observations.
    for i in range(len(params)):
        column = [values[i] for _, values in kept]
        if (len(set(map(type, column))) > 1 or any(
                type(v) is int and not -(1 << 63) <= v < 1 << 63 for v in column)):
            for _, values in kept:
                if float(values[i]) != values[i]:
                    return
                values[i] = float(values[i])
    return [ast.Call(func=item.func, args=[ast.Constant(value=v) for v in values], keywords=[])
            for item, values in kept]


def normalize(tree, *, record_layout, literal, input_fn):
    """One traversal of a stable block suffices for any/all, even before a tail."""
    body = tree.body
    declarations = [s for s in body if isinstance(s, (ast.ClassDef, ast.FunctionDef))]
    if len(declarations) != 2:
        return
    cls, fn = sorted(declarations, key=lambda s: isinstance(s, ast.FunctionDef))
    if not isinstance(cls, ast.ClassDef) or not isinstance(fn, ast.FunctionDef):
        return
    imports = [s for s in body if isinstance(s, ast.Import)]
    if any(len(s.names) != 1 or s.names[0].name != "sys" or s.names[0].asname for s in imports):
        return
    pos = len(declarations) + len(imports)
    if (set(body[:pos]) != set(declarations + imports) or pos + 1 >= len(body)
            or not isinstance(body[-1], ast.Expr)):
        return
    assign = body[pos]
    name = assigned_name(assign)
    if not name or name.startswith("__") or name in vars(builtins) or name in (cls.name, fn.name, "sys"):
        return
    match assign.value:
        case ast.BinOp(left=ast.List(elts=items), op=ast.Mult(), right=ast.Constant(value=n)):
            if type(n) is not int or not items or not 1 <= n <= ((1 << 31) - 1) // len(items):
                return
        case _:
            return
    layout = record_layout(cls)
    if not layout or len(cls.body) != 1 or not plain(cls.body[0]):
        return
    init = cls.body[0]
    params = [a.arg for a in (*init.args.posonlyargs, *init.args.args)][1:]
    mapping = {}
    for stmt in init.body:
        if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Name) or stmt.value.id not in params:
            return
        mapping[stmt.targets[0].attr] = params.index(stmt.value.id)
    scan = _predicate(fn, mapping, literal)
    if scan is None:
        return
    rows = list(items)
    for stmt in body[pos+1:-1]:
        match stmt:
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=base), attr="append"),
                                         args=[item], keywords=[])) if base == name:
                rows.append(item)
            case _:
                return
    # Only direct uses by this proven consumer may observe the owner.
    try:
        allowed = set()
        for node in outer_nodes(body[-1], {name, fn.name, cls.name, "object", "any", "all", "sys", "int", "float"}):
            if isinstance(node, (ast.NamedExpr, ast.Lambda)):
                return
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == fn.name):
                if (node.keywords or len(node.args) != scan[3] or not isinstance(node.args[0], ast.Name)
                        or node.args[0].id != name):
                    return
                allowed.update((node.func, node.args[0]))
                for arg in node.args[1:]:
                    if literal(arg) is None:
                        input_fn(arg, bool(imports))
                        if not isinstance(arg, ast.Call):
                            return
            if isinstance(node, ast.Name) and node.id in (name, fn.name) and node not in allowed:
                return
        if not allowed:
            return
        kept = _compact(rows, cls.name, params, mapping, scan, literal)
    except (ValueError, OverflowError):
        return
    if not kept:
        return
    replacements = {assign.value: ast.List(elts=kept, ctx=ast.Load())}
    replacements.update((stmt, []) for stmt in body[pos+1:-1])
    return ast.fix_missing_locations(clone(tree, replacements=replacements))
