"""Fuse private, bounded Counter reductions into checked integer loops."""
import ast
import builtins

from ._native_driver import SORTED_COUNTS
from ._native_tree import (application_body, assigned_name, clone, identifier,
                           literal_range, numeric_expression, plain, walk)


def _named(expr, name):
    return isinstance(expr, ast.Name) and expr.id == name


def _distinct(*names):
    return (len(set(names)) == len(names) and
            all(n and n not in vars(builtins) and n != "sys" and not n.startswith("__") for n in names))


def _adjacent(expr, source, literal):
    # zip truncates the untrimmed left input at the same point.
    match expr:
        case ast.Call(func=ast.Name(id="zip"), keywords=[], args=[
                left, ast.Subscript(value=right, slice=ast.Slice(lower=start, upper=None, step=None))]):
            if not _named(right, source) or type(literal(start)) is not int or literal(start) != 1:
                return False
            if _named(left, source):
                return True
            match left:
                case ast.Subscript(value=row, slice=ast.Slice(lower=None, upper=end, step=None)):
                    return _named(row, source) and type(literal(end)) is int and literal(end) == -1
    return False


def _reduction(fn, binding, direct, literal):
    params = [*fn.args.posonlyargs, *fn.args.args]
    if fn.decorator_list or not plain(fn) or len(params) != 1:
        return
    source = params[0].arg
    body = fn.body[int(ast.get_docstring(fn, clean=False) is not None):]
    match body:
        case [ast.Assign(value=ast.Call(func=ctor, args=[], keywords=[])) as init,
              ast.For() as loop, ast.Return(value=ast.Call(func=ast.Name(id="sorted"), keywords=[],
                  args=[ast.Call(func=ast.Attribute(value=owner, attr="items"), args=[], keywords=[])]))]:
            if not direct:
                if not isinstance(ctor, ast.Attribute) or ctor.attr != "Counter":
                    return
                ctor = ctor.value
            table = assigned_name(init)
            if not _named(ctor, binding) or not _named(owner, table):
                return
        case _:
            return
    locals_ = [binding, source, table]
    nested = False
    match loop:
        case ast.For(target=ast.Name(id=row), iter=rows, orelse=[], body=[ast.For() as inner]):
            if not _named(rows, source):
                return
            source, loop, nested = row, inner, True
            locals_.append(row)
    match loop:
        case ast.For(target=ast.Name(id=item), iter=stream, orelse=[], body=[
                ast.AugAssign(target=ast.Subscript(value=dst, slice=key), op=ast.Add(), value=step)]):
            weight = literal(step)
            if (not _distinct(*locals_, item) or not _named(dst, table) or not _named(key, item)
                    or type(weight) is not int or not 0 < weight < 2**63):
                return
            if _named(stream, source):
                return nested, False, weight
            if _adjacent(stream, source, literal):
                return nested, True, weight


def _range(comp, literal):
    match comp:
        case ast.ListComp(generators=[ast.comprehension(target=ast.Name(id=name),
                iter=values, ifs=[], is_async=0)]):
            span = literal_range(values, literal, minimum=1 - 2**31, maximum=2**31 - 1)
            if span is not None:
                return name, values, span


def _octet(expr, variables, literal):
    # No conversion is discarded unless its argument is always an exact
    # integer in 0..255. Keep the arithmetic even on empty reductions.
    if not numeric_expression(expr, variables) or any(
            isinstance(n, ast.Div) or isinstance(n, ast.Constant) and type(n.value) is not int for n in walk(expr)):
        return False
    match expr:
        case ast.Name(id=name):
            values = variables[name]
            return not values or (0 <= values[0] <= 255 and 0 <= values[-1] <= 255)
        case ast.BinOp(op=ast.Mod(), right=n):
            return type(literal(n)) is int and 1 <= literal(n) <= 256
        case ast.BinOp(op=ast.BitAnd(), right=n):
            return type(literal(n)) is int and 0 <= literal(n) <= 255
    return type(literal(expr)) is int and 0 <= literal(expr) <= 255


def normalize(tree, *, literal):
    """Require a complete closed use. Only the path-aware linker calls this."""
    body = application_body(tree.body[int(ast.get_docstring(tree, clean=False) is not None):])
    match body:
        case [ast.Import(names=[ast.alias(name="collections") as alias]), *rest]:
            direct = False
        case [ast.ImportFrom(module="collections", level=0, names=[ast.alias(name="Counter") as alias]), *rest]:
            direct = True
        case _:
            return
    binding = identifier(alias)
    match rest:
        case [ast.FunctionDef() as fn, *setup, ast.Expr(value=ast.Call(func=ast.Name(id="print"),
              args=[ast.Call(func=callee, args=[arg], keywords=[])], keywords=[]))]:
            if not _named(callee, fn.name):
                return
        case _:
            return
    reduction = _reduction(fn, binding, direct, literal)
    if reduction is None:
        return
    nested, pair, weight = reduction
    copies = 1
    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mult):
        left, right = arg.left, arg.right
        copies, arg = literal(right), left
        if copies is None:
            copies, arg = literal(left), right
        if type(copies) is not int or abs(copies) > 2**20:
            return
        copies = max(0, copies)
    names = [binding, fn.name]
    if setup:
        if len(setup) != 1 or not _named(arg, assigned_name(setup[0])):
            return
        names.append(arg.id)
        arg = setup[0].value
    variables = {}
    if nested:
        outer = _range(arg, literal)
        if outer is None:
            return
        row, rows, row_range = outer
        variables[row] = row_range
        names.append(row)
        arg = arg.elt
    inner = _range(arg, literal)
    if inner is None:
        return
    index, items, item_range = inner
    variables[index] = item_range
    if not _distinct(*names, index):
        return
    lanes = len(item_range)
    height = len(row_range) if nested else 1
    # Bound source allocations too, including the materialized repeated
    # outer list. Repeated flat sequences can create cross-copy pairs.
    if (height * (lanes + 1) > 2**20 or (height if nested else lanes) * copies > 2**20
            or pair and not nested and copies != 1 or weight * copies >= 2**63):
        return
    value = arg.elt
    byte = False
    match value:
        case ast.Call(func=ast.Name(id="bytes"), args=[ast.List(elts=[item]) | ast.Tuple(elts=[item])], keywords=[]):
            value, byte = item, True
    if not _octet(value, variables, literal):
        return

    # The only cross-iteration state lives in private slots. Each row
    # resets the predecessor. Scale updates, never the source expressions.
    program = ast.parse("""
counts = [0] * size
for row in rows:
    previous = -1
    for index in items:
        current = value
        if previous >= 0:
            key = previous * 256 + current
            counts[key] = counts[key] + increment
        previous = current
print(observe(counts))
""")
    for node in walk(program):
        if isinstance(node, ast.Name) and node.id in ("counts", "previous", "current", "key"):
            node.id = "." + node.id
    init, row_loop, output = program.body
    init.value.right = ast.Constant(value=65536 if pair else 256)
    loop = row_loop.body[-1]
    loop.iter = items
    loop.target.id = index
    load, branch, _ = loop.body
    load.value = value
    pack, update = branch.body
    update.value.right = ast.Constant(value=weight * copies)
    if not pair:
        pack.value = ast.Name(id=".current", ctx=ast.Load())
        loop.body = [load, pack, update]
        row_loop.body = [loop]
    if nested:
        row_loop.target.id, row_loop.iter = row, rows
    else:
        program.body[1:2] = row_loop.body
    output.value.args[0].func.id = SORTED_COUNTS[2 * pair + byte]
    return ast.fix_missing_locations(clone(program))
